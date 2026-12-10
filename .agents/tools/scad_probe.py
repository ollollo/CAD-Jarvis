#!/usr/bin/env python3
"""Stdlib-only Code-Mode CLI tool for probing, compiling, and rendering OpenSCAD + BOSL2."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_WIN_OPENSCAD_BIN = Path(r"C:\Program Files\OpenSCAD (Nightly)\openscad.com")
DEFAULT_IMG_SIZE = "512,512"

CAMERA_PRESETS: dict[str, str] = {
    "iso": "0,0,0,55,0,25,100",
    "front": "0,0,0,90,0,0,100",
    "top": "0,0,0,0,0,0,100",
    "right": "0,0,0,90,0,90,100",
}

_SIZE_RE = re.compile(r"^[1-9]\d*,[1-9]\d*$")
_BOSL2_MISSING_RE = re.compile(
    r"(?:Can't (?:find|open) (?:include|use) file ['\"]BOSL2/|BOSL2/std\.scad)",
    re.IGNORECASE,
)

TOOL_CONTRACT: dict[str, Any] = {
    "name": "scad-probe",
    "version": "1.0.0",
    "description": (
        "Headless OpenSCAD (Manifold) + BOSL2 diagnostic, STL compile, and PNG render CLI "
        "returning structured JSON."
    ),
    "env_refs": ["OPENSCAD_BIN", "OPENSCADPATH"],
    "arguments": [
        {
            "name": "--describe",
            "type": "boolean",
            "required": False,
            "description": "Print this compact JSON tool contract and exit.",
        },
        {
            "name": "command",
            "type": "string",
            "required": False,
            "choices": ["env-check", "compile", "render"],
            "description": "Subcommand to execute: env-check, compile, or render.",
        },
        {
            "name": "input",
            "type": "path",
            "required": False,
            "description": "Input .scad file path (required for compile and render).",
        },
        {
            "name": "--out",
            "type": "path",
            "required": False,
            "description": "Output file path (.stl for compile, .png for render).",
        },
        {
            "name": "--summary-out",
            "type": "path",
            "required": False,
            "description": "Optional output path for OpenSCAD summary JSON (compile only).",
        },
        {
            "name": "--view",
            "type": "string",
            "required": False,
            "default": "iso",
            "choices": list(CAMERA_PRESETS.keys()),
            "description": "Deterministic camera preset for render (iso, front, top, right).",
        },
        {
            "name": "--size",
            "type": "string",
            "required": False,
            "default": DEFAULT_IMG_SIZE,
            "description": "Rendered image size WIDTH,HEIGHT in pixels (render only).",
        },
        {
            "name": "--define",
            "type": "string[]",
            "required": False,
            "description": "Repeatable KEY=VAL parameter override passed via OpenSCAD -D.",
        },
        {
            "name": "--timeout",
            "type": "number",
            "required": False,
            "default": DEFAULT_TIMEOUT_SECONDS,
            "description": "Explicit subprocess timeout in seconds (default: 30).",
        },
    ],
    "returns": {
        "type": "object",
        "fields": ["ok", "command", "duration_ms", "warnings", "errors"],
    },
    "examples": [
        "python .agents/tools/scad_probe.py --describe",
        "python .agents/tools/scad_probe.py env-check",
        (
            "python .agents/tools/scad_probe.py compile workspace/examples/bench_enclosure.scad "
            "--out workspace/build/bench.stl --summary-out workspace/build/bench_summary.json"
        ),
        (
            "python .agents/tools/scad_probe.py render workspace/examples/bench_enclosure.scad "
            "--out workspace/build/bench_iso.png --view iso --size 512,512"
        ),
    ],
}


def to_windows_short_path(path: Path) -> str:
    """Convert a Windows path to 8.3 short form via GetShortPathNameW, falling back safely."""
    raw = str(path)
    if os.name != "nt":
        return raw
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        get_short = kernel32.GetShortPathNameW
        get_short.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        get_short.restype = ctypes.c_uint

        buf_len = max(len(raw) + 64, 512)
        buf = ctypes.create_unicode_buffer(buf_len)
        needed = int(get_short(raw, buf, buf_len))
        if needed > buf_len:
            buf = ctypes.create_unicode_buffer(needed + 1)
            needed = int(get_short(raw, buf, needed + 1))
        if needed > 0 and buf.value:
            return buf.value
    except (AttributeError, OSError, ValueError):
        pass
    return raw


def _is_forbidden_gui_binary(path_str: str) -> bool:
    return Path(path_str).name.lower() == "openscad.exe"


def resolve_openscad_bin(
    env: Mapping[str, str] | None = None,
    default_fallback: Path = DEFAULT_WIN_OPENSCAD_BIN,
) -> tuple[str | None, str, str | None]:
    """Resolve openscad.com with priority: OPENSCAD_BIN -> PATH -> Windows Nightly fallback.

    Returns (binary_path, source, error_message).
    """
    env_map = os.environ if env is None else env

    env_bin = (env_map.get("OPENSCAD_BIN") or "").strip()
    if env_bin:
        if _is_forbidden_gui_binary(env_bin):
            return (
                None,
                "env:OPENSCAD_BIN",
                "Forbidden GUI binary 'openscad.exe' in OPENSCAD_BIN; use headless 'openscad.com'.",
            )
        candidate = Path(env_bin)
        if candidate.is_file():
            return str(candidate), "env:OPENSCAD_BIN", None
        which_env = shutil.which(env_bin)
        if which_env:
            if _is_forbidden_gui_binary(which_env):
                return (
                    None,
                    "env:OPENSCAD_BIN",
                    "Resolved OPENSCAD_BIN to forbidden GUI binary 'openscad.exe'; use 'openscad.com'.",
                )
            return which_env, "env:OPENSCAD_BIN", None
        return None, "env:OPENSCAD_BIN", f"OPENSCAD_BIN points to missing executable: {env_bin}"

    on_path = shutil.which("openscad.com")
    if on_path:
        return on_path, "PATH", None

    if default_fallback.is_file():
        return str(default_fallback), "default_fallback", None

    return None, "not_found", "openscad.com not found via OPENSCAD_BIN, PATH, or default Windows Nightly fallback."


def parse_openscad_info(info_text: str) -> dict[str, Any]:
    """Parse version, Manifold version, and library paths from `openscad.com --info`."""
    version: str | None = None
    manifold_version: str | None = None
    library_paths: list[str] = []

    lines = info_text.splitlines()
    in_lib_section = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("OpenSCAD Version:"):
            version = stripped.split(":", 1)[1].strip() or None
            in_lib_section = False
        elif stripped.startswith("Manifold version:"):
            manifold_version = stripped.split(":", 1)[1].strip() or None
            in_lib_section = False
        elif stripped == "OpenSCAD library path:":
            in_lib_section = True
        elif in_lib_section:
            if line.startswith("  ") and stripped:
                library_paths.append(stripped)
            else:
                in_lib_section = False

    return {
        "version": version,
        "manifold_version": manifold_version,
        "library_paths": library_paths,
    }


def parse_diagnostics(stderr_text: str, stdout_text: str = "") -> tuple[list[str], list[str]]:
    """Extract WARNING and ERROR diagnostic lines from OpenSCAD stderr/stdout."""
    warnings: list[str] = []
    errors: list[str] = []
    seen_w: set[str] = set()
    seen_e: set[str] = set()

    for stream in (stderr_text, stdout_text):
        for raw_line in stream.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            upper = line.upper()
            if upper.startswith("WARNING:") or upper.startswith("DEPRECATED:"):
                if line not in seen_w:
                    seen_w.add(line)
                    warnings.append(line)
            elif upper.startswith("ERROR:"):
                if line not in seen_e:
                    seen_e.add(line)
                    errors.append(line)

    return warnings, errors


def _run_subprocess(
    cmd: list[str],
    *,
    timeout: float,
    env: Mapping[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str] | None, float, bool]:
    """Run an external command safely (no shell=True, UTF-8 replace, explicit timeout)."""
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            shell=False,
            env=dict(env) if env is not None else None,
        )
        duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return proc, duration_ms, False
    except subprocess.TimeoutExpired as exc:
        duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        fake_proc = subprocess.CompletedProcess(cmd, returncode=-1, stdout=out, stderr=err)
        return fake_proc, duration_ms, True


def discover_bosl2_library(
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    info_library_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Locate BOSL2/std.scad across OPENSCADPATH, OpenSCAD native paths, and Documents/OneDrive."""
    env_map = os.environ if env is None else env
    user_home = Path(env_map["USERPROFILE"]) if (home is None and env_map.get("USERPROFILE")) else (home or Path.home())

    candidates: list[tuple[str, Path]] = []

    raw_scad_path = (env_map.get("OPENSCADPATH") or "").strip()
    if raw_scad_path:
        for entry in raw_scad_path.split(os.pathsep):
            cleaned = entry.strip()
            if cleaned:
                candidates.append(("env:OPENSCADPATH", Path(cleaned)))

    for lib_dir in info_library_paths or []:
        candidates.append(("openscad_info", Path(lib_dir)))

    candidates.extend(
        [
            ("fallback:OneDrive_ru", user_home / "OneDrive" / "Документы" / "OpenSCAD" / "libraries"),
            ("fallback:OneDrive_en", user_home / "OneDrive" / "Documents" / "OpenSCAD" / "libraries"),
            ("fallback:Documents", user_home / "Documents" / "OpenSCAD" / "libraries"),
            ("fallback:xdg", user_home / ".local" / "share" / "OpenSCAD" / "libraries"),
        ]
    )

    seen: set[str] = set()
    for source, lib_dir in candidates:
        key = str(lib_dir)
        if key in seen:
            continue
        seen.add(key)
        std_scad = lib_dir / "BOSL2" / "std.scad"
        if std_scad.is_file():
            short_dir = to_windows_short_path(lib_dir)
            return {
                "found": True,
                "source": source,
                "library_dir": str(lib_dir),
                "short_library_dir": short_dir,
                "std_scad_path": str(std_scad),
            }

    return {
        "found": False,
        "source": "not_found",
        "library_dir": None,
        "short_library_dir": None,
        "std_scad_path": None,
    }


