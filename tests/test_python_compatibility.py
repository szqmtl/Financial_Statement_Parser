"""Regression tests for the package's declared Python compatibility."""

import ast
import unittest
from pathlib import Path


class PythonCompatibilityTests(unittest.TestCase):
    """Verify source files use syntax and APIs available in the minimum version."""

    def test_package_sources_support_python_3_9(self):
        """Reject Python 3.10-only syntax and dataclass configuration."""
        package_dir = Path(__file__).parents[1] / "financial_csv_parser"

        for path in package_dir.glob("*.py"):
            with self.subTest(path=path.name):
                source = path.read_text(encoding="utf-8")
                try:
                    tree = ast.parse(source, filename=str(path), feature_version=(3, 9))
                except TypeError:
                    tree = ast.parse(source, filename=str(path), feature_version=9)

                dataclass_calls = (
                    node
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "dataclass"
                )
                self.assertFalse(
                    any(
                        keyword.arg == "slots"
                        for call in dataclass_calls
                        for keyword in call.keywords
                    ),
                    f"{path} uses dataclass(slots=...), which requires Python 3.10",
                )


if __name__ == "__main__":
    unittest.main()
