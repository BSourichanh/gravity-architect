#!/usr/bin/env python3
"""Read-only PreInvocation hook for '/gravity-architect' (status on bare, state reminder on instruction)."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from _shared import hook_runtime  # noqa: E402
from _shared.path_safety import is_symlink_or_junction  # noqa: E402

_PREFIXES = ("/gravity-architect", "/gravity-architect:gravity-architect")
EXCLUDED_SUBCOMMANDS = frozenset({"init", "add", "sync", "status", "spec", "task", "archive", "audit"})


def _collect_instruction_state(payload: dict[str, Any]) -> dict[str, Any]:
    """Collect active_specs, active_tasks, and dirty_repos in strict RO (< 50 ms typical, 0 writes)."""
    from core.git_collector import is_runtime_ignored_path, parse_porcelain_lines
    from core.io_utils import read_json_safe, resolve_workspace_root, scan_md_dir

    hook_cwd = hook_runtime.resolve_workspace_root(
        payload, fallback_cwd=True, env_var="GRAVITY_ARCHITECT_WORKSPACE"
    )
    try:
        ws_root, cfg_path = resolve_workspace_root(cwd=hook_cwd)
    except (FileNotFoundError, ValueError, OSError):
        return {"initialized": False, "active_specs": [], "active_tasks": [], "dirty_repos": []}

    cfg = read_json_safe(cfg_path) if cfg_path.is_file() else None
    if not isinstance(cfg, dict):
        return {"initialized": False, "active_specs": [], "active_tasks": [], "dirty_repos": []}

    active_specs = [str(sp.get("filename") or sp.get("id") or "") for sp in scan_md_dir(ws_root / "specs", ws_root)]
    active_tasks = [str(tk.get("filename") or tk.get("id") or "") for tk in scan_md_dir(ws_root / "tasks", ws_root)]
    dirty_repos: list[str] = []

    for proj in cfg.get("projects") or []:
        if not isinstance(proj, dict):
            continue
        pid = str(proj.get("id") or "").strip()
        raw_p = str(proj.get("path") or "").strip()
        if not pid or not raw_p:
            continue
        p_obj = Path(raw_p).expanduser()
        repo_dir = p_obj.resolve() if p_obj.is_absolute() else (ws_root / p_obj).resolve()
        if is_symlink_or_junction(repo_dir) or not (repo_dir / ".git").exists():
            continue
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo_dir), "status", "--porcelain=v1"],
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=0.5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0 or not proc.stdout.strip():
            continue
        raw_ign = proj.get("runtime_ignore_paths")
        ignore_paths = [str(x) for x in raw_ign] if isinstance(raw_ign, list) else [".agents/", ".agents"]
        files, _ = parse_porcelain_lines(proc.stdout)
        if any(not is_runtime_ignored_path(item["path"], ignore_paths) for item in files):
            dirty_repos.append(pid)

    return {
        "initialized": True,
        "active_specs": [s for s in active_specs if s],
        "active_tasks": [t for t in active_tasks if t],
        "dirty_repos": dirty_repos,
    }


def _build_instruction_reminder(state: dict[str, Any]) -> str:
    specs_txt = ", ".join(state["active_specs"][:6]) or "none"
    tasks_txt = ", ".join(state["active_tasks"][:6]) or "none"
    dirty_txt = ", ".join(state["dirty_repos"][:6]) or "none"
    ws_note = "" if state.get("initialized") else " (atelier non initialise)"
    return (
        f"[Gravity Architect - Cycle Atelier{ws_note}] "
        f"active_specs({len(state['active_specs'])}): {specs_txt} | "
        f"active_tasks({len(state['active_tasks'])}): {tasks_txt} | "
        f"dirty_repos({len(state['dirty_repos'])}): {dirty_txt}. "
        "Maintenir la separation stricte specs/ (SPEC-*, validated) -> tasks/ (TASK-*, <= 5 fichiers code, core/waves.py --check-waves) "
        "-> worktree isole sur dev -> validation (aucun format fusionne micro-spec)."
    )


def main() -> int:
    hook_runtime.configure_utf8_stdio()
    payload = hook_runtime.read_stdin_json(timeout_s=1.0)
    if not payload or not hook_runtime.is_initial_invocation(payload):
        hook_runtime.emit_passthrough()
        return 0

    cmd = hook_runtime.normalize_command(
        hook_runtime.first_str_arg(payload, "lastUserInput", "userInput", "prompt")
    )
    if cmd in _PREFIXES:
        try:
            from scripts import atelier_status  # noqa: E402

            status_payload = atelier_status.collect_atelier_status()
            md = atelier_status.format_status_markdown(status_payload)
            hook_runtime.emit_user_markdown(
                md,
                system_message="Gravity Architect status (read-only).",
            )
        except Exception:
            hook_runtime.emit_passthrough()
        return 0

    matched_prefix = next((p for p in _PREFIXES if cmd.startswith(p + " ")), "")
    if not matched_prefix:
        hook_runtime.emit_passthrough()
        return 0

    rest = cmd[len(matched_prefix) :].strip()
    first_tok = rest.split(None, 1)[0] if rest else ""
    if not first_tok or first_tok in EXCLUDED_SUBCOMMANDS:
        hook_runtime.emit_passthrough()
        return 0

    try:
        state = _collect_instruction_state(payload)
        reminder = _build_instruction_reminder(state)
        hook_runtime.emit_json(
            {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": reminder,
                        }
                    }
                ]
            }
        )
    except Exception:
        hook_runtime.emit_passthrough()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
