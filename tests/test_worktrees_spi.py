#!/usr/bin/env python3
"""Tests unitaires RO de la collecte et exposition SPI-1 des worktrees Git (100 % stdlib)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "plugin"
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.git_collector import MAX_PROJECT_WORKTREES, collect_project_worktrees  # noqa: E402
from scripts import dashboard_provider as dp  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", "dev")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Gravity Test")
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8", newline="\n")
    _git(repo_dir, "add", "README.md")
    _git(repo_dir, "commit", "-m", "init")
    return _git(repo_dir, "rev-parse", "--short", "HEAD")


@unittest.skipUnless(shutil.which("git"), "git executable required")
class TestWorktreesSpi(unittest.TestCase):
    def test_repo_without_secondary_worktrees_excludes_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            _init_git_repo(repo)
            self.assertEqual(collect_project_worktrees(repo), [])
            self.assertEqual(collect_project_worktrees(Path(tmp) / "missing"), [])

    def test_real_secondary_worktrees_clean_dirty_and_dashboard_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            head_short = _init_git_repo(repo)
            wt_clean = tmp_path / "wt-clean"
            wt_dirty = tmp_path / "wt-dirty"
            _git(repo, "worktree", "add", "-b", "feat/clean", str(wt_clean))
            _git(repo, "worktree", "add", "-b", "feat/dirty", str(wt_dirty))
            (wt_dirty / "wip.txt").write_text("untracked\n", encoding="utf-8", newline="\n")

            try:
                wts = collect_project_worktrees(repo)
                self.assertEqual(len(wts), 2)
                by_branch = {w["branch"]: w for w in wts}
                self.assertNotIn("dev", by_branch)
                self.assertEqual(Path(str(by_branch["feat/clean"]["path"])).resolve(), wt_clean.resolve())
                self.assertEqual(by_branch["feat/clean"]["head"], head_short)
                self.assertIs(by_branch["feat/clean"]["dirty"], False)
                self.assertEqual(Path(str(by_branch["feat/dirty"]["path"])).resolve(), wt_dirty.resolve())
                self.assertEqual(by_branch["feat/dirty"]["head"], head_short)
                self.assertIs(by_branch["feat/dirty"]["dirty"], True)

                ws = tmp_path / "atelier"
                ws.mkdir()
                (ws / "ECOSYSTEM.md").write_text("# Eco\n", encoding="utf-8", newline="\n")
                (ws / "projects.json").write_text(json.dumps({
                    "schema_version": 5,
                    "workspace_name": "Test Atelier",
                    "projects": [{"id": "repo", "name": "Repo", "path": "../repo"}],
                }), encoding="utf-8", newline="\n")
                g_home = tmp_path / "g_home"

                payload = dp.build_architect_payload(ws=str(ws), gravity_home=g_home)
                self.assertFalse(g_home.exists())
                self.assertEqual(len(payload["projects"]), 1)
                proj_wts = payload["projects"][0]["worktrees"]
                self.assertEqual({w["branch"]: w["dirty"] for w in proj_wts}, {"feat/clean": False, "feat/dirty": True})
            finally:
                _git(repo, "worktree", "remove", "--force", str(wt_clean))
                _git(repo, "worktree", "remove", "--force", str(wt_dirty))

    def test_max_worktrees_bound_and_timeout_enforced(self) -> None:
        calls: list[tuple[list[str], float]] = []
        blocks = ["worktree /main/repo\nHEAD 1111111111\nbranch refs/heads/dev\n"]
        for idx in range(15):
            blocks.append(f"worktree /wt/sec-{idx}\nHEAD 2222222222\nbranch refs/heads/feat-{idx}\n")
        porcelain = "\n".join(blocks)

        def fake_runner(cmd: list[str], timeout: float = 0.0) -> tuple[int, str, str]:
            calls.append((cmd, timeout))
            if "worktree" in cmd:
                return 0, porcelain, ""
            return 0, "", ""

        res = collect_project_worktrees(Path("/main/repo"), max_worktrees=99, timeout_s=5.0, cmd_runner=fake_runner)
        self.assertEqual(len(res), MAX_PROJECT_WORKTREES)
        self.assertEqual(len(calls), 1 + MAX_PROJECT_WORKTREES)
        self.assertTrue(all(t <= 2.0 for _, t in calls))
        self.assertEqual(res[0]["branch"], "feat-0")
        self.assertEqual(res[-1]["branch"], "feat-11")

    def test_timeout_error_and_detached_tolerance(self) -> None:
        self.assertEqual(
            collect_project_worktrees(Path("/repo"), cmd_runner=lambda cmd, timeout=2.0: (124, "", "timeout")),
            [],
        )
        porcelain = (
            "worktree /repo\nHEAD aaaaaaa111\nbranch refs/heads/dev\n\n"
            "worktree /repo-wt-det\nHEAD bbbbbbb222\ndetached\n"
        )

        def timeout_status_runner(cmd: list[str], timeout: float = 2.0) -> tuple[int, str, str]:
            if "worktree" in cmd:
                return 0, porcelain, ""
            return 124, "", "timeout"

        res = collect_project_worktrees(Path("/repo"), cmd_runner=timeout_status_runner)
        self.assertEqual(res, [{"path": "/repo-wt-det", "branch": "(detached)", "head": "bbbbbbb", "dirty": None}])

    def test_symlink_repo_rejected_and_budget_trims_worktrees_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            real_dir = tmp_path / "real"
            real_dir.mkdir()
            sym_dir = tmp_path / "sym"
            try:
                sym_dir.symlink_to(real_dir, target_is_directory=True)
            except (OSError, NotImplementedError):
                sym_dir = None
            if sym_dir is not None:
                self.assertEqual(collect_project_worktrees(sym_dir), [])

        payload = {
            "truncated": False,
            "audits": [], "tasks": [], "specs": [], "ateliers": [],
            "projects": [
                {
                    "id": "p1",
                    "worktrees": [{"path": f"/wt/{i}/" + ("x" * 120), "branch": f"b-{i}", "head": "1234567", "dirty": False} for i in range(20)],
                }
            ],
        }
        bounded = dp._enforce_payload_budget(payload, ("audits", "tasks", "specs", "projects", "ateliers"), max_bytes=1000)
        self.assertTrue(bounded["truncated"])
        self.assertLess(len(json.dumps(bounded, ensure_ascii=False).encode("utf-8")), 1000)
        self.assertEqual(len(bounded["projects"]), 1)
        self.assertLess(len(bounded["projects"][0]["worktrees"]), 20)

    def test_since_signature_invalidated_on_worktree_create_dirty_and_remove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            _init_git_repo(repo)
            ws = tmp_path / "atelier"
            ws.mkdir()
            (ws / "ECOSYSTEM.md").write_text("# Eco\n", encoding="utf-8", newline="\n")
            (ws / "projects.json").write_text(json.dumps({
                "schema_version": 5,
                "workspace_name": "Worktree Sig Atelier",
                "projects": [{"id": "repo", "name": "Repo", "path": "../repo"}],
            }), encoding="utf-8", newline="\n")
            g_home = tmp_path / "g_home"

            p0 = dp.get_architect_view(ws=str(ws), gravity_home=g_home)
            sig0 = p0["signature"]
            self.assertEqual(p0["projects"][0]["worktrees"], [])
            hit0 = dp.get_architect_view(since_signature=sig0, ws=str(ws), gravity_home=g_home)
            self.assertTrue(hit0["unchanged"])

            wt_dir = tmp_path / "wt-sig"
            _git(repo, "worktree", "add", "-b", "feat/sig", str(wt_dir))
            try:
                p1 = dp.get_architect_view(since_signature=sig0, ws=str(ws), gravity_home=g_home)
                self.assertTrue(p1["changed"])
                sig1 = p1["signature"]
                self.assertNotEqual(sig1, sig0)
                self.assertEqual(len(p1["projects"][0]["worktrees"]), 1)
                self.assertIs(p1["projects"][0]["worktrees"][0]["dirty"], False)

                (wt_dir / "new_file.txt").write_text("dirty\n", encoding="utf-8", newline="\n")
                p2 = dp.get_architect_view(since_signature=sig1, ws=str(ws), gravity_home=g_home)
                self.assertTrue(p2["changed"])
                sig2 = p2["signature"]
                self.assertNotEqual(sig2, sig1)
                self.assertIs(p2["projects"][0]["worktrees"][0]["dirty"], True)

                _git(wt_dir, "add", "new_file.txt")
                p3 = dp.get_architect_view(since_signature=sig2, ws=str(ws), gravity_home=g_home)
                self.assertTrue(p3["changed"])
                sig3 = p3["signature"]
                self.assertNotEqual(sig3, sig2)
            finally:
                _git(repo, "worktree", "remove", "--force", str(wt_dir))

            p4 = dp.get_architect_view(since_signature=sig3, ws=str(ws), gravity_home=g_home)
            self.assertTrue(p4["changed"])
            self.assertNotEqual(p4["signature"], sig3)
            self.assertEqual(p4["projects"][0]["worktrees"], [])


if __name__ == "__main__":
    unittest.main()