def _env_with_openscadpath(base_env: Mapping[str, str], library_dir: str) -> dict[str, str]:
    updated = dict(base_env)
    existing = (updated.get("OPENSCADPATH") or "").strip()
    if existing:
        parts = [p for p in existing.split(os.pathsep) if p]
        if library_dir not in parts:
            updated["OPENSCADPATH"] = os.pathsep.join([library_dir, *parts])
    else:
        updated["OPENSCADPATH"] = library_dir
    return updated


def _probe_bosl2_execution(
    openscad_bin: str,
    *,
    timeout: float,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, list[str], list[str]]:
    """Run a lightweight echo-only include <BOSL2/std.scad> check through openscad.com."""
    with tempfile.TemporaryDirectory(prefix="scad-probe-bosl2-") as tmp_dir:
        tmp = Path(tmp_dir)
        probe_scad = tmp / "probe_bosl2.scad"
        probe_echo = tmp / "probe_bosl2.echo"
        probe_scad.write_text('include <BOSL2/std.scad>\necho("BOSL2_PROBE_OK");\n', encoding="utf-8")

        cmd = [
            openscad_bin,
            "--backend=manifold",
            "--hardwarnings",
            "-o",
            str(probe_echo),
            str(probe_scad),
        ]
        proc, _, timed_out = _run_subprocess(cmd, timeout=timeout, env=env)
        if timed_out or proc is None:
            return False, [], [f"BOSL2 probe timed out after {timeout}s"]

        warnings, errors = parse_diagnostics(proc.stderr, proc.stdout)
        echo_ok = probe_echo.is_file() and "BOSL2_PROBE_OK" in probe_echo.read_text(encoding="utf-8", errors="replace")
        return proc.returncode == 0 and echo_ok, warnings, errors


