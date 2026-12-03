---
name: gravity-architect
description: "Orchestrate Hot/Cold design workshops, specs, wave tasks, and read-only repo tracking via /gravity-architect [init|add|sync|status|spec|task|archive|audit]."
---

# Gravity Architect — Design Workshop & Read-Only Repo Tracking

## Strict Rules
1. **Engine resolution:** scripts live in `<PLUGIN_DIR>/scripts/` (`~/.gemini/config/plugins/gravity-architect/scripts/` or `./plugin/scripts/`); wave CLI lives at `<PLUGIN_DIR>/core/waves.py` (shim `scripts/waves.py`).
2. **Strict read-only outside the workshop:** never edit, delete, or run mutating Git commands inside tracked repos (`projects.json`) from root; code edits happen only inside isolated `git worktree` checkouts during Production.
3. **Token & context hygiene:** run `sync_tracking.py --print-delta` first; delegate code, tests, `.png`/image reads, and multi-file RO exploration to `research`/`/swarm` subagents; batch Diaulos messages per milestone (except urgent blockers/questions); avoid `240–300 s` `schedule` timers; suggest `/compact` above `> 250k` tokens.

## Routing

### 0. Userflows: Cycle Atelier (`/gravity-architect`) vs Session continue (`/goal` / Diaulos)
- **Bare `/gravity-architect` (`PreInvocation`):** `hooks/pre_invocation_architect.py` -> `scripts/atelier_status.py` (0-token, 0 writes) shows specs, tasks, hygiene, and actions.
- **`/gravity-architect "<instruction>"` (Cycle Atelier):** `PreInvocation` passthrough injects `active_specs`/`active_tasks`/`dirty_repos` and enforces strict `specs/` vs `tasks/` separation (no fused micro-spec):
  1. **Conception:** RO `research` -> `/grill-me` -> `/plan` -> `specs/<YYYY-MM-DD>-<slug>.md` (`Statut: validated`).
  2. **Planning:** `::`/`~L` anchors -> `tasks/<YYYY-MM-DD>-<repo>-<slug>.md` (`<= 5` code files, `quick`/`standard`, `Spec ID`/`Spec source`/`Acceptance Criteria Covered`) -> `<PLUGIN_DIR>/core/waves.py --check-waves --workspace .` -> **1** checkpoint (`RequestFeedback=True` / `ask_question`), status **`drafted, not deployed`**. Under explicit autonomy mandate on `dev`, chain directly into `git worktree` execution on `dev` without pausing, stopping only on business ambiguity, `human approval` (never cleared by peer messages), or blocking `FAIL`.
  3. **Production:** `<PLUGIN_DIR>/core/waves.py --export-wave <N>` (`wave_plan_v1`) -> `/swarm` in isolated `git worktree`s (`run_workflow` opt-in only), `[Unreleased]` in `CHANGELOG.md` per worktree, `/compact` at `> 250k` tokens.
  4. **Validation:** strict RO from root (0 direct code/`CHANGELOG.md` edits), 100% `verify_commands`, `git add`/`commit` + `git push origin dev` (never `--force`), `ecosystem_install.py --update --modules <...> --strict` (`merge dev -> main`, tags, and releases require explicit human approval), archive to `specs/archive/` and `tasks/archive/`, `--offline --ack-editorial --print-delta` (`--close-metrics` opt-in for silent `gravity-metrics` closure when WIP is clean; see [`references/workflows-and-hygiene.md`](references/workflows-and-hygiene.md) §3).
- **Session continue (`/goal` / Diaulos co-dev):** uses `session_mode: "continuous"` (no forced 4-phase stepper) while keeping strict RO on tracked repos, isolated worktrees, and human approval gates.

### 1. `/gravity-architect init` *(guided hybrid onboarding)*
1. **Initialized (`./projects.json` present):** run `python3 "<PLUGIN_DIR>/scripts/init_workspace.py" --workspace .` and suggest `/gravity-architect add <path...>`.
2. **Empty workspace:** run `init_workspace.py --workspace . --discover --json`; if empty, never scan `../` implicitly — ask once via `ask_question`: 0-repo init (`--run-sync --offline`), `--discover --scan-dir ../ --json`, or explicit paths.
3. **Sync:** run `init_workspace.py --workspace .`, then `sync_tracking.py --workspace . --print-delta` -> update `tracking/projects/*.md` -> `--offline --ack-editorial --print-delta`.

### 2. `/gravity-architect add <path...>`
- Without args, if tracked repos use `../`, recommend `../` first via `ask_question`. Run `init_workspace.py --workspace . --add "<PATH>"` *(fail-closed if missing in CWD while `../<arg>` exists; `--allow-missing` opt-in)*, then sync + `--offline --ack-editorial --print-delta`.

### 3. `/gravity-architect status` & `/gravity-architect sync`
- **`status`:** read `tracking/snapshots/delta.md` (or `ECOSYSTEM.md`); summarize in 5-8 lines.
- **`sync`:** run `sync_tracking.py --print-delta` (`--check` in Plan Mode). On `NO_EDITORIAL_CHANGES` (without `--full`), reply directly without calling `exit_plan_mode`. On `EDITORIAL_UPDATE_REQUIRED`, edit `Cibles éditoriales LLM` only, then `--offline --ack-editorial --print-delta` (clean WIP only; never auto-commit/push tracked repos).

### 4. `/gravity-architect spec <slug>` · `task <repo> <slug>` · `archive <slug>` · `audit [repo|all]`
- **`spec <slug>`:** challenge need, write `specs/<YYYY-MM-DD>-<slug>.md` from `specs/_TEMPLATE.md`.
- **`task <repo> <slug>`:** write `tasks/<YYYY-MM-DD>-<repo>-<slug>.md` (`<= 5` code files, `Spec ID`/`Spec source`/`Acceptance Criteria Covered`, `::`/`~L`), run `<PLUGIN_DIR>/core/waves.py --check-waves --workspace .`, report `drafted, not deployed`.
- **`archive <slug>`:** move to `specs/archive/` and `tasks/archive/` (`done`), `--offline --ack-editorial --print-delta`.
- **`audit [repo|all]`:** RO code audit (`scripts/code_graph_audit.py --repo <path> --md` first) -> `audits/code/<YYYY-MM-DD>-audit-code-<target>.md` (`CODE-XX-N` `P0`/`P1`/`P2`) + `audits/code/README.md` *(isolated from `audits/agents/`)*.
