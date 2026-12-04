"""Analyse AST lecture seule (100 % stdlib) : graphe d'imports/appelants, God Nodes, cycles et blast radius."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import re
import sys
from typing import Iterable

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

try:
    from _shared.path_safety import is_symlink_or_junction  # noqa: E402
except ImportError:  # pragma: no cover
    def is_symlink_or_junction(path: Path | str) -> bool:
        """Repli compatible si importé hors package `plugin/`."""
        try:
            return os.path.islink(os.fspath(path))
        except OSError:
            return False

DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset({".git", "__pycache__", "node_modules", ".venv", "build", "dist"})
_ANCHOR_SYMBOL_RE = re.compile(r"::\s*([A-Za-z_][A-Za-z0-9_.]*)")
_BARE_SYMBOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")
_STDLIB_NAMES: frozenset[str] = frozenset(getattr(sys, "stdlib_module_names", ()))


def _normalize_rel_path(raw: str) -> str:
    """Normalise un chemin relatif POSIX sans `./` ni suffixe d'ancre."""
    cleaned = raw.strip().strip("`")
    for sep in ("::", " (~L", " ~L"):
        if sep in cleaned:
            cleaned = cleaned.split(sep, 1)[0].strip()
    cleaned = cleaned.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _iter_python_files(repo_root: Path, exclude_dirs: frozenset[str], *, exclude_tests: bool = False) -> tuple[Path, list[str]]:
    """Liste les fichiers `.py` internes en ignorant et refusant symlinks/junctions."""
    raw = Path(repo_root).expanduser()
    if is_symlink_or_junction(raw):
        raise ValueError(f"Chemin dépôt symlink/junction interdit : {repo_root}")
    if not raw.exists() or not raw.is_dir():
        raise ValueError(f"Répertoire dépôt introuvable : {repo_root}")
    resolved = raw.resolve()
    if is_symlink_or_junction(resolved):
        raise ValueError(f"Chemin dépôt symlink/junction interdit : {repo_root}")

    rel_files: list[str] = []
    for dirpath, dirs, files in os.walk(resolved, topdown=True, followlinks=False):
        cur_dir = Path(dirpath)
        dirs[:] = sorted(d for d in dirs if d not in exclude_dirs and not (exclude_tests and d.lower() in ("tests", "test")) and not is_symlink_or_junction(cur_dir / d))
        for fname in sorted(files):
            low = fname.lower()
            if fname.endswith(".py") and not (exclude_tests and (low.startswith("test_") or low.endswith("_test.py"))) and not is_symlink_or_junction(cur_dir / fname):
                rel_files.append((cur_dir / fname).relative_to(resolved).as_posix())
    rel_files.sort()
    return resolved, rel_files


