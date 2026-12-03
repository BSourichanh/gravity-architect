#!/usr/bin/env python3
"""Read-only PreInvocation hook for '/gravity-architect' (status on bare, state reminder on instruction)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Optional

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from _shared import hook_runtime, token_efficiency  # noqa: E402
from _shared.path_safety import is_symlink_or_junction, safe_home_dir  # noqa: E402

_PREFIXES = ("/gravity-architect", "/gravity-architect:gravity-architect")
EXCLUDED_SUBCOMMANDS = frozenset({"init", "add", "sync", "status", "spec", "task", "archive", "audit"})
_MAX_CAPTURES_BYTES = 2 * 1024 * 1024
_MAX_TRANSCRIPT_TAIL_BYTES = 64 * 1024


def _resolve_metrics_store_dir() -> Optional[Path]:
    """Resolve $GRAVITY_METRICS_HOME or $GRAVITY_HOME/metrics (~/.gemini/gravity/metrics fallback), rejecting symlinks."""
    env_mh = os.environ.get("GRAVITY_METRICS_HOME", "").strip()
    if env_mh:
        store = Path(env_mh).expanduser()
        return None if is_symlink_or_junction(store) else store
    env_gh = os.environ.get("GRAVITY_HOME", "").strip()
    if env_gh:
        base = Path(env_gh).expanduser()
    else:
        try:
            base = safe_home_dir() / ".gemini" / "gravity"
        except RuntimeError:
            return None
    store = base / "metrics"
    if is_symlink_or_junction(base) or is_symlink_or_junction(store):
        return None
    return store


def _read_capture_session_mode(cid: Optional[str]) -> str:
    """Return 'continuous' when active_captures.json marks cid as continuous, else 'cycle'."""
    if not cid:
        return "cycle"
    store_dir = _resolve_metrics_store_dir()
    if store_dir is None:
        return "cycle"
    cap_path = store_dir / "active_captures.json"
    try:
        if is_symlink_or_junction(cap_path) or not cap_path.is_file():
            return "cycle"
        if cap_path.stat().st_size > _MAX_CAPTURES_BYTES:
            return "cycle"
        raw = json.loads(cap_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return "cycle"
    if not isinstance(raw, dict):
        return "cycle"
    captures = raw.get("captures")
    if not isinstance(captures, dict):
        return "cycle"
    entry = captures.get(cid)
    if isinstance(entry, dict) and str(entry.get("session_mode") or "").strip().lower() == "continuous":
        return "continuous"
    return "cycle"


def _resolve_transcript_path(payload: dict[str, Any], cid: Optional[str]) -> Optional[Path]:
    """Discover the active transcript.jsonl path in strict RO without following symlinks."""
    tpath_raw = hook_runtime.first_str_arg(payload, "transcriptPath", "transcript_path")
    if tpath_raw:
        tp = Path(tpath_raw).expanduser()
        if is_symlink_or_junction(tp) or is_symlink_or_junction(tp.parent):
            return None
        return tp

    if not cid or "/" in cid or "\\" in cid or cid in (".", "..") or "\x00" in cid:
        return None

    brain_dir = hook_runtime.resolve_brain_dir(payload)
    if brain_dir is None:
        try:
            brain_dir = safe_home_dir() / ".gemini" / "antigravity" / "brain"
        except RuntimeError:
            return None

    sess_dir = brain_dir / cid
    sys_dir = sess_dir / ".system_generated"
    logs_dir = sys_dir / "logs"
    tp = logs_dir / "transcript.jsonl"
    for comp in (brain_dir, sess_dir, sys_dir, logs_dir, tp):
        if is_symlink_or_junction(comp):
            return None
    return tp


def _read_transcript_pressure(payload: dict[str, Any], cid: Optional[str]) -> tuple[int, int]:
    """Bounded RO tail read (<= 64 KiB) returning (last_context_tokens, auto_compact_count)."""
    tp = _resolve_transcript_path(payload, cid)
    if tp is None:
        return 0, 0
    try:
        if is_symlink_or_junction(tp) or not tp.is_file():
            return 0, 0
        with open(tp, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            offset = max(0, size - _MAX_TRANSCRIPT_TAIL_BYTES)
            fh.seek(offset, os.SEEK_SET)
            raw = fh.read(_MAX_TRANSCRIPT_TAIL_BYTES)
    except OSError:
        return 0, 0

    text = raw.decode("utf-8", errors="replace")
    if offset > 0:
        if "\n" not in text:
            return 0, 0
        text = text.split("\n", 1)[1]

    acc = token_efficiency.new_efficiency_acc()
    for line in text.splitlines():
        cleaned = line.strip()
        if not cleaned:
            continue
        try:
            obj = json.loads(cleaned)
        except ValueError:
            continue
        if isinstance(obj, dict):
            token_efficiency.update_efficiency_acc(acc, obj)

    return int(acc.get("last_context_tokens") or 0), int(acc.get("auto_compact_count") or 0)


def _collect_instruction_state(payload: dict[str, Any]) -> dict[str, Any]:
    """Collect active_specs, active_tasks, dirty_repos, session_mode, and context pressure in strict RO."""
    from core.git_collector import is_runtime_ignored_path, parse_porcelain_lines
    from core.io_utils import read_json_safe, resolve_workspace_root, scan_md_dir

    cid = hook_runtime.resolve_conversation_id(payload)
    session_mode = _read_capture_session_mode(cid)
    last_context_tokens, auto_compact_count = _read_transcript_pressure(payload, cid)

    hook_cwd = hook_runtime.resolve_workspace_root(
        payload, fallback_cwd=True, env_var="GRAVITY_ARCHITECT_WORKSPACE"
    )
    try:
        ws_root, cfg_path = resolve_workspace_root(cwd=hook_cwd)
    except (FileNotFoundError, ValueError, OSError):
        return {
            "initialized": False,
            "active_specs": [],
            "active_tasks": [],
            "dirty_repos": [],
            "session_mode": session_mode,
            "last_context_tokens": last_context_tokens,
            "auto_compact_count": auto_compact_count,
        }

    cfg = read_json_safe(cfg_path) if cfg_path.is_file() else None
    if not isinstance(cfg, dict):
        return {
            "initialized": False,
            "active_specs": [],
            "active_tasks": [],
            "dirty_repos": [],
            "session_mode": session_mode,
            "last_context_tokens": last_context_tokens,
            "auto_compact_count": auto_compact_count,
        }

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
        "session_mode": session_mode,
        "last_context_tokens": last_context_tokens,
        "auto_compact_count": auto_compact_count,
    }


def _build_instruction_reminder(state: dict[str, Any]) -> str:
    specs_txt = ", ".join(state["active_specs"][:6]) or "none"
    tasks_txt = ", ".join(state["active_tasks"][:6]) or "none"
    dirty_txt = ", ".join(state["dirty_repos"][:6]) or "none"
    ws_note = "" if state.get("initialized") else " (atelier non initialise)"
    is_continuous = str(state.get("session_mode") or "cycle").strip().lower() == "continuous"
    header = (
        f"[Gravity Architect - Mode Continu{ws_note}] "
        if is_continuous
        else f"[Gravity Architect - Cycle Atelier{ws_note}] "
    )
    body = (
        f"active_specs({len(state['active_specs'])}): {specs_txt} | "
        f"active_tasks({len(state['active_tasks'])}): {tasks_txt} | "
        f"dirty_repos({len(state['dirty_repos'])}): {dirty_txt}. "
    )
    guidance = (
        "Mode continu actif (sans cycle sequentiel 4 phases impose) : "
        "lecture seule stricte sur les depots suivis depuis la racine, "
        "modifications de code uniquement en worktree isole sur dev, "
        "et validation humaine requise avant production et release sur main."
        if is_continuous
        else (
            "Maintenir la separation stricte specs/ (SPEC-*, validated) -> tasks/ (TASK-*, <= 5 fichiers code, core/waves.py --check-waves) "
            "-> worktree isole sur dev -> validation (aucun format fusionne micro-spec)."
        )
    )
    last_ctx = int(state.get("last_context_tokens") or 0)
    auto_compact = int(state.get("auto_compact_count") or 0)
    compact_nudge = ""
    if last_ctx >= token_efficiency.CONTEXT_HIGH_THRESHOLD or auto_compact >= 1:
        reasons: list[str] = []
        if last_ctx >= token_efficiency.CONTEXT_HIGH_THRESHOLD:
            reasons.append(f"contexte={last_ctx // 1000}k")
        if auto_compact >= 1:
            reasons.append(f"auto_compact={auto_compact}")
        compact_nudge = (
            f" [Pression contexte ({', '.join(reasons)}) : "
            "suggerer /compact a l'utilisateur entre deux jalons.]"
        )
    return header + body + guidance + compact_nudge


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