def build_compile_command(
    openscad_bin: str,
    input_scad: Path,
    output_stl: Path,
    summary_file: Path,
    defines: list[str] | None = None,
) -> list[str]:
    """Construct the headless Manifold STL compilation argument list."""
    cmd = [
        openscad_bin,
        "--backend=manifold",
        "--hardwarnings",
        "--export-format=binstl",
        "--summary=geometry",
        "--summary=bounding-box",
        f"--summary-file={summary_file}",
    ]
    for item in defines or []:
        cmd.extend(["-D", item])
    cmd.extend(["-o", str(output_stl), str(input_scad)])
    return cmd


def build_render_command(
    openscad_bin: str,
    input_scad: Path,
    output_png: Path,
    *,
    view: str = "iso",
    size: str = DEFAULT_IMG_SIZE,
    defines: list[str] | None = None,
) -> list[str]:
    """Construct the headless Manifold PNG render argument list."""
    if view not in CAMERA_PRESETS:
        raise ValueError(f"Unsupported view preset '{view}'. Choose from: {', '.join(CAMERA_PRESETS)}")
    if not _SIZE_RE.match(size):
        raise ValueError(f"Invalid --size '{size}'. Expected WIDTH,HEIGHT with positive integers (e.g. 512,512).")

    cmd = [
        openscad_bin,
        "--backend=manifold",
        "--render",
        "--autocenter",
        "--viewall",
        "--projection=o",
        "--view=axes,scales,edges",
        f"--imgsize={size}",
        f"--camera={CAMERA_PRESETS[view]}",
    ]
    for item in defines or []:
        cmd.extend(["-D", item])
    cmd.extend(["-o", str(output_png), str(input_scad)])
    return cmd


