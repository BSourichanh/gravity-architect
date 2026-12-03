#!/usr/bin/env python3
"""Tests unitaires CLI & Hook pour TASK-UX-27 (100 % stdlib Python 3.10+)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "plugin"
sys.path.insert(0, str(PLUGIN_ROOT))
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import init_workspace  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout


def _make_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    _git(repo, "checkout", "-b", "dev")


class TestCliAndHooksTaskUx27(unittest.TestCase):
    def test_sync_tracking_cli_close_metrics_is_strictly_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, repo, g_home, arch_home = root / "atelier", root / "demo", root / ".gemini", root / "arch-home"
            _make_git_repo(repo)
            log_path = root / "metrics_call.json"
            cli_stub = g_home / "config" / "plugins" / "gravity-metrics" / "scripts" / "cli.py"
            cli_stub.parent.mkdir(parents=True, exist_ok=True)
            cli_stub.write_text(
                f"import json, sys\nfrom pathlib import Path\n"
                f"Path({str(log_path)!r}).write_text(json.dumps({{'argv': sys.argv[1:]}}), encoding='utf-8')\n",
                encoding="utf-8",
                newline="\n",
            )
            store = g_home / "gravity" / "metrics"
            store.mkdir(parents=True, exist_ok=True)
            (store / "active_captures.json").write_text(
                json.dumps({"schema_version": 1, "captures": {"conv-optin": {"start_step": 1, "project": ws.name}}}),
                encoding="utf-8",
            )

            with mock.patch.dict(os.environ, {"GRAVITY_ARCHITECT_HOME": str(arch_home), "GRAVITY_ARCHITECT_SKIP_REGISTRY": "1"}):
                init_workspace.init_workspace(ws, name="OptIn Atelier", projects=[("demo", "../demo", repo)])

            env = {
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOME": str(root),
                "USERPROFILE": str(root),
                "GRAVITY_HOME": str(g_home / "gravity"),
                "GRAVITY_METRICS_HOME": str(store),
                "GRAVITY_ARCHITECT_HOME": str(arch_home),
                "GRAVITY_ARCHITECT_SKIP_REGISTRY": "1",
                "ANTIGRAVITY_CONVERSATION_ID": "conv-optin",
            }
            sync_cli = str(PLUGIN_ROOT / "scripts" / "sync_tracking.py")

            # 1. --ack-editorial alone MUST NOT close gravity-metrics
            p1 = subprocess.run(
                [sys.executable, "-B", sync_cli, "--workspace", str(ws), "--offline", "--ack-editorial"],
                capture_output=True, text=True, encoding="utf-8", env=env, check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr or p1.stdout)
            self.assertFalse(log_path.exists())

            # 2. --close-metrics explicitly triggers gravity-metrics closure
            p2 = subprocess.run(
                [sys.executable, "-B", sync_cli, "--workspace", str(ws), "--offline", "--ack-editorial", "--close-metrics"],
                capture_output=True, text=True, encoding="utf-8", env=env, check=False,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr or p2.stdout)
            self.assertTrue(log_path.is_file())
            self.assertEqual(json.loads(log_path.read_text(encoding="utf-8"))["argv"][:2], ["archive", "conv-optin"])

    def test_validate_workspace_and_waves_shim(self) -> None:
        validate_cli = str(PLUGIN_ROOT / "scripts" / "validate.py")
        waves_shim = PLUGIN_ROOT / "scripts" / "waves.py"

        # waves.py shim constraints & --help
        shim_raw = waves_shim.read_bytes()
        self.assertFalse(shim_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r\n", shim_raw)
        self.assertLessEqual(len(shim_raw.decode("utf-8").splitlines()), 25)

        p_help = subprocess.run(
            [sys.executable, "-B", str(waves_shim), "--help"],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(p_help.returncode, 0, p_help.stderr)
        self.assertIn("--check-waves", p_help.stdout)

        # validate.py --workspace . --strict from repo root & --workspace ./plugin
        for target in (".", "./plugin"):
            p_val = subprocess.run(
                [sys.executable, "-B", validate_cli, "--workspace", target, "--strict"],
                cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(p_val.returncode, 0, p_val.stderr or p_val.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, arch_home = root / "atelier", root / "arch-home"
            with mock.patch.dict(os.environ, {"GRAVITY_ARCHITECT_HOME": str(arch_home), "GRAVITY_ARCHITECT_SKIP_REGISTRY": "1"}):
                init_workspace.init_workspace(ws, name="Valid Atelier")
            (ws / "specs" / "2026-12-02-demo.md").write_text("# Demo\n\n- **Statut :** `validated`\n", encoding="utf-8", newline="\n")
            (ws / "tasks" / "2026-12-02-w1-demo.md").write_text(
                "# Task Demo\n\n- **Task ID :** `TASK-DEMO-1`\n- **Spec ID :** `SPEC-1`\n"
                "- **Spec source :** `specs/2026-12-02-demo.md`\n- **Acceptance Criteria Covered :** `AC-1`\n"
                "- **Date / Statut :** `2026-12-02` — `ready`\n- **Vague :** `1`\n- **Dépôt cible :** `atelier`\n"
                "- **Dépendances :** `aucune`\n- **Workflow profile :** `quick`\n\n## Fichiers\n- `README.md::main`\n",
                encoding="utf-8", newline="\n",
            )
            p_ws = subprocess.run(
                [sys.executable, "-B", validate_cli, "--workspace", str(ws), "--strict"],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(p_ws.returncode, 0, p_ws.stderr or p_ws.stdout)

            p_waves = subprocess.run(
                [sys.executable, "-B", str(waves_shim), "--check-waves", "--workspace", str(ws), "--json"],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(p_waves.returncode, 0, p_waves.stderr or p_waves.stdout)
            self.assertTrue(json.loads(p_waves.stdout)["ok"])

            empty_dir = root / "empty"
            empty_dir.mkdir()
            p_bad = subprocess.run(
                [sys.executable, "-B", validate_cli, "--workspace", str(empty_dir), "--strict"],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertNotEqual(p_bad.returncode, 0)

    def test_add_project_fail_closed_sibling_suggestion_and_allow_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, sib, arch_home = root / "atelier", root / "Foo", root / "arch-home"
            _make_git_repo(sib)
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "GRAVITY_ARCHITECT_HOME": str(arch_home), "GRAVITY_ARCHITECT_SKIP_REGISTRY": "1"}
            init_cli = str(PLUGIN_ROOT / "scripts" / "init_workspace.py")

            with mock.patch.dict(os.environ, env):
                init_workspace.init_workspace(ws, name="Add Guard")

            before_cfg = (ws / "projects.json").read_text(encoding="utf-8")

            # 1. --add Foo when Foo not in CWD/ws but ../Foo exists -> fail-closed + structured suggestion
            p_fail = subprocess.run(
                [sys.executable, "-B", init_cli, "--workspace", str(ws), "--add", "Foo", "--json"],
                cwd=str(ws), capture_output=True, text=True, encoding="utf-8", env=env, check=False,
            )
            self.assertNotEqual(p_fail.returncode, 0)
            err = json.loads(p_fail.stdout)
            self.assertFalse(err["ok"])
            self.assertEqual(err.get("code"), "missing_target")
            self.assertEqual(err.get("suggested_path"), "../Foo")
            self.assertEqual(err.get("suggestion"), "--add ../Foo")
            self.assertEqual((ws / "projects.json").read_text(encoding="utf-8"), before_cfg)
            self.assertFalse((ws / "tracking" / "projects" / "foo.md").exists())

            # 2. --add MissingRepo when nowhere -> fail-closed
            p_miss = subprocess.run(
                [sys.executable, "-B", init_cli, "--workspace", str(ws), "--add", "MissingRepo", "--json"],
                cwd=str(ws), capture_output=True, text=True, encoding="utf-8", env=env, check=False,
            )
            self.assertNotEqual(p_miss.returncode, 0)
            self.assertEqual((ws / "projects.json").read_text(encoding="utf-8"), before_cfg)

            # 3. --add ../Foo -> succeeds
            p_ok = subprocess.run(
                [sys.executable, "-B", init_cli, "--workspace", str(ws), "--add", "../Foo", "--json"],
                cwd=str(ws), capture_output=True, text=True, encoding="utf-8", env=env, check=False,
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stderr or p_ok.stdout)
            self.assertIn("foo", json.loads(p_ok.stdout)["added"])

            # 4. --add FutureRepo --allow-missing -> succeeds
            p_future = subprocess.run(
                [sys.executable, "-B", init_cli, "--workspace", str(ws), "--add", "FutureRepo", "--allow-missing", "--json"],
                cwd=str(ws), capture_output=True, text=True, encoding="utf-8", env=env, check=False,
            )
            self.assertEqual(p_future.returncode, 0, p_future.stderr or p_future.stdout)
            self.assertIn("futurerepo", json.loads(p_future.stdout)["added"])

    def test_pre_invocation_hook_instruction_passthrough_and_skill_docs(self) -> None:
        hook_script = PLUGIN_ROOT / "hooks" / "pre_invocation_architect.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, clean_repo, dirty_repo = root / "atelier", root / "clean-svc", root / "dirty-svc"
            fake_home, arch_home = root / "home", root / "arch-home"
            fake_home.mkdir()
            _make_git_repo(clean_repo)
            _make_git_repo(dirty_repo)
            (clean_repo / ".agents").mkdir()
            (clean_repo / ".agents" / "ephemeral.json").write_text("{}\n", encoding="utf-8")
            (dirty_repo / "wip.py").write_text("x = 1\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"GRAVITY_ARCHITECT_HOME": str(arch_home), "GRAVITY_ARCHITECT_SKIP_REGISTRY": "1"}):
                init_workspace.init_workspace(ws, name="Hook Atelier", projects=[("clean-svc", "../clean-svc", clean_repo), ("dirty-svc", "../dirty-svc", dirty_repo)])

            (ws / "specs" / "2026-12-02-feature.md").write_text("# Spec\n\n- **Statut :** `validated`\n", encoding="utf-8")
            (ws / "tasks" / "2026-12-02-w1-feature.md").write_text("# Task\n\n- **Statut :** `ready`\n", encoding="utf-8")
            before_mtimes = {p: p.stat().st_mtime_ns for p in ws.rglob("*") if p.is_file()}

            env = {
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "GRAVITY_HOME": str(fake_home / ".gemini" / "gravity"),
                "GRAVITY_ARCHITECT_HOME": str(arch_home),
            }
            env.pop("GRAVITY_ARCHITECT_WORKSPACE", None)

            # 1. Free instruction -> non-blocking passthrough with real state & specs/ vs tasks/ reminder
            proc = subprocess.run(
                [sys.executable, "-B", str(hook_script)],
                input=json.dumps({"lastUserInput": '/gravity-architect "ajouter un filtre"'}),
                capture_output=True, text=True, encoding="utf-8", cwd=str(ws), env=env, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout.strip())
            self.assertNotIn("terminationBehavior", out)
            msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("active_specs(1): 2026-12-02-feature.md", msg)
            self.assertIn("active_tasks(1): 2026-12-02-w1-feature.md", msg)
            self.assertIn("dirty_repos(1): dirty-svc", msg)
            self.assertNotIn("clean-svc", msg)
            self.assertIn("specs/", msg)
            self.assertIn("tasks/", msg)

            # 2. All excluded subcommands -> plain {} passthrough
            for sub in ("init", "add ../x", "sync", "status", "spec s", "task r s", "archive s", "audit all"):
                p_sub = subprocess.run(
                    [sys.executable, "-B", str(hook_script)],
                    input=json.dumps({"lastUserInput": f"/gravity-architect {sub}"}),
                    capture_output=True, text=True, encoding="utf-8", cwd=str(ws), env=env, check=False,
                )
                self.assertEqual(p_sub.returncode, 0)
                self.assertEqual(json.loads(p_sub.stdout.strip()), {}, f"Subcommand {sub} must passthrough empty")

            after_mtimes = {p: p.stat().st_mtime_ns for p in ws.rglob("*") if p.is_file()}
            self.assertEqual(before_mtimes, after_mtimes)
            self.assertFalse((arch_home / "ateliers.json").exists())

        skill_txt = (PLUGIN_ROOT / "skills" / "gravity-architect" / "SKILL.md").read_text(encoding="utf-8")
        for required in ("<PLUGIN_DIR>/core/waves.py", "Cycle Atelier", "Session continue", "human approval", "--close-metrics"):
            self.assertIn(required, skill_txt)
        self.assertNotIn("Porte 6", skill_txt)


if __name__ == "__main__":
    unittest.main()
