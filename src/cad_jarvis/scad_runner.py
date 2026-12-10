"""Compact headless OpenSCAD (Manifold) runner for Windows-first execution."""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_WIN_OPENSCAD_BIN = Path(r"C:\Program Files\OpenSCAD (Nightly)\openscad.com")
CAMERA_PRESETS: dict[str, str] = {
    "iso": "0,0,0,55,0,25,100",
    "front": "0,0,0,90,0,0,100",
    "top": "0,0,0,0,0,0,100",
    "right": "0,0,0,90,0,90,100",
}
_BOSL2_MISSING_RE = re.compile(
    r"(?:Can't (?:find|open) (?:include|use) file ['\"]BOSL2/|BOSL2/std\.scad)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CompileResult:
    """Structured result of headless OpenSCAD binary STL compilation."""

    ok: bool
    duration_ms: float
    stl_path: Path
    summary: dict[str, Any] | None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    returncode: int = -1
    timed_out: bool = False
    summary_path: Path | None = None
    output_bytes: int = 0


@dataclass(frozen=True)
class RenderResult:
    """Structured result of headless OpenSCAD orthographic PNG rendering."""

    ok: bool
    duration_ms: float
    png_path: Path
    view: str
    size: tuple[int, int]
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    returncode: int = -1
    timed_out: bool = False
    output_bytes: int = 0


def to_windows_short_path(path: Path) -> str:
    """Convert a Windows path to 8.3 short form via GetShortPathNameW."""
    raw = str(path)
    if os.name != "nt":
        return raw
    try:
        get_short = ctypes.windll.kernel32.GetShortPathNameW  # type: ignore[attr-defined]
        get_short.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        get_short.restype = ctypes.c_uint
        buf = ctypes.create_unicode_buffer(max(len(raw) + 64, 512))
        needed = int(get_short(raw, buf, len(buf)))
        if needed > len(buf):
            buf = ctypes.create_unicode_buffer(needed + 1)
            needed = int(get_short(raw, buf, needed + 1))
        if needed > 0 and buf.value:
            return buf.value
    except (AttributeError, OSError, ValueError):
        pass
    return raw


def _is_gui_binary(path_str: str) -> bool:
    return Path(path_str).name.lower() == "openscad.exe"


def resolve_openscad_bin(
    env: Mapping[str, str] | None = None,
    default_fallback: Path = DEFAULT_WIN_OPENSCAD_BIN,
) -> tuple[str | None, str, str | None]:
    """Resolve openscad.com via OPENSCAD_BIN -> PATH -> Windows Nightly default."""
    env_map = os.environ if env is None else env
    env_bin = (env_map.get("OPENSCAD_BIN") or "").strip()
    if env_bin:
        if _is_gui_binary(env_bin):
            return None, "env:OPENSCAD_BIN", "Forbidden GUI binary 'openscad.exe'; use 'openscad.com'."
        if Path(env_bin).is_file():
            return str(Path(env_bin)), "env:OPENSCAD_BIN", None
        found = shutil.which(env_bin)
        if found:
            if _is_gui_binary(found):
                return None, "env:OPENSCAD_BIN", "OPENSCAD_BIN resolved to 'openscad.exe'; use 'openscad.com'."
            return found, "env:OPENSCAD_BIN", None
        return None, "env:OPENSCAD_BIN", f"OPENSCAD_BIN points to missing executable: {env_bin}"
    on_path = shutil.which("openscad.com")
    if on_path:
        return on_path, "PATH", None
    if default_fallback.is_file():
        return str(default_fallback), "default_fallback", None
    return None, "not_found", "openscad.com not found via OPENSCAD_BIN, PATH, or default Windows Nightly path."


def parse_diagnostics(stderr_text: str, stdout_text: str = "") -> tuple[list[str], list[str]]:
    """Collect WARNING/DEPRECATED and ERROR diagnostics from both stderr and stdout."""
    warnings: list[str] = []
    errors: list[str] = []
    for stream in (stderr_text, stdout_text):
        for raw_line in stream.splitlines():
            line = raw_line.strip()
            upper = line.upper()
            if (upper.startswith("WARNING:") or upper.startswith("DEPRECATED:")) and line not in warnings:
                warnings.append(line)
            elif upper.startswith("ERROR:") and line not in errors:
                errors.append(line)
    return warnings, errors


def parse_summary_json(summary_path: Path) -> dict[str, Any] | None:
    """Parse OpenSCAD --summary-file JSON into normalized geometry fields."""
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
    return {k: geom.get(k) for k in ("dimensions", "facets", "vertices", "simple", "bounding_box")} | {"raw": raw}


def _normalize_defines(defines: Sequence[str] | Mapping[str, Any] | None) -> list[str]:
    if not defines:
        return []
    if not isinstance(defines, Mapping):
        return [str(item) for item in defines]
    return [
        f"{k}={'true' if v else 'false'}" if isinstance(v, bool)
        else (f"{k}={json.dumps(v)}" if isinstance(v, str) else f"{k}={v}")
        for k, v in defines.items()
    ]


def _discover_bosl2_short_dir(env: Mapping[str, str] | None = None) -> str | None:
    env_map = os.environ if env is None else env
    home = Path(env_map["USERPROFILE"]) if env_map.get("USERPROFILE") else Path.home()
    raw_path = (env_map.get("OPENSCADPATH") or "").strip()
    candidates = [Path(p.strip()) for p in raw_path.split(os.pathsep) if p.strip()] + [
        home / "OneDrive" / "Документы" / "OpenSCAD" / "libraries",
        home / "OneDrive" / "Documents" / "OpenSCAD" / "libraries",
        home / "Documents" / "OpenSCAD" / "libraries",
        home / ".local" / "share" / "OpenSCAD" / "libraries",
    ]
    for lib_dir in candidates:
        if (lib_dir / "BOSL2" / "std.scad").is_file():
            return to_windows_short_path(lib_dir)
    return None


def _run_openscad(cmd: list[str], *, timeout: float) -> tuple[int, list[str], list[str], float, bool]:
    start = time.perf_counter()

    def _invoke(env_override: dict[str, str] | None) -> tuple[subprocess.CompletedProcess[str], bool]:
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False, shell=False, env=env_override,
            )
            return proc, False
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            return subprocess.CompletedProcess(cmd, returncode=-1, stdout=out, stderr=err), True

    proc, timed_out = _invoke(None)
    if not timed_out and proc.returncode != 0 and _BOSL2_MISSING_RE.search(f"{proc.stderr}\n{proc.stdout}"):
        bosl2_dir = _discover_bosl2_short_dir()
        if bosl2_dir:
            env_override = dict(os.environ)
            existing = (env_override.get("OPENSCADPATH") or "").strip()
            env_override["OPENSCADPATH"] = f"{bosl2_dir}{os.pathsep}{existing}" if existing else bosl2_dir
            proc, timed_out = _invoke(env_override)

    duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
    warnings, errors = parse_diagnostics(proc.stderr or "", proc.stdout or "")
    return proc.returncode, warnings, errors, duration_ms, timed_out


