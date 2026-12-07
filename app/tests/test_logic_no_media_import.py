"""app/logic.py must import neither app.media_view nor tools.media (Requirement 6.5)."""
import ast
from pathlib import Path

LOGIC = Path(__file__).resolve().parents[1] / "logic.py"
FORBIDDEN = ("media", "app.media", "app.media_view", "tools.media")


def _imported_modules(tree: ast.AST) -> list[str]:
    """Return dotted names of every module imported, with relative imports resolved against `app`."""
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:  # relative import inside the app package
                base = "app" + ("." + base if base else "")
            names.append(base)
            # `from app import media_view` / `from tools import media` / `from . import media`
            names.extend(f"{base}.{a.name}" for a in node.names)
    return names


def test_logic_does_not_import_media():
    tree = ast.parse(LOGIC.read_text(encoding="utf-8"))
    offenders = [
        n for n in _imported_modules(tree)
        if any(n == f or n.startswith(f + ".") or n.endswith("." + f.split(".")[-1]) and "media" in n
               for f in FORBIDDEN)
    ]
    assert offenders == []
