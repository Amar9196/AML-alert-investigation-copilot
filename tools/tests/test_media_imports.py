"""tools/media.py must stay a pure module (Requirement 9.9)."""
from __future__ import annotations

import ast
from pathlib import Path

MEDIA_PATH = Path(__file__).resolve().parents[1] / "media.py"
FORBIDDEN = {"streamlit", "agent", "audit", "app"}


def _imported_roots() -> set[str]:
    tree = ast.parse(MEDIA_PATH.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                roots.add(node.module.split(".")[0])
            elif node.level > 0:
                # relative import: "from . import agent" or "from .tools import x"
                if node.module:
                    roots.add(node.module.split(".")[0])
                roots.update(alias.name.split(".")[0] for alias in node.names)
    return roots


def test_media_imports_no_forbidden_modules():
    assert _imported_roots() & FORBIDDEN == set()
