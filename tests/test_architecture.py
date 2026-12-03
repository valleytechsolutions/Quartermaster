"""The structure described in docs/architecture.md, checked so that it stays true."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "quartermaster"
MODULES = sorted(path for path in PACKAGE.rglob("*.py") if "__pycache__" not in path.parts)


def dotted(path):
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imported(path):
    """Every quartermaster module the file imports, at the top or inside a function, as absolute names."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = dotted(path) if path.name == "__init__.py" else dotted(path).rpartition(".")[0]
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names if alias.name.split(".")[0] == "quartermaster")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[:len(base) - node.level + 1]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            if module.split(".")[0] != "quartermaster":
                continue
            names.add(module)
            names.update("%s.%s" % (module, alias.name) for alias in node.names)
    return names


def test_every_module_is_found():
    assert len(MODULES) > 50
    assert PACKAGE / "ui" / "app.py" in MODULES


@pytest.mark.parametrize("path", [p for p in MODULES if p.parent == PACKAGE and p.name != "__main__.py"],
                         ids=lambda p: p.name)
def test_nothing_below_the_ui_imports_the_ui(path):
    reached = sorted(name for name in imported(path) if name == "quartermaster.ui" or
                     name.startswith("quartermaster.ui."))
    assert reached == []


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_every_module_says_what_it_is_for(path):
    assert ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_no_module_is_taken_half_loaded_from_another_thread(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lookups = [node.lineno for node in ast.walk(tree)
               if isinstance(node, ast.Attribute) and node.attr == "modules"
               and isinstance(node.value, ast.Name) and node.value.id == "sys"]
    assert lookups == []


def test_the_radio_helper_stands_alone():
    """systemd runs it with `python3 -I` from /usr/lib/quartermaster, where the app's package is not importable."""
    tree = ast.parse((ROOT / "packaging" / "radiod.py").read_text(encoding="utf-8"))
    roots = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
             for alias in node.names}
    roots |= {(node.module or "").split(".")[0] for node in ast.walk(tree)
              if isinstance(node, ast.ImportFrom) and not node.level}
    assert "quartermaster" not in roots
    assert all(not isinstance(node, ast.ImportFrom) or not node.level for node in ast.walk(tree))


def test_the_ui_reaches_the_rest_only_through_the_package():
    """A screen may use the domain modules, but none of them may import a screen back, directly or through others."""
    graph = {dotted(path): {name for name in imported(path) if name in {dotted(p) for p in MODULES}}
             for path in MODULES}
    below = [name for name in graph if not name.startswith("quartermaster.ui") and name != "quartermaster.__main__"]
    for start in below:
        seen, stack = set(), [start]
        while stack:
            name = stack.pop()
            if name in seen:
                continue
            seen.add(name)
            stack.extend(graph.get(name, ()))
        assert not any(name.startswith("quartermaster.ui") for name in seen), start
