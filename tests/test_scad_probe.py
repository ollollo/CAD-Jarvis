#!/usr/bin/env python3
"""Cross-platform stdlib unittest suite for `.agents/tools/scad_probe.py`."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = REPO_ROOT / ".agents" / "tools" / "scad_probe.py"
BENCH_SCAD = REPO_ROOT / "workspace" / "examples" / "bench_enclosure.scad"


def _load_scad_probe() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("scad_probe_under_test", TOOL_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {TOOL_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scad_probe = _load_scad_probe()


def _live_openscad_and_bosl2_available() -> bool:
    bin_path, _, _ = scad_probe.resolve_openscad_bin()
    if not bin_path:
        return False
    bosl2 = scad_probe.discover_bosl2_library()
    return bool(bosl2.get("found"))


class TestScadProbeContract(unittest.TestCase):
    def test_describe_subprocess_contract(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(TOOL_PATH), "--describe"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        for key in ("name", "version", "description", "arguments", "returns", "examples", "env_refs"):
            self.assertIn(key, payload)
        self.assertEqual(payload["name"], "scad-probe")
        self.assertIn("OPENSCAD_BIN", payload["env_refs"])
        self.assertIn("OPENSCADPATH", payload["env_refs"])
        arg_names = {item["name"] for item in payload["arguments"]}
        self.assertIn("--describe", arg_names)
        self.assertIn("--define", arg_names)
        self.assertIn("--timeout", arg_names)

    def test_missing_subcommand_returns_json_error(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = scad_probe.main([])
        self.assertNotEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertIn("Missing subcommand", payload["error"])


class TestScadProbeCommandBuilding(unittest.TestCase):
    def test_build_compile_command_flags_and_defines(self) -> None:
        cmd = scad_probe.build_compile_command(
            "openscad.com",
            Path("model.scad"),
            Path("out.stl"),
            Path("summary.json"),
            defines=["length=100", "wall=3.5"],
        )
        self.assertEqual(cmd[0], "openscad.com")
        self.assertIn("--backend=manifold", cmd)
        self.assertIn("--hardwarnings", cmd)
        self.assertIn("--export-format=binstl", cmd)
        self.assertIn("--summary=geometry", cmd)
        self.assertIn("--summary=bounding-box", cmd)
        self.assertIn("--summary-file=summary.json", cmd)
        self.assertEqual(cmd[-3:], ["-o", "out.stl", "model.scad"])
        d_pairs = [(cmd[i], cmd[i + 1]) for i in range(len(cmd) - 1) if cmd[i] == "-D"]
        self.assertEqual(d_pairs, [("-D", "length=100"), ("-D", "wall=3.5")])

    def test_build_render_command_presets_and_validation(self) -> None:
        for view, expected_camera in scad_probe.CAMERA_PRESETS.items():
            with self.subTest(view=view):
                cmd = scad_probe.build_render_command(
                    "openscad.com",
                    Path("model.scad"),
                    Path("out.png"),
                    view=view,
                    size="640,480",
                    defines=["foo=1"],
                )
                self.assertIn("--backend=manifold", cmd)
                self.assertIn("--render", cmd)
                self.assertIn("--autocenter", cmd)
                self.assertIn("--viewall", cmd)
                self.assertIn("--projection=o", cmd)
                self.assertIn("--view=axes,scales,edges", cmd)
                self.assertIn("--imgsize=640,480", cmd)
                self.assertIn(f"--camera={expected_camera}", cmd)
                self.assertIn("-D", cmd)
                self.assertIn("foo=1", cmd)

        with self.assertRaises(ValueError):
            scad_probe.build_render_command("openscad.com", Path("m.scad"), Path("o.png"), view="bottom")
        with self.assertRaises(ValueError):
            scad_probe.build_render_command("openscad.com", Path("m.scad"), Path("o.png"), size="bad")


class TestScadProbeSafetyAndErrors(unittest.TestCase):
    def test_compile_subprocess_safety_and_summary_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dp = Path(tmp)
            scad = dp / "part.scad"
            stl = dp / "part.stl"
            summ = dp / "part_summary.json"
            scad.write_text("cube(10);\n", encoding="utf-8")

            def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                self.assertIsInstance(cmd, list)
                self.assertFalse(kwargs.get("shell", False))
                self.assertEqual(kwargs.get("encoding"), "utf-8")
                self.assertEqual(kwargs.get("errors"), "replace")
                self.assertEqual(kwargs.get("timeout"), 12.5)
                stl.write_bytes(b"\x00" * 184)
                summ.write_text(
                    json.dumps(
                        {
                            "geometry": {
                                "dimensions": 3,
                                "facets": 12,
                                "vertices": 8,
                                "simple": True,
                                "bounding_box": {
                                    "min": [0.0, 0.0, 0.0],
                                    "max": [10.0, 10.0, 10.0],
                                    "size": [10.0, 10.0, 10.0],
                                },
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with (
                mock.patch.object(scad_probe, "resolve_openscad_bin", return_value=("openscad.com", "PATH", None)),
                mock.patch.object(scad_probe.subprocess, "run", side_effect=fake_run),
            ):
                res = scad_probe.run_compile(
                    scad,
                    stl,
                    summary_out=summ,
                    defines=["a=1"],
                    timeout=12.5,
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["output_bytes"], 184)
            self.assertEqual(res["summary"]["facets"], 12)
            self.assertEqual(res["summary"]["vertices"], 8)
            self.assertTrue(res["summary"]["simple"])
            self.assertEqual(res["summary"]["bounding_box"]["size"], [10.0, 10.0, 10.0])

    def test_compile_timeout_returns_structured_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dp = Path(tmp)
            scad = dp / "slow.scad"
            stl = dp / "slow.stl"
            scad.write_text("cube(10);\n", encoding="utf-8")

            timeout_exc = subprocess.TimeoutExpired(
                cmd=["openscad.com"],
                timeout=5.0,
                output="",
                stderr="WARNING: slow geometry\n",
            )
            with (
                mock.patch.object(scad_probe, "resolve_openscad_bin", return_value=("openscad.com", "PATH", None)),
                mock.patch.object(scad_probe.subprocess, "run", side_effect=timeout_exc),
            ):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = scad_probe.main(["compile", str(scad), "--out", str(stl), "--timeout", "5"])

            self.assertEqual(rc, 1)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["ok"])
            self.assertTrue(payload["timed_out"])
            self.assertIn("timed out", payload["error"].lower())
            self.assertEqual(payload["warnings"], ["WARNING: slow geometry"])

    def test_compile_stderr_and_stdout_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dp = Path(tmp)
            scad = dp / "broken.scad"
            stl = dp / "broken.stl"
            scad.write_text("cube(10;\n", encoding="utf-8")

            fake_proc = subprocess.CompletedProcess(
                ["openscad.com"],
                returncode=1,
                stdout="WARNING: unknown var x\n",
                stderr="ERROR: Parser error: syntax error\n",
            )
            with (
                mock.patch.object(scad_probe, "resolve_openscad_bin", return_value=("openscad.com", "PATH", None)),
                mock.patch.object(scad_probe.subprocess, "run", return_value=fake_proc),
            ):
                res = scad_probe.run_compile(scad, stl)

            self.assertFalse(res["ok"])
            self.assertEqual(res["returncode"], 1)
            self.assertEqual(res["errors"], ["ERROR: Parser error: syntax error"])
            self.assertEqual(res["warnings"], ["WARNING: unknown var x"])
            self.assertEqual(res["error"], "ERROR: Parser error: syntax error")

    def test_compile_retries_with_bosl2_openscadpath_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dp = Path(tmp)
            scad = dp / "uses_bosl2.scad"
            stl = dp / "uses_bosl2.stl"
            scad.write_text("include <BOSL2/std.scad>\ncuboid(10);\n", encoding="utf-8")

            calls: list[dict[str, object]] = []

            def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                calls.append({"cmd": cmd, "env": kwargs.get("env")})
                if len(calls) == 1:
                    return subprocess.CompletedProcess(
                        cmd,
                        1,
                        stdout="WARNING: Can't find include file 'BOSL2/std.scad'.\n",
                        stderr="",
                    )
                stl.write_bytes(b"\x01" * 134)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with (
                mock.patch.object(scad_probe, "resolve_openscad_bin", return_value=("openscad.com", "PATH", None)),
                mock.patch.object(scad_probe, "_resolve_preferred_openscadpath", return_value=r"C:\FAKE~1\LIBRAR~1"),
                mock.patch.object(scad_probe.subprocess, "run", side_effect=fake_run),
            ):
                res = scad_probe.run_compile(scad, stl)

            self.assertTrue(res["ok"])
            self.assertEqual(len(calls), 2)
            self.assertIsNone(calls[0]["env"])
            retry_env = calls[1]["env"]
            assert isinstance(retry_env, dict)
            self.assertIn(r"C:\FAKE~1\LIBRAR~1", retry_env["OPENSCADPATH"])
            self.assertEqual(res["openscadpath_override"], r"C:\FAKE~1\LIBRAR~1")


class TestWindowsAndBosl2PathResolution(unittest.TestCase):
    def test_resolve_openscad_bin_priority_and_gui_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dp = Path(tmp)
            env_bin = dp / "openscad.com"
            env_bin.write_text("", encoding="utf-8")
            fallback_bin = dp / "fallback" / "openscad.com"
            fallback_bin.parent.mkdir()
            fallback_bin.write_text("", encoding="utf-8")

            # 1. OPENSCAD_BIN wins over PATH and fallback
            path, source, err = scad_probe.resolve_openscad_bin(
                env={"OPENSCAD_BIN": str(env_bin)},
                default_fallback=fallback_bin,
            )
            self.assertEqual(path, str(env_bin))
            self.assertEqual(source, "env:OPENSCAD_BIN")
            self.assertIsNone(err)

            # 2. openscad.exe in OPENSCAD_BIN is strictly rejected
            path, source, err = scad_probe.resolve_openscad_bin(
                env={"OPENSCAD_BIN": r"C:\Program Files\OpenSCAD (Nightly)\openscad.exe"},
                default_fallback=fallback_bin,
            )
            self.assertIsNone(path)
            self.assertIn("openscad.exe", err or "")

            # 3. PATH wins over default fallback when OPENSCAD_BIN is unset
            with mock.patch.object(scad_probe.shutil, "which", return_value="/usr/local/bin/openscad.com"):
                path, source, err = scad_probe.resolve_openscad_bin(env={}, default_fallback=fallback_bin)
            self.assertEqual(path, "/usr/local/bin/openscad.com")
            self.assertEqual(source, "PATH")
            self.assertIsNone(err)

            # 4. Fallback used when neither OPENSCAD_BIN nor PATH finds openscad.com
            with mock.patch.object(scad_probe.shutil, "which", return_value=None):
                path, source, err = scad_probe.resolve_openscad_bin(env={}, default_fallback=fallback_bin)
            self.assertEqual(path, str(fallback_bin))
            self.assertEqual(source, "default_fallback")
            self.assertIsNone(err)

    def test_discover_bosl2_onedrive_cyrillic_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            std_scad = fake_home / "OneDrive" / "Документы" / "OpenSCAD" / "libraries" / "BOSL2" / "std.scad"
            std_scad.parent.mkdir(parents=True)
            std_scad.write_text("// mock BOSL2\n", encoding="utf-8")

            with mock.patch.object(scad_probe, "to_windows_short_path", return_value=r"C:\Users\demo\OneDrive\7496~1\OpenSCAD\LIBRAR~1"):
                info = scad_probe.discover_bosl2_library(env={}, home=fake_home, info_library_paths=[])

            self.assertTrue(info["found"])
            self.assertEqual(info["source"], "fallback:OneDrive_ru")
            self.assertEqual(info["std_scad_path"], str(std_scad))
            self.assertEqual(info["short_library_dir"], r"C:\Users\demo\OneDrive\7496~1\OpenSCAD\LIBRAR~1")

    def test_to_windows_short_path_fallback_when_non_nt_or_disabled(self) -> None:
        sample = Path("/tmp/OneDrive/Документы/OpenSCAD/libraries")
        with mock.patch.object(scad_probe.os, "name", "posix"):
            self.assertEqual(scad_probe.to_windows_short_path(sample), str(sample))

        fake_kernel32 = mock.MagicMock()
        fake_kernel32.GetShortPathNameW.return_value = 0
        fake_windll = types.SimpleNamespace(kernel32=fake_kernel32)
        with (
            mock.patch.object(scad_probe.os, "name", "nt"),
            mock.patch.object(scad_probe.ctypes, "windll", fake_windll, create=True),
        ):
            self.assertEqual(scad_probe.to_windows_short_path(sample), str(sample))


class TestScadProbeLiveIntegration(unittest.TestCase):
    @unittest.skipUnless(
        _live_openscad_and_bosl2_available() and BENCH_SCAD.is_file(),
        "Live OpenSCAD (openscad.com) + BOSL2 environment not available on this host.",
    )
    def test_live_compile_bosl2_benchmark_with_define(self) -> None:
        with tempfile.TemporaryDirectory(prefix="scad-probe-live-") as tmp:
            dp = Path(tmp)
            out_stl = dp / "bench_live.stl"
            out_summary = dp / "bench_live_summary.json"
            res = scad_probe.run_compile(
                BENCH_SCAD,
                out_stl,
                summary_out=out_summary,
                defines=["length=90"],
                timeout=30.0,
            )
            self.assertTrue(res["ok"], f"Live compile failed: {res}")
            self.assertGreater(res["output_bytes"], 84)
            self.assertIsNotNone(res["summary"])
            self.assertTrue(res["summary"]["simple"])
            self.assertEqual(res["summary"]["bounding_box"]["size"], [90.0, 50.0, 24.0])


if __name__ == "__main__":
    unittest.main()
