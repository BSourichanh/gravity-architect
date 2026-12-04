#!/usr/bin/env python3
"""Tests for PreInvocation continuous mode, bounded /compact nudge, and fail-safe RO guards."""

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
HOOK_SCRIPT = PLUGIN_ROOT / "hooks" / "pre_invocation_architect.py"
sys.path.insert(0, str(PLUGIN_ROOT))
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import init_workspace  # noqa: E402


def _run_hook(
    payload: dict[str, object],
    *,
    cwd: Path,
    fake_home: Path,
    arch_home: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["HOME"] = str(fake_home)
    env["USERPROFILE"] = str(fake_home)
    env["GRAVITY_HOME"] = str(fake_home / ".gemini" / "gravity")
    env["GRAVITY_ARCHITECT_HOME"] = str(arch_home)
    env.pop("GRAVITY_METRICS_HOME", None)
    env.pop("GRAVITY_ARCHITECT_WORKSPACE", None)
    env.pop("ANTIGRAVITY_BRAIN_DIR", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-B", str(HOOK_SCRIPT)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(cwd),
        env=env,
        timeout=15,
        check=False,
    )


def _extract_msg(proc: subprocess.CompletedProcess[str]) -> str:
    out = json.loads(proc.stdout.strip())
    assert "terminationBehavior" not in out
    return str(out["injectSteps"][0]["systemMessage"]["systemMessage"])


def _planner_step(input_tokens: int, cache_read_tokens: int = 0) -> str:
    return json.dumps({
        "type": "PLANNER_RESPONSE",
        "plannerResponse": {
            "metadata": {
                "usage": {
                    "input_tokens": input_tokens,
                    "output_tokens": 100,
                    "cache_read_tokens": cache_read_tokens,
                }
            }
        },
    })


class TestPreInvocationArchitectContinuousAndHygiene(unittest.TestCase):
    def _init_atelier(self, root: Path) -> tuple[Path, Path, Path]:
        ws = root / "atelier"
        fake_home = root / "home"
        fake_home.mkdir(parents=True, exist_ok=True)
        arch_home = root / "arch-home"
        with mock.patch.dict(os.environ, {"GRAVITY_ARCHITECT_HOME": str(arch_home), "GRAVITY_ARCHITECT_SKIP_REGISTRY": "1"}):
            init_workspace.init_workspace(ws, name="Continuum Atelier", preset="generic")
        return ws, fake_home, arch_home

    def test_cycle_vs_continuous_mode_and_zero_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, fake_home, arch_home = self._init_atelier(root)
            metrics_dir = fake_home / ".gemini" / "gravity" / "metrics"
            metrics_dir.mkdir(parents=True, exist_ok=True)
            cap_path = metrics_dir / "active_captures.json"
            cap_path.write_text(
                json.dumps({
                    "schema_version": 1,
                    "captures": {
                        "cid-cycle": {"session_mode": "cycle", "start_step": 1},
                        "cid-cont": {"session_mode": "continuous", "start_step": 1},
                    },
                }),
                encoding="utf-8",
            )

            before_ws = {p: p.stat().st_mtime_ns for p in ws.rglob("*") if p.is_file()}
            before_home = {p: p.stat().st_mtime_ns for p in fake_home.rglob("*") if p.is_file()}

            # 1. Explicit cycle mode -> Cycle Atelier
            p_cycle = _run_hook(
                {"lastUserInput": '/gravity-architect "planifier lot"', "conversationId": "cid-cycle"},
                cwd=ws, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_cycle.returncode, 0, p_cycle.stderr)
            msg_cycle = _extract_msg(p_cycle)
            self.assertIn("[Gravity Architect - Cycle Atelier]", msg_cycle)
            self.assertNotIn("Mode Continu", msg_cycle)

            # 2. Continuous mode via sessionId -> Mode Continu without forced 4-phase stepper
            p_cont = _run_hook(
                {"lastUserInput": '/gravity-architect "continuer dev"', "sessionId": "cid-cont"},
                cwd=ws, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_cont.returncode, 0, p_cont.stderr)
            msg_cont = _extract_msg(p_cont)
            self.assertIn("[Gravity Architect - Mode Continu]", msg_cont)
            self.assertNotIn("Cycle Atelier", msg_cont)
            self.assertIn("lecture seule stricte", msg_cont)
            self.assertIn("worktree isole sur dev", msg_cont)
            self.assertIn("validation humaine", msg_cont)
            self.assertIn("main", msg_cont)
            self.assertNotIn("/compact", msg_cont)

            # 3. Excluded subcommands still return {} passthrough even in continuous mode
            p_sub = _run_hook(
                {"lastUserInput": "/gravity-architect status", "conversationId": "cid-cont"},
                cwd=ws, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_sub.returncode, 0)
            self.assertEqual(json.loads(p_sub.stdout.strip()), {})

            after_ws = {p: p.stat().st_mtime_ns for p in ws.rglob("*") if p.is_file()}
            after_home = {p: p.stat().st_mtime_ns for p in fake_home.rglob("*") if p.is_file()}
            self.assertEqual(before_ws, after_ws)
            self.assertEqual(before_home, after_home)

    def test_compact_nudge_on_high_context_and_bounded_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, fake_home, arch_home = self._init_atelier(root)
            tpath = root / "transcript.jsonl"
            # Prefix > 64 KiB with old low-context lines, followed by >= 250k tail line
            padding = json.dumps({"type": "GENERIC", "content": "x" * 2000})
            lines = [padding for _ in range(40)]
            lines.append(_planner_step(50_000, 205_000))  # 255k >= 250k
            tpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertGreater(tpath.stat().st_size, 65_536)

            p_high = _run_hook(
                {
                    "lastUserInput": '/gravity-architect "verifier lot"',
                    "conversationId": "cid-high",
                    "transcriptPath": str(tpath),
                },
                cwd=ws, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_high.returncode, 0, p_high.stderr)
            msg = _extract_msg(p_high)
            self.assertIn("/compact", msg)
            self.assertIn("contexte=255k", msg)

            # Below 250k -> no /compact nudge
            tpath.write_text(_planner_step(40_000, 100_000) + "\n", encoding="utf-8")
            p_low = _run_hook(
                {
                    "lastUserInput": '/gravity-architect "verifier lot"',
                    "conversationId": "cid-low",
                    "transcriptPath": str(tpath),
                },
                cwd=ws, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_low.returncode, 0, p_low.stderr)
            self.assertNotIn("/compact", _extract_msg(p_low))

    def test_compact_nudge_on_auto_compact_vs_manual_compact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, fake_home, arch_home = self._init_atelier(root)
            brain_dir = root / "brain"
            cid = "cid-brain-auto"
            logs_dir = brain_dir / cid / ".system_generated" / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            tpath = logs_dir / "transcript.jsonl"

            # Auto-compact CHECKPOINT (no prior /compact USER_INPUT)
            tpath.write_text(
                "\n".join([
                    json.dumps({"type": "USER_INPUT", "content": "continue"}),
                    json.dumps({"type": "CHECKPOINT"}),
                    _planner_step(10_000, 20_000),
                ]) + "\n",
                encoding="utf-8",
            )
            p_auto = _run_hook(
                {"lastUserInput": '/gravity-architect "suite"', "conversationId": cid},
                cwd=ws, fake_home=fake_home, arch_home=arch_home,
                extra_env={"ANTIGRAVITY_BRAIN_DIR": str(brain_dir)},
            )
            self.assertEqual(p_auto.returncode, 0, p_auto.stderr)
            msg_auto = _extract_msg(p_auto)
            self.assertIn("/compact", msg_auto)
            self.assertIn("auto_compact=1", msg_auto)

            # Manual /compact CHECKPOINT with low context -> no nudge
            tpath.write_text(
                "\n".join([
                    json.dumps({"type": "USER_INPUT", "content": "/compact"}),
                    json.dumps({"type": "CHECKPOINT"}),
                    _planner_step(10_000, 20_000),
                ]) + "\n",
                encoding="utf-8",
            )
            p_manual = _run_hook(
                {"lastUserInput": '/gravity-architect "suite"', "conversationId": cid},
                cwd=ws, fake_home=fake_home, arch_home=arch_home,
                extra_env={"ANTIGRAVITY_BRAIN_DIR": str(brain_dir)},
            )
            self.assertEqual(p_manual.returncode, 0, p_manual.stderr)
            self.assertNotIn("/compact", _extract_msg(p_manual))

    def test_missing_files_invalid_json_and_symlinks_tolerated_silently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, fake_home, arch_home = self._init_atelier(root)
            metrics_dir = fake_home / ".gemini" / "gravity" / "metrics"
            metrics_dir.mkdir(parents=True, exist_ok=True)

            # 1. Missing active_captures.json & missing transcript
            p_missing = _run_hook(
                {"lastUserInput": '/gravity-architect "test"', "conversationId": "cid-none"},
                cwd=ws, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_missing.returncode, 0, p_missing.stderr)
            self.assertIn("[Gravity Architect - Cycle Atelier]", _extract_msg(p_missing))

            # 2. Symlinked active_captures.json & symlinked transcript -> silently ignored
            real_cap = root / "real_captures.json"
            real_cap.write_text(
                json.dumps({"schema_version": 1, "captures": {"cid-sym": {"session_mode": "continuous"}}}),
                encoding="utf-8",
            )
            real_tr = root / "real_transcript.jsonl"
            real_tr.write_text(_planner_step(300_000) + "\n", encoding="utf-8")

            sym_cap = metrics_dir / "active_captures.json"
            sym_tr = root / "sym_transcript.jsonl"
            try:
                sym_cap.symlink_to(real_cap)
                sym_tr.symlink_to(real_tr)
            except (OSError, NotImplementedError):
                return

            p_sym = _run_hook(
                {
                    "lastUserInput": '/gravity-architect "test"',
                    "conversationId": "cid-sym",
                    "transcriptPath": str(sym_tr),
                },
                cwd=ws, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_sym.returncode, 0, p_sym.stderr)
            msg_sym = _extract_msg(p_sym)
            self.assertIn("[Gravity Architect - Cycle Atelier]", msg_sym)
            self.assertNotIn("Mode Continu", msg_sym)
            self.assertNotIn("/compact", msg_sym)

    def test_bare_command_uses_hook_cwd_and_symlink_repo_rejected_before_resolve(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, fake_home, arch_home = self._init_atelier(root)
            outside_cwd = root / "unrelated_cwd"
            outside_cwd.mkdir()

            # 1. Bare /gravity-architect with payload["cwd"] = ws while process CWD is outside_cwd
            p_bare = _run_hook(
                {"lastUserInput": "/gravity-architect", "cwd": str(ws)},
                cwd=outside_cwd, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_bare.returncode, 0, p_bare.stderr)
            out_bare = json.loads(p_bare.stdout.strip())
            self.assertEqual(out_bare.get("terminationBehavior"), "terminate")
            user_md = out_bare["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"]
            self.assertIn("Continuum Atelier", user_md)

            # 2. BOM active_captures.json read via _shared.metrics_captures
            metrics_dir = fake_home / ".gemini" / "gravity" / "metrics"
            metrics_dir.mkdir(parents=True, exist_ok=True)
            (metrics_dir / "active_captures.json").write_bytes(
                b"\xef\xbb\xbf"
                + json.dumps({"schema_version": 1, "captures": {"cid-bom": {"session_mode": "continuous"}}}).encode("utf-8")
            )
            p_bom = _run_hook(
                {"lastUserInput": '/gravity-architect "continuer"', "conversationId": "cid-bom", "cwd": str(ws)},
                cwd=outside_cwd, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_bom.returncode, 0, p_bom.stderr)
            self.assertIn("[Gravity Architect - Mode Continu]", _extract_msg(p_bom))

            # 3. Symlinked dirty repo in projects.json is ignored before .resolve()
            real_dirty = root / "real_dirty"
            (real_dirty / ".git").mkdir(parents=True)
            subprocess.run(["git", "-C", str(real_dirty), "init", "-b", "dev"], capture_output=True, check=True)
            (real_dirty / "dirty.py").write_text("x = 1\n", encoding="utf-8")
            sym_repo = root / "sym_dirty"
            try:
                sym_repo.symlink_to(real_dirty, target_is_directory=True)
            except (OSError, NotImplementedError):
                return
            cfg = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
            cfg["projects"].append({"id": "sym-dirty", "name": "SymDirty", "path": "../sym_dirty"})
            (ws / "projects.json").write_text(json.dumps(cfg), encoding="utf-8")

            p_sym_repo = _run_hook(
                {"lastUserInput": '/gravity-architect "status check"', "cwd": str(ws)},
                cwd=outside_cwd, fake_home=fake_home, arch_home=arch_home,
            )
            self.assertEqual(p_sym_repo.returncode, 0, p_sym_repo.stderr)
            msg_repo = _extract_msg(p_sym_repo)
            self.assertIn("dirty_repos(0): none", msg_repo)
            self.assertNotIn("sym-dirty", msg_repo)


if __name__ == "__main__":
    unittest.main()