def parse_summary_json(summary_path: Path) -> dict[str, Any] | None:
    """Parse OpenSCAD summary JSON into a normalized geometry dictionary."""
    if not summary_path.is_file():
        return None
    raw_text = summary_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw_text:
        return None
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict):
        return None

    geom = raw.get("geometry")
    if not isinstance(geom, dict):
        return {"raw": raw}

    parsed: dict[str, Any] = {
        "dimensions": geom.get("dimensions"),
        "facets": geom.get("facets"),
        "vertices": geom.get("vertices"),
        "simple": geom.get("simple"),
        "bounding_box": geom.get("bounding_box"),
    }
    if "manifold" in geom:
        parsed["manifold"] = geom.get("manifold")
    if "watertight" in geom:
        parsed["watertight"] = geom.get("watertight")
    parsed["raw"] = raw
    return parsed


def _needs_bosl2_fallback(returncode: int, stderr_text: str, stdout_text: str) -> bool:
    if returncode == 0:
        return False
    combined = f"{stderr_text}\n{stdout_text}"
    return bool(_BOSL2_MISSING_RE.search(combined))


def _resolve_preferred_openscadpath(env: Mapping[str, str] | None = None) -> str | None:
    info = discover_bosl2_library(env=env)
    if not info["found"]:
        return None
    short_dir = info.get("short_library_dir")
    normal_dir = info.get("library_dir")
    if short_dir and isinstance(short_dir, str):
        return short_dir
    if normal_dir and isinstance(normal_dir, str):
        return normal_dir
    return None


