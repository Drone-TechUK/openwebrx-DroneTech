import ast
import pathlib
import sys
from unittest import TestCase

import linkmonitor


class ImportTest(TestCase):
    def test_it_needs_only_python_and_numpy(self):
        # that is what lets it run on Windows, Linux and a Raspberry Pi alike
        for path in pathlib.Path(linkmonitor.__file__).parent.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module] if isinstance(node, ast.ImportFrom) else []
                for name in names:
                    self.assertIn(name.split(".")[0], sys.stdlib_module_names | {"numpy", "linkmonitor"}, path.name)
