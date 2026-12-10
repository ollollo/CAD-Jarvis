#!/usr/bin/env python3
"""Stdlib unittest suite covering the 4x4 (harness, model) matrix, adapters, idempotency, sync, and invariants."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SEED_DIR = REPO_ROOT / ".seed"
SCRIPTS_DIR = SEED_DIR / "scripts"
for _path in (str(SEED_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from adapters import toml_writer, yaml_writer  # noqa: E402
from compat import HARNESSES, MODELS, NATIVE_COMPAT, PROXY_COMPAT, validate_pair  # noqa: E402


def _copy_template(dst: Path) -> None:
    def _ignore(_src: str, names: list[str]) -> set[str]:
        return {n for n in names if n in {".git", "__pycache__", ".venv", "venv", ".env"}}

    shutil.copytree(REPO_ROOT, dst, ignore=_ignore, dirs_exist_ok=True)


def _run_py(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


class TestProjectSeedMatrix(unittest.TestCase):
    def test_template_repo_verifies(self) -> None:
        proc = _run_py(REPO_ROOT / ".seed" / "scripts" / "verify.py", "--root", str(REPO_ROOT), cwd=REPO_ROOT)
        self.assertEqual(proc.returncode, 0, f"verify.py failed on template repo:\n{proc.stdout}\n{proc.stderr}")

    def test_all_native_pairs_hydrate_and_verify(self) -> None:
        for harness in HARNESSES:
            for model in NATIVE_COMPAT[harness]:
                with self.subTest(harness=harness, model=model):
                    with tempfile.TemporaryDirectory(prefix=f"seed-native-{harness}-{model}-") as tmp:
                        work = Path(tmp) / "proj"
                        _copy_template(work)

                        hyd = _run_py(
                            work / ".seed" / "scripts" / "hydrate.py",
                            "--root",
                            str(work),
                            "--project-name",
                            f"demo-{harness}-{model}",
                            "--harness",
                            harness,
                            "--model",
                            model,
                            cwd=work,
                        )
                        self.assertEqual(hyd.returncode, 0, f"hydrate failed:\n{hyd.stdout}\n{hyd.stderr}")

                        ver = _run_py(work / ".seed" / "scripts" / "verify.py", "--root", str(work), cwd=work)
                        self.assertEqual(ver.returncode, 0, f"verify failed:\n{ver.stdout}\n{ver.stderr}")

                        caps = json.loads((work / ".seed" / "capabilities.json").read_text(encoding="utf-8"))
                        expected_mcps = {
                            name
                            for name, cfg in (caps.get("mcp_servers") or {}).items()
                            if isinstance(cfg, dict) and cfg.get("enabled", True)
                        }

                        # Harness-specific artifact assertions
                        if harness == "codex":
                            cfg_path = work / ".codex" / "config.toml"
                            self.assertTrue(cfg_path.is_file())
                            parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
                            self.assertEqual(set(parsed["mcp_servers"].keys()), expected_mcps)
                            self.assertNotIn("model_provider", parsed)
                        elif harness == "claude-code":
                            self.assertTrue((work / "CLAUDE.md").is_file())
                            settings = json.loads((work / ".claude" / "settings.json").read_text(encoding="utf-8"))
                            self.assertEqual(settings["envRefs"], {})
                            mcp = json.loads((work / ".mcp.json").read_text(encoding="utf-8"))
                            self.assertEqual(set(mcp["mcpServers"].keys()), expected_mcps)
                            self.assertTrue((work / ".claude" / "skills" / "capability-forge" / "SKILL.md").is_file())
                            self.assertTrue((work / ".claude" / "skills" / "project-memory" / "SKILL.md").is_file())
                        elif harness == "antigravity":
                            rule_path = work / ".agents" / "rules" / "project-seed.md"
                            self.assertTrue(rule_path.is_file())
                            meta, _ = yaml_writer.parse_frontmatter(rule_path.read_text(encoding="utf-8"))
                            self.assertEqual(meta["trigger"], "always_on")
                            mcp = json.loads((work / ".agents" / "mcp.json").read_text(encoding="utf-8"))
                            self.assertEqual(set(mcp["mcpServers"].keys()), expected_mcps)
                        elif harness == "dsh":
                            yaml_path = work / ".dsh" / "config.yaml"
                            self.assertTrue(yaml_path.is_file())
                            raw = yaml_path.read_text(encoding="utf-8")
                            self.assertEqual(yaml_writer.validate_yaml_subset(raw), [])
                            self.assertIn("mode: native", raw)

    def test_non_native_pairs_rejected_without_proxy(self) -> None:
        for harness in HARNESSES:
            for model in PROXY_COMPAT[harness]:
                with self.subTest(harness=harness, model=model):
                    res = validate_pair(harness, model, allow_proxy=False)
                    self.assertFalse(res.ok)
                    self.assertEqual(res.mode, "invalid")

                    with tempfile.TemporaryDirectory(prefix=f"seed-reject-{harness}-{model}-") as tmp:
                        work = Path(tmp) / "proj"
                        _copy_template(work)
                        before_state = json.loads((work / ".seed" / "seed.json").read_text(encoding="utf-8"))
                        hyd = _run_py(
                            work / ".seed" / "scripts" / "hydrate.py",
                            "--root",
                            str(work),
                            "--project-name",
                            "blocked-proj",
                            "--harness",
                            harness,
                            "--model",
                            model,
                            cwd=work,
                        )
                        self.assertNotEqual(hyd.returncode, 0)
                        seed_state = json.loads((work / ".seed" / "seed.json").read_text(encoding="utf-8"))
                        self.assertEqual(seed_state, before_state)

    def test_non_native_pairs_allowed_with_proxy(self) -> None:
        for harness in HARNESSES:
            for model in PROXY_COMPAT[harness]:
                with self.subTest(harness=harness, model=model):
                    with tempfile.TemporaryDirectory(prefix=f"seed-proxy-{harness}-{model}-") as tmp:
                        work = Path(tmp) / "proj"
                        _copy_template(work)

                        hyd = _run_py(
                            work / ".seed" / "scripts" / "hydrate.py",
                            "--root",
                            str(work),
                            "--project-name",
                            f"proxy-{harness}-{model}",
                            "--harness",
                            harness,
                            "--model",
                            model,
                            "--allow-proxy",
                            cwd=work,
                        )
                        self.assertEqual(hyd.returncode, 0, f"proxy hydrate failed:\n{hyd.stdout}\n{hyd.stderr}")

                        ver = _run_py(work / ".seed" / "scripts" / "verify.py", "--root", str(work), cwd=work)
                        self.assertEqual(ver.returncode, 0, f"proxy verify failed:\n{ver.stdout}\n{ver.stderr}")

                        seed_state = json.loads((work / ".seed" / "seed.json").read_text(encoding="utf-8"))
                        self.assertTrue(seed_state["allow_proxy"])
                        self.assertEqual(seed_state["routing_mode"], "proxy")
                        if harness == "codex":
                            parsed = tomllib.loads((work / ".codex" / "config.toml").read_text(encoding="utf-8"))
                            self.assertEqual(parsed["model_provider"], "seed_proxy")
                            self.assertEqual(parsed["model_providers"]["seed_proxy"]["env_key"], "SEED_PROXY_API_KEY")

    def test_unknown_harness_and_model_rejected_even_with_proxy(self) -> None:
        for harness, model in (("unknown-harness", "gpt"), ("codex", "llama"), ("bad", "bad")):
            for allow_proxy in (False, True):
                res = validate_pair(harness, model, allow_proxy=allow_proxy)
                self.assertFalse(res.ok)
                self.assertEqual(res.mode, "invalid")

        proc = _run_py(
            REPO_ROOT / ".seed" / "scripts" / "compat.py",
            "--harness",
            "unknown-harness",
            "--model",
            "gpt",
            "--allow-proxy",
            cwd=REPO_ROOT,
        )
        self.assertEqual(proc.returncode, 1)

    def test_sync_adapters_is_idempotent_and_preserves_project_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="seed-sync-adapters-") as tmp:
            work = Path(tmp) / "proj"
            _copy_template(work)

            # Create sentinel inside .git to verify .git is untouched
            git_dir = work / ".git"
            git_dir.mkdir(exist_ok=True)
            sentinel = git_dir / "SEED_SENTINEL"
            sentinel.write_text("do-not-touch\n", encoding="utf-8")

            # Initial hydration: codex + gpt
            hyd1 = _run_py(
                work / ".seed" / "scripts" / "hydrate.py",
                "--root",
                str(work),
                "--project-name",
                "acme-platform",
                "--harness",
                "codex",
                "--model",
                "gpt",
                cwd=work,
            )
            self.assertEqual(hyd1.returncode, 0, hyd1.stderr)

            # User customizes AGENTS.md, docs/architecture.md, and .gitignore
            agents_path = work / "AGENTS.md"
            custom_rule = "\n- CUSTOM_PROJECT_RULE: Always run `make lint`.\n"
            agents_path.write_text(agents_path.read_text(encoding="utf-8") + custom_rule, encoding="utf-8")

            arch_path = work / "docs" / "architecture.md"
            custom_arch = "\n## Custom Service Notes\nPayment worker runs on queue X.\n"
            arch_path.write_text(arch_path.read_text(encoding="utf-8") + custom_arch, encoding="utf-8")

            gi_path = work / ".gitignore"
            custom_ignore = "\n# User ignore\nbuild_artifacts/\n"
            gi_path.write_text(gi_path.read_text(encoding="utf-8") + custom_ignore, encoding="utf-8")

            # Repeat idempotent sync without changing harness/model
            sync1 = _run_py(
                work / ".seed" / "scripts" / "hydrate.py",
                "--root",
                str(work),
                "--sync-adapters",
                cwd=work,
            )
            self.assertEqual(sync1.returncode, 0, sync1.stderr)
            self.assertIn("CUSTOM_PROJECT_RULE", agents_path.read_text(encoding="utf-8"))
            self.assertIn("Payment worker runs on queue X.", arch_path.read_text(encoding="utf-8"))
            self.assertIn("build_artifacts/", gi_path.read_text(encoding="utf-8"))
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do-not-touch\n")

            # Switch harness & model via --sync-adapters: claude-code + claude
            sync2 = _run_py(
                work / ".seed" / "scripts" / "hydrate.py",
                "--root",
                str(work),
                "--sync-adapters",
                "--harness",
                "claude-code",
                "--model",
                "claude",
                cwd=work,
            )
            self.assertEqual(sync2.returncode, 0, sync2.stderr)
            self.assertFalse((work / ".codex" / "config.toml").exists())
            self.assertTrue((work / "CLAUDE.md").is_file())
            self.assertTrue((work / ".claude" / "settings.json").is_file())
            self.assertIn("Model Overlay: Claude", agents_path.read_text(encoding="utf-8"))
            self.assertIn("CUSTOM_PROJECT_RULE", agents_path.read_text(encoding="utf-8"))
            self.assertIn("Payment worker runs on queue X.", arch_path.read_text(encoding="utf-8"))
            self.assertIn("build_artifacts/", gi_path.read_text(encoding="utf-8"))
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do-not-touch\n")

            ver2 = _run_py(work / ".seed" / "scripts" / "verify.py", "--root", str(work), cwd=work)
            self.assertEqual(ver2.returncode, 0, ver2.stdout)

            # Switch again to dsh + grok
            sync3 = _run_py(
                work / ".seed" / "scripts" / "hydrate.py",
                "--root",
                str(work),
                "--sync-adapters",
                "--harness",
                "dsh",
                "--model",
                "grok",
                cwd=work,
            )
            self.assertEqual(sync3.returncode, 0, sync3.stderr)
            self.assertFalse((work / "CLAUDE.md").exists())
            self.assertFalse((work / ".claude").exists())
            self.assertTrue((work / ".dsh" / "config.yaml").is_file())
            self.assertIn("Model Overlay: Grok", agents_path.read_text(encoding="utf-8"))
            self.assertIn("CUSTOM_PROJECT_RULE", agents_path.read_text(encoding="utf-8"))

            ver3 = _run_py(work / ".seed" / "scripts" / "verify.py", "--root", str(work), cwd=work)
            self.assertEqual(ver3.returncode, 0, ver3.stdout)

    def test_sync_seed_dry_run_and_apply_protects_project_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="seed-upstream-") as tmp:
            upstream = Path(tmp) / "upstream"
            downstream = Path(tmp) / "downstream"
            _copy_template(upstream)
            _copy_template(downstream)

            # Hydrate downstream and customize protected files
            hyd = _run_py(
                downstream / ".seed" / "scripts" / "hydrate.py",
                "--root",
                str(downstream),
                "--project-name",
                "downstream-app",
                "--harness",
                "antigravity",
                "--model",
                "gemini",
                cwd=downstream,
            )
            self.assertEqual(hyd.returncode, 0, hyd.stderr)
            orig_agents = (downstream / "AGENTS.md").read_text(encoding="utf-8")
            orig_arch = (downstream / "docs" / "architecture.md").read_text(encoding="utf-8")

            # Mutate an upstream file and a protected file in upstream
            up_profile = upstream / ".seed" / "model-profiles" / "gemini.md"
            up_profile.write_text(
                up_profile.read_text(encoding="utf-8") + "- Upstream test rule marker.\n",
                encoding="utf-8",
            )
            (upstream / "AGENTS.md").write_text("# Upstream template meta-AGENTS\n", encoding="utf-8")

            # Dry-run should preview diff without modifying downstream
            dry = _run_py(
                downstream / ".seed" / "scripts" / "sync_seed.py",
                "--root",
                str(downstream),
                "--source",
                str(upstream),
                cwd=downstream,
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn("DRY-RUN", dry.stdout)
            self.assertIn(".seed/model-profiles/gemini.md", dry.stdout)
            self.assertNotIn("Upstream test rule marker.", (downstream / ".seed" / "model-profiles" / "gemini.md").read_text(encoding="utf-8"))

            # Apply should update upstream path and keep protected files intact
            apply_proc = _run_py(
                downstream / ".seed" / "scripts" / "sync_seed.py",
                "--root",
                str(downstream),
                "--source",
                str(upstream),
                "--apply",
                cwd=downstream,
            )
            self.assertEqual(apply_proc.returncode, 0, apply_proc.stderr)
            self.assertIn("Upstream test rule marker.", (downstream / ".seed" / "model-profiles" / "gemini.md").read_text(encoding="utf-8"))
            self.assertEqual((downstream / "AGENTS.md").read_text(encoding="utf-8"), orig_agents)
            self.assertEqual((downstream / "docs" / "architecture.md").read_text(encoding="utf-8"), orig_arch)

    def test_toml_and_yaml_writers_roundtrip_edge_cases(self) -> None:
        toml_data = {
            "title": 'line1\nline2 "quoted" \\ slash',
            "enabled": True,
            "retries": 3,
            "ratio": 0.75,
            "tags": ["a", "b:c"],
            "empty_section": {},
            "nested": {"dotted.key": "ok", "items": [1, 2, 3]},
        }
        rendered_toml = toml_writer.dumps_verified(toml_data)
        self.assertEqual(tomllib.loads(rendered_toml), toml_data)

        yaml_data = {
            "flag_str": "yes",
            "bool_val": True,
            "num_str": "12345",
            "colon_str": "http://example.com:8080",
            "empty_map": {},
            "empty_list": [],
            "nested": {"items": ["alpha", "null", "beta # comment"]},
        }
        rendered_yaml = yaml_writer.dumps(yaml_data)
        self.assertEqual(yaml_writer.validate_yaml_subset(rendered_yaml), [])
        self.assertIn('flag_str: "yes"', rendered_yaml)
        self.assertIn("bool_val: true", rendered_yaml)
        self.assertIn('num_str: "12345"', rendered_yaml)

        fm_doc = yaml_writer.render_frontmatter({"name": "demo-skill", "description": "Test: skill"}, "# Body\n")
        meta, body = yaml_writer.parse_frontmatter(fm_doc)
        self.assertEqual(meta["name"], "demo-skill")
        self.assertEqual(meta["description"], "Test: skill")
        self.assertIn("# Body", body)

    def test_verify_catches_invariant_violations(self) -> None:
        # 1. Oversized AGENTS.md (> 24 KB)
        with tempfile.TemporaryDirectory(prefix="seed-neg-size-") as tmp:
            work = Path(tmp) / "proj"
            _copy_template(work)
            (work / "AGENTS.md").write_text("# Huge\n" + ("x" * 25000), encoding="utf-8")
            proc = _run_py(work / ".seed" / "scripts" / "verify.py", "--root", str(work), cwd=work)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("[FAIL] rule_size_limit", proc.stdout)

        # 2. Nested skill folder (violates flat layout invariant)
        with tempfile.TemporaryDirectory(prefix="seed-neg-flat-") as tmp:
            work = Path(tmp) / "proj"
            _copy_template(work)
            nested_skill = work / ".agents" / "skills" / "core" / "nested-one" / "SKILL.md"
            nested_skill.parent.mkdir(parents=True)
            nested_skill.write_text("---\nname: nested-one\ndescription: bad\n---\n", encoding="utf-8")
            proc = _run_py(work / ".seed" / "scripts" / "verify.py", "--root", str(work), cwd=work)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("[FAIL] flat_skills", proc.stdout)

        # 3. Frontmatter name mismatch
        with tempfile.TemporaryDirectory(prefix="seed-neg-name-") as tmp:
            work = Path(tmp) / "proj"
            _copy_template(work)
            bad_skill = work / ".agents" / "skills" / "real-folder" / "SKILL.md"
            bad_skill.parent.mkdir(parents=True)
            bad_skill.write_text("---\nname: wrong-name\ndescription: mismatch\n---\n", encoding="utf-8")
            proc = _run_py(work / ".seed" / "scripts" / "verify.py", "--root", str(work), cwd=work)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("[FAIL] flat_skills", proc.stdout)

        # 4. Leaked secret detection (synthetic token built dynamically)
        with tempfile.TemporaryDirectory(prefix="seed-neg-secret-") as tmp:
            work = Path(tmp) / "proj"
            _copy_template(work)
            synthetic_token = "sk-" + ("A1b2C3d4" * 4)
            (work / "README.md").write_text(f"leaked = {synthetic_token}\n", encoding="utf-8")
            proc = _run_py(work / ".seed" / "scripts" / "verify.py", "--root", str(work), cwd=work)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("[FAIL] secret_scan", proc.stdout)

    def test_matrix_cardinality_is_complete(self) -> None:
        self.assertEqual(len(HARNESSES), 4)
        self.assertEqual(len(MODELS), 4)
        for harness in HARNESSES:
            covered = set(NATIVE_COMPAT[harness]) | set(PROXY_COMPAT[harness])
            self.assertEqual(covered, set(MODELS))
            self.assertEqual(set(NATIVE_COMPAT[harness]) & set(PROXY_COMPAT[harness]), set())

    def test_gitignore_anchors_claude_md_without_ignoring_model_profile(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git not available")
        with tempfile.TemporaryDirectory(prefix="seed-gitignore-claude-") as tmp:
            work = Path(tmp) / "proj"
            _copy_template(work)
            init_proc = subprocess.run(
                ["git", "init"],
                cwd=str(work),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(init_proc.returncode, 0, init_proc.stderr)
            hyd = _run_py(
                work / ".seed" / "scripts" / "hydrate.py",
                "--root",
                str(work),
                "--project-name",
                "claude-ignore-check",
                "--harness",
                "claude-code",
                "--model",
                "claude",
                cwd=work,
            )
            self.assertEqual(hyd.returncode, 0, f"hydrate failed:\n{hyd.stdout}\n{hyd.stderr}")
            # Root CLAUDE.md MUST be ignored
            chk_root = subprocess.run(
                ["git", "check-ignore", "CLAUDE.md"],
                cwd=str(work),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(chk_root.returncode, 0, "Root CLAUDE.md should be gitignored")
            # .seed/model-profiles/claude.md MUST NOT be ignored (case-insensitive FS regression)
            chk_profile = subprocess.run(
                ["git", "check-ignore", ".seed/model-profiles/claude.md"],
                cwd=str(work),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertNotEqual(
                chk_profile.returncode,
                0,
                ".seed/model-profiles/claude.md must NOT be gitignored by /CLAUDE.md",
            )


if __name__ == "__main__":
    unittest.main()