def compile_stl(
    scad_path: str | Path,
    stl_path: str | Path,
    summary_path: str | Path | None = None,
    defines: Sequence[str] | Mapping[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> CompileResult:
    """Compile a .scad file to binary STL via openscad.com --backend=manifold."""
    src, dst = Path(scad_path), Path(stl_path)
    explicit_summary = Path(summary_path) if summary_path is not None else None
    if not src.is_file():
        return CompileResult(False, 0.0, dst, None, [], [f"Input .scad file not found: {src}"], -1)
    openscad_bin, _, resolve_err = resolve_openscad_bin()
    if openscad_bin is None:
        return CompileResult(False, 0.0, dst, None, [], [resolve_err or "openscad.com not found"], -1)

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if explicit_summary is not None:
            explicit_summary.parent.mkdir(parents=True, exist_ok=True)
            eff_summary = explicit_summary
        else:
            tmp_ctx = tempfile.TemporaryDirectory(prefix="cad-jarvis-summary-")
            eff_summary = Path(tmp_ctx.name) / "summary.json"

        cmd = [
            openscad_bin, "--backend=manifold", "--hardwarnings", "--export-format=binstl",
            "--summary=geometry", "--summary=bounding-box", f"--summary-file={eff_summary}",
        ]
        for item in _normalize_defines(defines):
            cmd.extend(["-D", item])
        cmd.extend(["-o", str(dst), str(src)])

        rc, warnings, errors, duration_ms, timed_out = _run_openscad(cmd, timeout=timeout)
        out_bytes = dst.stat().st_size if dst.is_file() else 0
        if timed_out:
            return CompileResult(
                False, duration_ms, dst, None, warnings, [f"OpenSCAD compile timed out after {timeout}s", *errors],
                -1, True, explicit_summary, out_bytes,
            )
        summary = parse_summary_json(eff_summary)
        ok = rc == 0 and dst.is_file() and out_bytes > 0
        if not ok and not errors:
            errors.append(f"OpenSCAD compile failed with exit code {rc}.")
        return CompileResult(ok, duration_ms, dst, summary, warnings, errors, rc, False, explicit_summary, out_bytes)
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def render_png(
    scad_path: str | Path,
    png_path: str | Path,
    view: str = "iso",
    size: tuple[int, int] = (512, 512),
    defines: Sequence[str] | Mapping[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> RenderResult:
    """Render an orthographic PNG view using deterministic camera presets."""
    src, dst = Path(scad_path), Path(png_path)
    if view not in CAMERA_PRESETS:
        raise ValueError(f"Unsupported view '{view}'. Choose from: {', '.join(CAMERA_PRESETS)}")
    if len(size) != 2 or size[0] <= 0 or size[1] <= 0:
        raise ValueError(f"Invalid render size {size!r}; expected positive (width, height).")
    if not src.is_file():
        return RenderResult(False, 0.0, dst, view, size, [], [f"Input .scad file not found: {src}"], -1)
    openscad_bin, _, resolve_err = resolve_openscad_bin()
    if openscad_bin is None:
        return RenderResult(False, 0.0, dst, view, size, [], [resolve_err or "openscad.com not found"], -1)

    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        openscad_bin, "--backend=manifold", "--render", "--autocenter", "--viewall",
        "--projection=o", "--view=axes,scales,edges", f"--imgsize={size[0]},{size[1]}",
        f"--camera={CAMERA_PRESETS[view]}",
    ]
    for item in _normalize_defines(defines):
        cmd.extend(["-D", item])
    cmd.extend(["-o", str(dst), str(src)])

    rc, warnings, errors, duration_ms, timed_out = _run_openscad(cmd, timeout=timeout)
    out_bytes = dst.stat().st_size if dst.is_file() else 0
    if timed_out:
        return RenderResult(
            False, duration_ms, dst, view, size, warnings,
            [f"OpenSCAD render timed out after {timeout}s", *errors], -1, True, out_bytes,
        )
    ok = rc == 0 and dst.is_file() and out_bytes > 0
    if not ok and not errors:
        errors.append(f"OpenSCAD render failed with exit code {rc}.")
    return RenderResult(ok, duration_ms, dst, view, size, warnings, errors, rc, False, out_bytes)
