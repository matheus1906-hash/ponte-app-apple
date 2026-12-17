"""Verificação estática: nada usado na montagem da janela pode ser criado depois dela.

Pega o tipo de erro que derrubou a v1.2 ("'MainWindow' object has no attribute
'visible_timer'") sem precisar de tela nem do PySide6.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "ponte" / "gui" / "main_window.py"


def _class(tree: ast.Module, name: str) -> ast.ClassDef:
    return next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)


def _self_calls(fn: ast.FunctionDef) -> set[str]:
    out = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "self":
            out.add(n.func.attr)
    return out


def _attrs(fn: ast.AST, ctx) -> set[str]:
    return {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
            and n.value.id == "self" and isinstance(n.ctx, ctx)}


def test_everything_used_while_building_exists_before():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    cls = _class(tree, "MainWindow")
    methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
    init = methods["__init__"]

    # atributos criados no __init__ antes da chamada self._build_ui()
    before: set[str] = set()
    for stmt in init.body:
        if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_build_ui"
               for n in ast.walk(stmt)):
            break
        before |= _attrs(stmt, ast.Store)

    # todos os métodos alcançáveis a partir de _build_ui (chamadas diretas self.x())
    seen, stack = set(), ["_build_ui"]
    while stack:
        name = stack.pop()
        if name in seen or name not in methods:
            continue
        seen.add(name)
        stack.extend(_self_calls(methods[name]) - seen)

    created_in_build = set().union(*(_attrs(methods[m], ast.Store) for m in seen))
    used = set().union(*(_attrs(methods[m], ast.Load) for m in seen))
    missing = used - before - created_in_build - set(methods) - {"settings"} - _qt_inherited()
    assert not missing, f"usados na montagem antes de existir: {sorted(missing)}"


def _qt_inherited() -> set[str]:
    return {"setCentralWidget", "addAction", "sender", "setWindowTitle", "setWindowIcon", "resize",
            "setMinimumSize", "winId", "restoreGeometry", "saveGeometry"}
