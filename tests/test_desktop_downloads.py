import ast
import types
import unittest
from pathlib import Path


class DesktopDownloadsTests(unittest.TestCase):
    def test_downloads_enabled_before_window_only_on_windows(self):
        source = (Path(__file__).resolve().parent.parent / "iniciar.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        matches = [node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Subscript) and isinstance(target.value, ast.Attribute)
                           and target.value.attr == "settings" and isinstance(target.slice, ast.Constant)
                           and target.slice.value == "ALLOW_DOWNLOADS" for target in node.targets)]
        self.assertEqual(len(matches), 1)
        assignment = matches[0]
        windows_if = next(node for node in ast.walk(tree) if isinstance(node, ast.If) and assignment in node.body)
        create_window = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                             and isinstance(node.func, ast.Attribute) and node.func.attr == "create_window")
        self.assertLess(windows_if.lineno, create_window.lineno)
        code = compile(ast.fix_missing_locations(ast.Module(body=[windows_if], type_ignores=[])), "iniciar.py", "exec")
        for system, expected in (("Windows", True), ("Linux", False)):
            with self.subTest(system=system):
                webview = types.SimpleNamespace(settings={"ALLOW_DOWNLOADS": False})
                exec(code, {"webview": webview, "platform": types.SimpleNamespace(system=lambda: system)})
                self.assertEqual(webview.settings["ALLOW_DOWNLOADS"], expected)
