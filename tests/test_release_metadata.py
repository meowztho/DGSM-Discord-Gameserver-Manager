"""Release metadata must be importable without repository-side files.

tests/run_isolated.py copies only src/*.py and tests/*.py, so the version owner
is validated here; the Git tag and release notes coupling is enforced by the
build workflow gate.
"""
import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import version


class ReleaseMetadataTests(unittest.TestCase):
    def test_version_is_a_semver_triplet(self):
        value = version.__version__
        self.assertIsInstance(value, str)
        self.assertTrue(value)
        self.assertEqual(value, value.strip())
        self.assertRegex(value, r"^\d+\.\d+\.\d+$")

    def test_version_alias_matches_dunder_version(self):
        self.assertEqual(version.VERSION, version.__version__)

    def test_version_module_is_self_contained_metadata(self):
        source = Path(version.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                continue  # Module docstring.
            self.assertIsInstance(node, ast.Assign)
            if isinstance(node.value, ast.Name):
                continue  # Alias to another name in this module.
            self.assertIsInstance(node.value, ast.Constant)
            self.assertIsInstance(node.value.value, str)