def _build_module_index(resolved_root: Path, rel_files: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Construit l'index `module.dotted -> rel_path` (exact et sous-racines non-packages)."""
    exact_map: dict[str, str] = {}
    subroot_map: dict[str, str] = {}
    for rel in rel_files:
        parts = rel.split("/")
        mod_parts = parts[:-1] if parts[-1] == "__init__.py" else (parts[:-1] + [parts[-1][:-3]])
        if not mod_parts:
            continue
        exact_map.setdefault(".".join(mod_parts), rel)
        for idx in range(1, len(mod_parts)):
            if (resolved_root.joinpath(*parts[:idx]) / "__init__.py").is_file():
                continue
            sub_parts = mod_parts[idx:]
            dotted = ".".join(sub_parts)
            if not (len(sub_parts) == 1 and dotted in _STDLIB_NAMES):
                subroot_map.setdefault(dotted, rel)
    return exact_map, subroot_map


class _ModuleAstCollector(ast.NodeVisitor):
    """Collecte imports, définitions, appels et références symboliques d'un module."""

    def __init__(self) -> None:
        self.imports: list[tuple[int, str | None, list[str]]] = []
        self.defs: set[str] = set()
        self.calls: set[str] = set()
        self.refs: set[str] = set()
        self._class_stack: list[str] = []

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.append((0, alias.name, []))
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        names = [alias.name for alias in node.names]
        self.imports.append((node.level, node.module, names))
        for name in names:
            if name != "*":
                self.refs.add(name)
                if node.module:
                    self.refs.add(f"{node.module}.{name}")
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.defs.add(node.name)
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()

    def _visit_fn(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.defs.add(node.name)
        if self._class_stack:
            self.defs.add(f"{self._class_stack[-1]}.{node.name}")
        self.generic_visit(node)

    visit_FunctionDef = _visit_fn
    visit_AsyncFunctionDef = _visit_fn

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name):
            self.calls.add(func.id)
            self.refs.add(func.id)
        elif isinstance(func, ast.Attribute):
            self.calls.add(func.attr)
            self.refs.add(func.attr)
            if isinstance(func.value, ast.Name):
                qual = f"{func.value.id}.{func.attr}"
                self.calls.add(qual)
                self.refs.add(qual)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.refs.add(node.attr)
        if isinstance(node.value, ast.Name):
            self.refs.add(f"{node.value.id}.{node.attr}")
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.refs.add(node.id)
        self.generic_visit(node)


def _resolve_import_targets(
    src_rel: str,
    level: int,
    module: str | None,
    names: list[str],
    exact_map: dict[str, str],
    subroot_map: dict[str, str],
) -> set[str]:
    """Résout un import relatif ou absolu vers les modules internes du dépôt."""
    def _lookup(dotted: str, *, allow_subroot: bool = True) -> str | None:
        if dotted in exact_map:
            return exact_map[dotted]
        return subroot_map.get(dotted) if allow_subroot else None

    targets: set[str] = set()
    if level > 0:
        pkg_parts = src_rel.split("/")[:-1]
        if level - 1 > len(pkg_parts):
            return targets
        anchor = pkg_parts[:len(pkg_parts) - (level - 1)]
        base = (anchor + module.split(".")) if module else anchor
        need_base = bool(module and not names)
        for name in names:
            if name == "*":
                need_base = True
            elif (dst := _lookup(".".join(base + [name]), allow_subroot=False)) is not None:
                targets.add(dst)
            else:
                need_base = True
        if need_base and base and (dst := _lookup(".".join(base), allow_subroot=False)) is not None:
            targets.add(dst)
        targets.discard(src_rel)
        return targets

    if not module:
        return targets
    need_base = not names
    for name in names:
        if name == "*":
            need_base = True
        elif (dst := _lookup(f"{module}.{name}")) is not None:
            targets.add(dst)
        else:
            need_base = True
    if need_base and (dst := _lookup(module)) is not None:
        targets.add(dst)
    targets.discard(src_rel)
    return targets


def build_python_graph(repo_root: Path, *, exclude_dirs: Iterable[str] | None = None, exclude_tests: bool = False) -> dict:
    """Construit le graphe AST lecture seule d'un dépôt Python (imports, defs, refs, calls)."""
    excluded = DEFAULT_EXCLUDE_DIRS if exclude_dirs is None else frozenset(exclude_dirs)
    resolved_root, rel_files = _iter_python_files(repo_root, excluded, exclude_tests=exclude_tests)
    exact_map, subroot_map = _build_module_index(resolved_root, rel_files)

    edges: dict[str, set[str]] = {rel: set() for rel in rel_files}
    importers: dict[str, set[str]] = {rel: set() for rel in rel_files}
    defs_map: dict[str, set[str]] = {rel: set() for rel in rel_files}
    refs_map: dict[str, set[str]] = {rel: set() for rel in rel_files}
    calls_map: dict[str, set[str]] = {rel: set() for rel in rel_files}
    parse_errors: list[dict] = []

    for rel in rel_files:
        try:
            raw_bytes = (resolved_root / rel).read_bytes()
            if raw_bytes.startswith(b"\xef\xbb\xbf"):
                raw_bytes = raw_bytes[3:]
            tree = ast.parse(raw_bytes, filename=rel)
        except (SyntaxError, ValueError, OSError, UnicodeDecodeError) as exc:
            parse_errors.append({"file": rel, "error": str(exc), "lineno": getattr(exc, "lineno", None)})
            continue

        collector = _ModuleAstCollector()
        collector.visit(tree)
        defs_map[rel], refs_map[rel], calls_map[rel] = collector.defs, collector.refs, collector.calls
        for level, module, names in collector.imports:
            for dst in _resolve_import_targets(rel, level, module, names, exact_map, subroot_map):
                edges[rel].add(dst)
                importers[dst].add(rel)

    return {
        "repo_root": str(resolved_root),
        "files": rel_files,
        "edges": {rel: sorted(edges[rel]) for rel in rel_files},
        "importers": {rel: sorted(importers[rel]) for rel in rel_files},
        "defs": {rel: sorted(defs_map[rel]) for rel in rel_files},
        "refs": {rel: sorted(refs_map[rel]) for rel in rel_files},
        "calls": {rel: sorted(calls_map[rel]) for rel in rel_files},
        "parse_errors": parse_errors,
    }


def _canonical_cycle(nodes: list[str]) -> tuple[str, ...]:
    """Retourne la rotation canonique d'un cycle élémentaire pour déduplication."""
    if not nodes:
        return ()
    min_idx = min(range(len(nodes)), key=lambda i: nodes[i])
    return tuple(nodes[min_idx:] + nodes[:min_idx])


def detect_god_nodes_and_cycles(
    graph: dict, *, top: int = 10, fan_in_warn: int = 5, fan_out_warn: int = 8
) -> dict:
    """Calcule fan-in/fan-out, God Nodes, cycles d'imports (DFS 3 couleurs) et modules isolés."""
    edges: dict[str, list[str]] = graph.get("edges") or {}
    importers: dict[str, list[str]] = graph.get("importers") or {}
    files = list(graph.get("files") or sorted(set(edges.keys()) | set(importers.keys())))
    fan_in, fan_out, ranked, isolated_modules = {}, {}, [], []

    for mod in files:
        fi, fo = len(importers.get(mod, [])), len(edges.get(mod, []))
        fan_in[mod], fan_out[mod] = fi, fo
        if fi == 0 and fo == 0:
            isolated_modules.append(mod)
        reasons = ([f"fan_in={fi} > {fan_in_warn}"] if fi > fan_in_warn else []) + (
            [f"fan_out={fo} > {fan_out_warn}"] if fo > fan_out_warn else []
        )
        ranked.append({"module": mod, "fan_in": fi, "fan_out": fo, "degree": fi + fo, "warn": bool(reasons), "reasons": reasons})

    ranked.sort(key=lambda item: (-item["degree"], -item["fan_in"], -item["fan_out"], item["module"]))
    flagged = [item for item in ranked if item["warn"]]
    top_modules = [item for item in ranked if item["degree"] > 0][:max(0, top)]
    god_nodes = flagged if flagged else top_modules

    white, gray, black = 0, 1, 2
    color: dict[str, int] = {mod: white for mod in files}
    stack: list[str] = []
    seen_sigs: set[tuple[str, ...]] = set()
    cycles: list[list[str]] = []

    def _dfs(node: str) -> None:
        color[node] = gray
        stack.append(node)
        for nxt in sorted(edges.get(node, [])):
            if nxt not in color:
                continue
            st = color[nxt]
            if st == gray:
                sig = _canonical_cycle(stack[stack.index(nxt):])
                if sig and sig not in seen_sigs:
                    seen_sigs.add(sig)
                    cycles.append(list(sig) + [sig[0]])
            elif st == white:
                _dfs(nxt)
        stack.pop()
        color[node] = black

    for mod in files:
        if color[mod] == white:
            _dfs(mod)
    cycles.sort()

    return {
        "god_nodes": god_nodes,
        "top_modules": top_modules,
        "flagged_modules": flagged,
        "cycles": cycles,
        "isolated_modules": sorted(isolated_modules),
        "fan_in": fan_in,
        "fan_out": fan_out,
        "metrics": {
            "module_count": len(files),
            "edge_count": sum(fan_out.values()),
            "cycle_count": len(cycles),
            "god_node_count": len(flagged),
            "isolated_count": len(isolated_modules),
            "parse_error_count": len(graph.get("parse_errors") or []),
            "max_fan_in": max(fan_in.values(), default=0),
            "max_fan_out": max(fan_out.values(), default=0),
            "fan_in_warn": fan_in_warn,
            "fan_out_warn": fan_out_warn,
        },
    }


def _extract_symbols_from_anchors(anchors: dict[str, list[str]] | None, target_set: set[str]) -> dict[str, set[str]]:
    """Extrait les symboles ancrés (`::sym`, `Class.method` -> `method`) par fichier cible."""
    result: dict[str, set[str]] = {}
    if not isinstance(anchors, dict):
        return result
    for raw_file, raw_vals in anchors.items():
        norm_f = _normalize_rel_path(str(raw_file))
        if not norm_f or (target_set and norm_f not in target_set) or not isinstance(raw_vals, list):
            continue
        syms = result.setdefault(norm_f, set())
        for raw_a in raw_vals:
            if not isinstance(raw_a, str):
                continue
            text = raw_a.strip()
            if m := _ANCHOR_SYMBOL_RE.search(text):
                sym = m.group(1)
            elif "~L" not in text and "/" not in text and _BARE_SYMBOL_RE.match(text):
                sym = text
            else:
                continue
            syms.add(sym)
            if "." in sym:
                syms.add(sym.rsplit(".", 1)[-1])
    return result


def compute_blast_radius(
    graph: dict,
    target_files: list[str],
    anchors: dict[str, list[str]] | None = None,
) -> dict:
    """Identifie les modules internes hors périmètre qui importent ou appellent les cibles."""
    target_set = {_normalize_rel_path(f) for f in (target_files or []) if _normalize_rel_path(f)}
    files = list(graph.get("files") or [])
    edges: dict[str, list[str]] = graph.get("edges") or {}
    refs: dict[str, list[str]] = graph.get("refs") or {}
    calls: dict[str, list[str]] = graph.get("calls") or {}

    target_symbols = _extract_symbols_from_anchors(anchors, target_set)

    details: dict[str, dict[str, list[str]]] = {}
    for caller in files:
        if caller in target_set:
            continue
        imported_targets = sorted(tf for tf in edges.get(caller, []) if tf in target_set)
        if not imported_targets:
            continue
        imported_syms = {sym for tf in imported_targets for sym in target_symbols.get(tf, ())}
        caller_refs = set(refs.get(caller, [])) | set(calls.get(caller, []))
        matched_syms = sorted(imported_syms & caller_refs) if imported_syms else []
        details[caller] = {"imports": imported_targets, "symbols": matched_syms}

    return {
        "target_files": sorted(target_set),
        "anchored_symbols": {k: sorted(v) for k, v in sorted(target_symbols.items()) if v},
        "impacted_files": sorted(details.keys()),
        "details": details,
    }


def evaluate_waves_blast_radius(
    tasks: list[dict],
    project_specs: dict | None,
    *,
    strict: bool = False,
) -> tuple[list[str], list[str]]:
    """Évalue le blast radius AST de chaque task contre le `repo_root` de son dépôt cible."""
    if not tasks or not isinstance(project_specs, dict):
        return [], []

    graph_cache: dict[Path, dict] = {}
    alerts: list[str] = []

    for idx, task in enumerate(tasks):
        if not isinstance(task, dict):
            continue
        raw_tid = str(task.get("id") or task.get("filename") or f"task#{idx}").strip()
        tid = raw_tid[:-3] if raw_tid.endswith(".md") else raw_tid
        target_proj = str(task.get("target_project") or "").strip()
        spec = project_specs.get(target_proj)
        repo_root = spec.get("repo_root") if isinstance(spec, dict) else None
        if not isinstance(repo_root, Path) or is_symlink_or_junction(repo_root) or not repo_root.is_dir():
            continue

        norm_files = list(dict.fromkeys(f for f in (_normalize_rel_path(str(x)) for x in (task.get("target_files") or [])) if f))
        raw_anchors = task.get("anchors") if isinstance(task.get("anchors"), dict) else {}
        if not any(f.endswith(".py") for f in norm_files) and not raw_anchors:
            continue

        resolved_repo = repo_root.resolve()
        if resolved_repo not in graph_cache:
            try:
                graph_cache[resolved_repo] = build_python_graph(resolved_repo)
            except (OSError, ValueError):
                continue

        blast = compute_blast_radius(graph_cache[resolved_repo], norm_files, raw_anchors)
        impacted = blast["impacted_files"]
        if not impacted:
            continue

        sym_map = blast["anchored_symbols"]
        target_labels = [
            f"{tf} ({', '.join(f'::{s}' for s in sym_map[tf])})" if sym_map.get(tf) else tf
            for tf in (blast["target_files"] or sorted(sym_map))
            if tf.endswith(".py") or tf in sym_map
        ]
        shown = ", ".join(impacted[:10])
        extra = f" (+{len(impacted) - 10} autre(s))" if len(impacted) > 10 else ""
        alerts.append(
            f"Blast radius Task `{tid}` (`{target_proj}`) : {', '.join(target_labels) or 'cibles'} "
            f"impacte {len(impacted)} fichier(s) hors périmètre : {shown}{extra}."
        )

    return ([], alerts) if strict else (alerts, [])
