#!/usr/bin/env python3
"""Tests unitaires pour plugin/core/code_graph.py et plugin/scripts/code_graph_audit.py (100 % stdlib)."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "plugin"
sys.path.insert(0, str(PLUGIN_ROOT))
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import code_graph_audit  # noqa: E402
from core import code_graph  # noqa: E402


class TestCodeGraphAndAuditCLI(unittest.TestCase):
    def test_build_python_graph_relative_absolute_syntax_error_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            pkg = repo / "src" / "mypkg"
            sub = pkg / "sub"
            sub.mkdir(parents=True)
            (repo / ".git").mkdir()
            (repo / ".venv").mkdir()
            (repo / "node_modules").mkdir()
            (repo / "__pycache__").mkdir()
            (repo / "build").mkdir()
            (repo / "dist").mkdir()

            # Fichiers dans dossiers exclus : doivent être ignorés
            for excl in (".git", ".venv", "node_modules", "__pycache__", "build", "dist"):
                (repo / excl / "ignored.py").write_text("import os\n", encoding="utf-8")

            (pkg / "__init__.py").write_text("from . import helper\n", encoding="utf-8")
            (pkg / "helper.py").write_text(
                "class Engine:\n"
                "    async def run_async(self) -> int:\n"
                "        return 42\n\n"
                "def compute(x: int) -> int:\n"
                "    return x + 1\n",
                encoding="utf-8",
            )
            (sub / "__init__.py").write_text("", encoding="utf-8")
            (sub / "worker.py").write_text(
                "from ..helper import compute\n"
                "from mypkg.helper import Engine\n\n"
                "def execute() -> int:\n"
                "    eng = Engine()\n"
                "    return compute(1) + len(str(eng))\n",
                encoding="utf-8",
            )
            (repo / "broken.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
            (repo / "standalone.py").write_text("VALUE = 1\n", encoding="utf-8")

            outside = root / "outside.py"
            outside.write_text("SECRET = 1\n", encoding="utf-8")
            outside_dir = root / "outside_dir"
            outside_dir.mkdir()
            (outside_dir / "leak.py").write_text("LEAK = 1\n", encoding="utf-8")

            sym_file = repo / "sym_file.py"
            sym_dir = repo / "sym_dir"
            try:
                sym_file.symlink_to(outside)
                sym_dir.symlink_to(outside_dir)
                symlinks_supported = True
            except (OSError, NotImplementedError):
                symlinks_supported = False

            graph = code_graph.build_python_graph(repo)
            self.assertEqual(graph["repo_root"], str(repo.resolve()))
            self.assertIn("src/mypkg/helper.py", graph["files"])
            self.assertIn("src/mypkg/sub/worker.py", graph["files"])
            self.assertIn("broken.py", graph["files"])
            self.assertIn("standalone.py", graph["files"])
            for excl in (".git", ".venv", "node_modules", "__pycache__", "build", "dist"):
                self.assertNotIn(f"{excl}/ignored.py", graph["files"])
            if symlinks_supported:
                self.assertNotIn("sym_file.py", graph["files"])
                self.assertNotIn("sym_dir/leak.py", graph["files"])

            self.assertEqual(len(graph["parse_errors"]), 1)
            self.assertEqual(graph["parse_errors"][0]["file"], "broken.py")

            self.assertIn("src/mypkg/helper.py", graph["edges"]["src/mypkg/__init__.py"])
            self.assertIn("src/mypkg/helper.py", graph["edges"]["src/mypkg/sub/worker.py"])
            self.assertIn("src/mypkg/sub/worker.py", graph["importers"]["src/mypkg/helper.py"])
            self.assertIn("src/mypkg/__init__.py", graph["importers"]["src/mypkg/helper.py"])

            self.assertIn("Engine", graph["defs"]["src/mypkg/helper.py"])
            self.assertIn("Engine.run_async", graph["defs"]["src/mypkg/helper.py"])
            self.assertIn("compute", graph["defs"]["src/mypkg/helper.py"])
            self.assertIn("compute", graph["calls"]["src/mypkg/sub/worker.py"])
            self.assertIn("Engine", graph["calls"]["src/mypkg/sub/worker.py"])
            self.assertIn("compute", graph["refs"]["src/mypkg/sub/worker.py"])

            if symlinks_supported:
                sym_repo = root / "sym_repo"
                sym_repo.symlink_to(repo)
                with self.assertRaises(ValueError):
                    code_graph.build_python_graph(sym_repo)

    def test_detect_god_nodes_cycles_and_isolated_modules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "hub.py").write_text("def core():\n    return 1\n", encoding="utf-8")
            for idx in range(4):
                (repo / f"c{idx}.py").write_text("import hub\n", encoding="utf-8")
            (repo / "cyc_a.py").write_text("import cyc_b\n", encoding="utf-8")
            (repo / "cyc_b.py").write_text("import cyc_c\n", encoding="utf-8")
            (repo / "cyc_c.py").write_text("import cyc_a\n", encoding="utf-8")
            (repo / "isolated.py").write_text("X = 10\n", encoding="utf-8")

            graph = code_graph.build_python_graph(repo)
            analysis = code_graph.detect_god_nodes_and_cycles(graph, top=5, fan_in_warn=3, fan_out_warn=2)

            self.assertEqual(analysis["fan_in"]["hub.py"], 4)
            self.assertEqual(analysis["fan_out"]["hub.py"], 0)
            self.assertEqual([g["module"] for g in analysis["god_nodes"]], ["hub.py"])
            self.assertTrue(analysis["god_nodes"][0]["warn"])
            self.assertEqual(analysis["isolated_modules"], ["isolated.py"])
            self.assertEqual(len(analysis["cycles"]), 1)
            self.assertEqual(analysis["cycles"][0], ["cyc_a.py", "cyc_b.py", "cyc_c.py", "cyc_a.py"])
            self.assertEqual(analysis["metrics"]["cycle_count"], 1)
            self.assertEqual(analysis["metrics"]["god_node_count"], 1)
            self.assertEqual(analysis["metrics"]["isolated_count"], 1)

            # Sans dépassement de seuil, god_nodes retombe sur top N
            analysis_top = code_graph.detect_god_nodes_and_cycles(graph, top=2, fan_in_warn=20, fan_out_warn=20)
            self.assertEqual(len(analysis_top["god_nodes"]), 2)
            self.assertEqual(analysis_top["god_nodes"][0]["module"], "hub.py")
            self.assertFalse(analysis_top["god_nodes"][0]["warn"])

    def test_compute_blast_radius_imports_and_anchored_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "mod.py").write_text(
                "class Worker:\n"
                "    def dispatch(self) -> None:\n"
                "        pass\n\n"
                "def helper() -> None:\n"
                "    pass\n\n"
                "def main() -> int:\n"
                "    return 0\n",
                encoding="utf-8",
            )
            (repo / "other.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
            (repo / "imp_caller.py").write_text("import mod\n", encoding="utf-8")
            (repo / "sym_caller.py").write_text("import mod\ndef call(w: mod.Worker):\n    return w.dispatch()\n", encoding="utf-8")
            (repo / "fn_caller.py").write_text("from mod import helper\ndef call():\n    return helper()\n", encoding="utf-8")
            (repo / "false_main.py").write_text("def main() -> int:\n    return 1\n\nif __name__ == '__main__':\n    main()\n", encoding="utf-8")
            (repo / "unimported_helper.py").write_text("def helper() -> None:\n    pass\n\ndef invoke():\n    return helper()\n", encoding="utf-8")
            (repo / "only_mod_calls_run.py").write_text("import mod\ndef run():\n    return 2\nrun()\n", encoding="utf-8")
            (repo / "unrelated.py").write_text("def other():\n    return 1\n", encoding="utf-8")

            graph = code_graph.build_python_graph(repo)
            blast = code_graph.compute_blast_radius(
                graph,
                ["mod.py", "other.py"],
                anchors={
                    "mod.py": ["mod.py::Worker.dispatch (~L2)", "mod.py::helper (~L5)", "mod.py::main (~L8)"],
                    "other.py": ["other.py::run (~L1)"],
                },
            )
            self.assertEqual(
                blast["impacted_files"],
                ["fn_caller.py", "imp_caller.py", "only_mod_calls_run.py", "sym_caller.py"],
            )
            self.assertEqual(blast["details"]["imp_caller.py"]["imports"], ["mod.py"])
            self.assertIn("dispatch", blast["details"]["sym_caller.py"]["symbols"])
            self.assertIn("helper", blast["details"]["fn_caller.py"]["symbols"])
            self.assertEqual(blast["details"]["only_mod_calls_run.py"]["symbols"], [])
            self.assertNotIn("false_main.py", blast["impacted_files"])
            self.assertNotIn("unimported_helper.py", blast["impacted_files"])
            self.assertNotIn("unrelated.py", blast["impacted_files"])

    def test_utf8_bom_parsing_and_exclude_tests_option(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / "pkg").mkdir(parents=True)
            (repo / "tests").mkdir()
            (repo / "pkg" / "bom_mod.py").write_bytes(b"\xef\xbb\xbfdef main() -> int:\n    return 7\n")
            (repo / "tests" / "test_bom.py").write_text("from pkg import bom_mod\n", encoding="utf-8")
            (repo / "pkg" / "sample_test.py").write_text("import pkg.bom_mod\n", encoding="utf-8")

            g_all = code_graph.build_python_graph(repo)
            self.assertEqual(g_all["parse_errors"], [])
            self.assertIn("pkg/bom_mod.py", g_all["files"])
            self.assertIn("main", g_all["defs"]["pkg/bom_mod.py"])
            self.assertIn("tests/test_bom.py", g_all["files"])
            self.assertIn("pkg/sample_test.py", g_all["files"])

            g_no_tests = code_graph.build_python_graph(repo, exclude_tests=True)
            self.assertEqual(g_no_tests["files"], ["pkg/bom_mod.py"])
            self.assertEqual(g_no_tests["parse_errors"], [])

    def test_cli_code_graph_audit_json_md_and_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "app"
            repo.mkdir()
            (repo / "a.py").write_text("import b\n", encoding="utf-8")
            (repo / "b.py").write_text("import a\n", encoding="utf-8")
            (repo / "iso.py").write_text("X = 1\n", encoding="utf-8")

            before = sorted(p.name for p in repo.iterdir())
            buf_json = io.StringIO()
            with contextlib.redirect_stdout(buf_json):
                rc_json = code_graph_audit.main(["--repo", str(repo), "--json", "--top", "5", "--fan-in-warn", "1", "--fan-out-warn", "1"])
            self.assertEqual(rc_json, 0)
            payload = json.loads(buf_json.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["metrics"]["module_count"], 3)
            self.assertEqual(payload["metrics"]["cycle_count"], 1)
            self.assertEqual(payload["isolated_modules"], ["iso.py"])

            buf_md = io.StringIO()
            with contextlib.redirect_stdout(buf_md):
                rc_md = code_graph_audit.main(["--repo", str(repo), "--md"])
            self.assertEqual(rc_md, 0)
            md_out = buf_md.getvalue()
            self.assertIn("# Code Graph Audit", md_out)
            self.assertIn("## God Nodes", md_out)
            self.assertIn("## Cycles d'imports", md_out)
            self.assertIn("`iso.py`", md_out)
            self.assertEqual(sorted(p.name for p in repo.iterdir()), before)

            # Répertoire inexistant -> code != 0
            err_missing = io.StringIO()
            with contextlib.redirect_stderr(err_missing):
                rc_missing = code_graph_audit.main(["--repo", str(root / "missing")])
            self.assertNotEqual(rc_missing, 0)

            sym_repo = root / "sym-app"
            try:
                sym_repo.symlink_to(repo)
            except (OSError, NotImplementedError):
                pass
            else:
                err_sym = io.StringIO()
                with contextlib.redirect_stderr(err_sym):
                    rc_sym = code_graph_audit.main(["--repo", str(sym_repo)])
                self.assertNotEqual(rc_sym, 0)
                self.assertIn("symlink", err_sym.getvalue().lower())

    def test_line_budgets(self) -> None:
        cg_lines = len((PLUGIN_ROOT / "core" / "code_graph.py").read_text(encoding="utf-8").splitlines())
        cli_lines = len((PLUGIN_ROOT / "scripts" / "code_graph_audit.py").read_text(encoding="utf-8").splitlines())
        skill_lines = len((PLUGIN_ROOT / "skills" / "gravity-architect" / "SKILL.md").read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(cg_lines, 450)
        self.assertLessEqual(cli_lines, 220)
        self.assertLessEqual(skill_lines, 160)


if __name__ == "__main__":
    unittest.main()