def run_env_check(*, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Diagnose openscad.com, Manifold backend support, and BOSL2 availability."""
    started = time.perf_counter()
    openscad_bin, source, resolve_err = resolve_openscad_bin()

    openscad_info: dict[str, Any] = {
        "found": openscad_bin is not None,
        "path": openscad_bin,
        "source": source,
        "version": None,
        "manifold_supported": False,
        "manifold_version": None,
        "library_paths": [],
    }
    bosl2_info: dict[str, Any] = {
        "found": False,
        "source": "not_found",
        "std_scad_path": None,
        "library_dir": None,
        "short_library_dir": None,
        "native_resolved": False,
        "resolution_mode": "not_found",
        "openscadpath_override": None,
    }
    warnings: list[str] = []
    errors: list[str] = []

    if openscad_bin is None:
        if resolve_err:
            errors.append(resolve_err)
        bosl2_disc = discover_bosl2_library()
        bosl2_info.update(bosl2_disc)
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return {
            "ok": False,
            "command": "env-check",
            "duration_ms": duration_ms,
            "openscad": openscad_info,
            "bosl2": bosl2_info,
            "warnings": warnings,
            "errors": errors,
            "error": resolve_err or "openscad.com not found",
        }

    ver_proc, _, ver_timeout = _run_subprocess([openscad_bin, "--version"], timeout=timeout)
    if ver_timeout or ver_proc is None:
        errors.append(f"openscad.com --version timed out after {timeout}s")
    else:
        ver_text = (ver_proc.stdout or ver_proc.stderr or "").strip()
        if ver_text:
            openscad_info["version"] = ver_text.splitlines()[-1].strip()

    info_proc, _, info_timeout = _run_subprocess([openscad_bin, "--info"], timeout=timeout)
    if info_timeout or info_proc is None:
        errors.append(f"openscad.com --info timed out after {timeout}s")
    else:
        parsed_info = parse_openscad_info((info_proc.stdout or "") + "\n" + (info_proc.stderr or ""))
        if parsed_info["version"] and not openscad_info["version"]:
            openscad_info["version"] = parsed_info["version"]
        openscad_info["manifold_version"] = parsed_info["manifold_version"]
        openscad_info["library_paths"] = parsed_info["library_paths"]
        if parsed_info["manifold_version"]:
            openscad_info["manifold_supported"] = True

    if not openscad_info["manifold_supported"]:
        help_proc, _, help_timeout = _run_subprocess([openscad_bin, "--help"], timeout=timeout)
        if not help_timeout and help_proc is not None:
            combined_help = (help_proc.stdout or "") + "\n" + (help_proc.stderr or "")
            if "--backend" in combined_help and "manifold" in combined_help.lower():
                openscad_info["manifold_supported"] = True

    bosl2_disc = discover_bosl2_library(info_library_paths=openscad_info["library_paths"])
    bosl2_info.update(bosl2_disc)

    native_ok, probe_w, probe_e = _probe_bosl2_execution(openscad_bin, timeout=timeout, env=None)
    if native_ok:
        bosl2_info["found"] = True
        bosl2_info["native_resolved"] = True
        bosl2_info["resolution_mode"] = "native"
        bosl2_info["openscadpath_override"] = None
    elif bosl2_disc["found"]:
        override_dir = bosl2_disc["short_library_dir"] or bosl2_disc["library_dir"]
        if override_dir:
            override_env = _env_with_openscadpath(os.environ, override_dir)
            override_ok, ov_w, ov_e = _probe_bosl2_execution(openscad_bin, timeout=timeout, env=override_env)
            if override_ok:
                bosl2_info["native_resolved"] = False
                bosl2_info["resolution_mode"] = "openscadpath_override"
                bosl2_info["openscadpath_override"] = override_dir
            else:
                warnings.extend(ov_w)
                errors.extend(ov_e or ["BOSL2 found on disk but failed to load even with OPENSCADPATH override."])
    else:
        warnings.extend(probe_w)
        errors.extend(probe_e or ["BOSL2/std.scad not found natively or in fallback library locations."])

    ok = bool(
        openscad_info["found"]
        and openscad_info["manifold_supported"]
        and bosl2_info["found"]
        and (bosl2_info["native_resolved"] or bosl2_info["openscadpath_override"] is not None)
        and not errors
    )
    duration_ms = round((time.perf_counter() - started) * 1000.0, 2)

    result: dict[str, Any] = {
        "ok": ok,
        "command": "env-check",
        "duration_ms": duration_ms,
        "openscad": openscad_info,
        "bosl2": bosl2_info,
        "warnings": warnings,
        "errors": errors,
    }
    if not ok:
        result["error"] = errors[0] if errors else "Environment check failed."
    return result


def run_compile(
    input_scad: Path,
    output_stl: Path,
    *,
    summary_out: Path | None = None,
    defines: list[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Compile a .scad model to binary STL via Manifold with summary extraction."""
    if not input_scad.is_file():
        return {
            "ok": False,
            "command": "compile",
            "input": str(input_scad),
            "output": str(output_stl),
            "error": f"Input .scad file not found: {input_scad}",
            "warnings": [],
            "errors": [f"Input .scad file not found: {input_scad}"],
            "duration_ms": 0.0,
        }

    openscad_bin, _, resolve_err = resolve_openscad_bin()
    if openscad_bin is None:
        msg = resolve_err or "openscad.com not found"
        return {
            "ok": False,
            "command": "compile",
            "input": str(input_scad),
            "output": str(output_stl),
            "error": msg,
            "warnings": [],
            "errors": [msg],
            "duration_ms": 0.0,
        }

    output_stl.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if summary_out is not None:
            summary_out.parent.mkdir(parents=True, exist_ok=True)
            summary_path = summary_out
        else:
            tmp_dir_ctx = tempfile.TemporaryDirectory(prefix="scad-probe-summary-")
            summary_path = Path(tmp_dir_ctx.name) / "summary.json"

        cmd = build_compile_command(openscad_bin, input_scad, output_stl, summary_path, defines=defines)
        openscadpath_override: str | None = None

        proc, duration_ms, timed_out = _run_subprocess(cmd, timeout=timeout, env=None)
        if (
            not timed_out
            and proc is not None
            and _needs_bosl2_fallback(proc.returncode, proc.stderr, proc.stdout)
        ):
            fallback_dir = _resolve_preferred_openscadpath()
            if fallback_dir:
                openscadpath_override = fallback_dir
                override_env = _env_with_openscadpath(os.environ, fallback_dir)
                proc, duration_ms, timed_out = _run_subprocess(cmd, timeout=timeout, env=override_env)

        stderr_text = proc.stderr if proc is not None else ""
        stdout_text = proc.stdout if proc is not None else ""
        warnings, errors = parse_diagnostics(stderr_text, stdout_text)

        if timed_out or proc is None:
            msg = f"OpenSCAD compile timed out after {timeout}s"
            errors = [msg, *errors]
            return {
                "ok": False,
                "command": "compile",
                "input": str(input_scad),
                "output": str(output_stl),
                "summary_file": str(summary_out) if summary_out is not None else None,
                "openscad_bin": openscad_bin,
                "openscadpath_override": openscadpath_override,
                "duration_ms": duration_ms,
                "returncode": -1,
                "timed_out": True,
                "summary": None,
                "output_bytes": output_stl.stat().st_size if output_stl.is_file() else 0,
                "warnings": warnings,
                "errors": errors,
                "stderr": stderr_text,
                "stdout": stdout_text,
                "argv": cmd,
                "error": msg,
            }

        summary_data = parse_summary_json(summary_path)
        output_bytes = output_stl.stat().st_size if output_stl.is_file() else 0
        ok = proc.returncode == 0 and output_stl.is_file() and output_bytes > 0

        result: dict[str, Any] = {
            "ok": ok,
            "command": "compile",
            "input": str(input_scad),
            "output": str(output_stl),
            "output_bytes": output_bytes,
            "summary_file": str(summary_out) if summary_out is not None else None,
            "openscad_bin": openscad_bin,
            "openscadpath_override": openscadpath_override,
            "duration_ms": duration_ms,
            "returncode": proc.returncode,
            "timed_out": False,
            "summary": summary_data,
            "warnings": warnings,
            "errors": errors,
            "stderr": stderr_text,
            "stdout": stdout_text,
            "argv": cmd,
        }
        if not ok:
            if errors:
                result["error"] = errors[0]
            elif warnings:
                result["error"] = warnings[0]
            elif proc.returncode != 0:
                result["error"] = f"OpenSCAD compile failed with exit code {proc.returncode}"
            else:
                result["error"] = f"OpenSCAD compile did not produce non-empty output: {output_stl}"
        return result
    finally:
        if tmp_dir_ctx is not None:
            tmp_dir_ctx.cleanup()


def run_render(
    input_scad: Path,
    output_png: Path,
    *,
    view: str = "iso",
    size: str = DEFAULT_IMG_SIZE,
    defines: list[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Render a deterministic PNG preview via headless OpenSCAD Manifold."""
    if not input_scad.is_file():
        return {
            "ok": False,
            "command": "render",
            "input": str(input_scad),
            "output": str(output_png),
            "error": f"Input .scad file not found: {input_scad}",
            "warnings": [],
            "errors": [f"Input .scad file not found: {input_scad}"],
            "duration_ms": 0.0,
        }

    openscad_bin, _, resolve_err = resolve_openscad_bin()
    if openscad_bin is None:
        msg = resolve_err or "openscad.com not found"
        return {
            "ok": False,
            "command": "render",
            "input": str(input_scad),
            "output": str(output_png),
            "error": msg,
            "warnings": [],
            "errors": [msg],
            "duration_ms": 0.0,
        }

    try:
        cmd = build_render_command(
            openscad_bin,
            input_scad,
            output_png,
            view=view,
            size=size,
            defines=defines,
        )
    except ValueError as exc:
        msg = str(exc)
        return {
            "ok": False,
            "command": "render",
            "input": str(input_scad),
            "output": str(output_png),
            "error": msg,
            "warnings": [],
            "errors": [msg],
            "duration_ms": 0.0,
        }

    output_png.parent.mkdir(parents=True, exist_ok=True)
    openscadpath_override: str | None = None

    proc, duration_ms, timed_out = _run_subprocess(cmd, timeout=timeout, env=None)
    if (
        not timed_out
        and proc is not None
        and _needs_bosl2_fallback(proc.returncode, proc.stderr, proc.stdout)
    ):
        fallback_dir = _resolve_preferred_openscadpath()
        if fallback_dir:
            openscadpath_override = fallback_dir
            override_env = _env_with_openscadpath(os.environ, fallback_dir)
            proc, duration_ms, timed_out = _run_subprocess(cmd, timeout=timeout, env=override_env)

    stderr_text = proc.stderr if proc is not None else ""
    stdout_text = proc.stdout if proc is not None else ""
    warnings, errors = parse_diagnostics(stderr_text, stdout_text)

    if timed_out or proc is None:
        msg = f"OpenSCAD render timed out after {timeout}s"
        errors = [msg, *errors]
        return {
            "ok": False,
            "command": "render",
            "input": str(input_scad),
            "output": str(output_png),
            "output_bytes": output_png.stat().st_size if output_png.is_file() else 0,
            "view": view,
            "camera": CAMERA_PRESETS[view],
            "size": size,
            "openscad_bin": openscad_bin,
            "openscadpath_override": openscadpath_override,
            "duration_ms": duration_ms,
            "returncode": -1,
            "timed_out": True,
            "warnings": warnings,
            "errors": errors,
            "stderr": stderr_text,
            "stdout": stdout_text,
            "argv": cmd,
            "error": msg,
        }

    output_bytes = output_png.stat().st_size if output_png.is_file() else 0
    ok = proc.returncode == 0 and output_png.is_file() and output_bytes > 0

    result: dict[str, Any] = {
        "ok": ok,
        "command": "render",
        "input": str(input_scad),
        "output": str(output_png),
        "output_bytes": output_bytes,
        "view": view,
        "camera": CAMERA_PRESETS[view],
        "size": size,
        "openscad_bin": openscad_bin,
        "openscadpath_override": openscadpath_override,
        "duration_ms": duration_ms,
        "returncode": proc.returncode,
        "timed_out": False,
        "warnings": warnings,
        "errors": errors,
        "stderr": stderr_text,
        "stdout": stdout_text,
        "argv": cmd,
    }
    if not ok:
        if errors:
            result["error"] = errors[0]
        elif warnings:
            result["error"] = warnings[0]
        elif proc.returncode != 0:
            result["error"] = f"OpenSCAD render failed with exit code {proc.returncode}"
        else:
            result["error"] = f"OpenSCAD render did not produce non-empty PNG: {output_png}"
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=TOOL_CONTRACT["description"])
    parser.add_argument("--describe", action="store_true", help="Emit compact JSON tool contract and exit.")

    subparsers = parser.add_subparsers(dest="command")

    p_env = subparsers.add_parser("env-check", help="Verify openscad.com, Manifold backend, and BOSL2.")
    p_env.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Subprocess timeout in seconds (default: 30).",
    )

    p_compile = subparsers.add_parser("compile", help="Compile a .scad file to binary STL with summary JSON.")
    p_compile.add_argument("input", type=Path, help="Path to input .scad file.")
    p_compile.add_argument("--out", type=Path, required=True, help="Output .stl file path.")
    p_compile.add_argument("--summary-out", type=Path, default=None, help="Optional output path for summary JSON.")
    p_compile.add_argument(
        "--define",
        "-D",
        action="append",
        default=[],
        metavar="KEY=VAL",
        help="Define OpenSCAD parameter override (repeatable).",
    )
    p_compile.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Subprocess timeout in seconds (default: 30).",
    )

    p_render = subparsers.add_parser("render", help="Render a deterministic PNG view of a .scad file.")
    p_render.add_argument("input", type=Path, help="Path to input .scad file.")
    p_render.add_argument("--out", type=Path, required=True, help="Output .png file path.")
    p_render.add_argument(
        "--view",
        choices=tuple(CAMERA_PRESETS.keys()),
        default="iso",
        help="Deterministic camera preset (default: iso).",
    )
    p_render.add_argument(
        "--size",
        default=DEFAULT_IMG_SIZE,
        help=f"Output image size WIDTH,HEIGHT (default: {DEFAULT_IMG_SIZE}).",
    )
    p_render.add_argument(
        "--define",
        "-D",
        action="append",
        default=[],
        metavar="KEY=VAL",
        help="Define OpenSCAD parameter override (repeatable).",
    )
    p_render.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Subprocess timeout in seconds (default: 30).",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.describe:
        print(json.dumps(TOOL_CONTRACT, separators=(",", ":")))
        return 0

    if not args.command:
        payload = {
            "ok": False,
            "error": "Missing subcommand. Use --describe, env-check, compile, or render.",
        }
        print(json.dumps(payload, indent=2))
        return 2

    if args.timeout <= 0:
        payload = {
            "ok": False,
            "command": args.command,
            "error": f"Invalid --timeout {args.timeout}: must be > 0.",
        }
        print(json.dumps(payload, indent=2))
        return 2

    try:
        if args.command == "env-check":
            result = run_env_check(timeout=args.timeout)
        elif args.command == "compile":
            result = run_compile(
                args.input,
                args.out,
                summary_out=args.summary_out,
                defines=list(args.define or []),
                timeout=args.timeout,
            )
        elif args.command == "render":
            result = run_render(
                args.input,
                args.out,
                view=args.view,
                size=args.size,
                defines=list(args.define or []),
                timeout=args.timeout,
            )
        else:
            result = {"ok": False, "error": f"Unknown command: {args.command}"}
    except Exception as exc:  # noqa: BLE001
        result = {
            "ok": False,
            "command": args.command,
            "error": f"{type(exc).__name__}: {exc}",
        }

    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
