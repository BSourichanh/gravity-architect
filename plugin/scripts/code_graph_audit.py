#!/usr/bin/env python3
"""CLI lecture seule d'audit AST Python : God Nodes (fan-in/fan-out), cycles et modules isolés."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from _shared.path_safety import is_symlink_or_junction  # noqa: E402
from core.code_graph import build_python_graph, detect_god_nodes_and_cycles  # noqa: E402
from core.io_utils import configure_utf8_stdio  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    """Construit le parseur CLI de `code_graph_audit.py`."""
    parser = argparse.ArgumentParser(
        description="Audit AST lecture seule d'un dépôt Python (God Nodes, cycles d'imports, modules isolés)."
    )
    parser.add_argument("--repo", type=Path, default=Path("."), help="Racine du dépôt Python à auditer (défaut : .).")
    parser.add_argument("--json", action="store_true", help="Sortie JSON structurée.")
    parser.add_argument("--md", action="store_true", help="Sortie Markdown structurée.")
    parser.add_argument("--top", type=int, default=10, help="Nombre maximal de nœuds affichés si aucun seuil n'est dépassé (défaut : 10).")
    parser.add_argument("--fan-in-warn", type=int, default=5, help="Seuil d'alerte fan-in (défaut : 5).")
    parser.add_argument("--fan-out-warn", type=int, default=8, help="Seuil d'alerte fan-out (défaut : 8).")
    return parser


def render_markdown(graph: dict, analysis: dict) -> str:
    """Formate le rapport d'audit AST en Markdown sans écriture disque."""
    metrics = analysis["metrics"]
    lines = [
        f"# Code Graph Audit — `{graph['repo_root']}`",
        "",
        "## Métriques globales",
        f"- **Modules Python :** `{metrics['module_count']}`",
        f"- **Arêtes d'imports internes :** `{metrics['edge_count']}`",
        f"- **God Nodes (> seuils fan_in={metrics['fan_in_warn']} / fan_out={metrics['fan_out_warn']}) :** `{metrics['god_node_count']}`",
        f"- **Cycles d'imports :** `{metrics['cycle_count']}`",
        f"- **Modules isolés :** `{metrics['isolated_count']}`",
        f"- **Erreurs de parsing AST :** `{metrics['parse_error_count']}`",
        "",
        "## God Nodes / Top modules",
    ]
    god_nodes = analysis["god_nodes"]
    if god_nodes:
        lines.extend([
            "| Module | Fan-in | Fan-out | Degré | Alerte |",
            "| :--- | :---: | :---: | :---: | :--- |",
        ])
        for item in god_nodes:
            alert = ", ".join(item["reasons"]) if item["reasons"] else "-"
            lines.append(f"| `{item['module']}` | {item['fan_in']} | {item['fan_out']} | {item['degree']} | {alert} |")
    else:
        lines.append("- *Aucun module avec imports internes détecté.*")

    lines.extend(["", "## Cycles d'imports"])
    if analysis["cycles"]:
        for cyc in analysis["cycles"]:
            lines.append(f"- {' -> '.join(f'`{m}`' for m in cyc)}")
    else:
        lines.append("- *Aucun cycle détecté.*")

    lines.extend(["", "## Modules isolés"])
    if analysis["isolated_modules"]:
        for mod in analysis["isolated_modules"]:
            lines.append(f"- `{mod}`")
    else:
        lines.append("- *Aucun module isolé.*")

    if graph.get("parse_errors"):
        lines.extend(["", "## Erreurs de parsing AST"])
        for err in graph["parse_errors"]:
            lineno = f" (L{err['lineno']})" if err.get("lineno") else ""
            lines.append(f"- `{err['file']}`{lineno} : {err['error']}")

    return "\n".join(lines)


def run_audit(
    repo_path: Path,
    *,
    top: int = 10,
    fan_in_warn: int = 5,
    fan_out_warn: int = 8,
) -> tuple[dict, dict]:
    """Valide le chemin `--repo` (anti-symlink) et exécute l'analyse AST RO."""
    raw = repo_path.expanduser()
    if is_symlink_or_junction(raw):
        raise ValueError(f"Chemin --repo symlink/junction interdit : {repo_path}")
    if not raw.exists() or not raw.is_dir():
        raise ValueError(f"Répertoire --repo introuvable ou invalide : {repo_path}")
    if top < 0 or fan_in_warn < 0 or fan_out_warn < 0:
        raise ValueError("Les paramètres --top, --fan-in-warn et --fan-out-warn doivent être >= 0.")

    graph = build_python_graph(raw)
    analysis = detect_god_nodes_and_cycles(graph, top=top, fan_in_warn=fan_in_warn, fan_out_warn=fan_out_warn)
    return graph, analysis


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée CLI lecture seule pour `scripts/code_graph_audit.py`."""
    configure_utf8_stdio()
    args = build_parser().parse_args(argv)
    try:
        graph, analysis = run_audit(
            args.repo,
            top=args.top,
            fan_in_warn=args.fan_in_warn,
            fan_out_warn=args.fan_out_warn,
        )
    except (OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"[erreur] Audit AST impossible : {exc}", file=sys.stderr)
        return 1

    if args.json:
        payload = {
            "ok": True,
            "repo_root": graph["repo_root"],
            "metrics": analysis["metrics"],
            "god_nodes": analysis["god_nodes"],
            "cycles": analysis["cycles"],
            "isolated_modules": analysis["isolated_modules"],
            "parse_errors": graph["parse_errors"],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(render_markdown(graph, analysis))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
