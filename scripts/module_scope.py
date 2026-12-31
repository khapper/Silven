"""Export and check the files a delegated module task may change."""
from __future__ import annotations

import argparse
import ast
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAGIC_ERASER = Path("silven/photo_algorithms/magic_erase.py")
SCOPES = {"magic-erase": frozenset({MAGIC_ERASER})}
MAGIC_IMPORTS = {
    "__future__": {"annotations"},
    "PySide6.QtCore": {"QPoint"},
    "PySide6.QtGui": {"QImage"},
    "threading": {"Event"},
    "pathlib": {"Path"},
}
MAGIC_STDLIB = {"collections", "ctypes", "functools", "itertools", "math", "typing"}


def check_magic_erase(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    entry_points = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "erase_color"]
    if len(entry_points) != 1:
        raise ValueError(f"{path.name}: expected one erase_color function")
    args = entry_points[0].args
    if ([arg.arg for arg in args.args] != ["image", "seed", "tolerance"]
            or [arg.arg for arg in args.kwonlyargs] != ["cancel"]
            or args.posonlyargs or args.vararg or args.kwarg
            or len(args.kw_defaults) != 1 or not isinstance(args.kw_defaults[0], ast.Constant)
            or args.kw_defaults[0].value is not None):
        raise ValueError(f"{path.name}: expected erase_color(image, seed, tolerance, *, cancel=None)")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            permitted = all(alias.name in MAGIC_STDLIB for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names = {alias.name for alias in node.names}
            permitted = not node.level and "*" not in names and (
                node.module in MAGIC_STDLIB or names <= MAGIC_IMPORTS.get(node.module, set())
            )
        else:
            continue
        if not permitted:
            raise ValueError(f"{path.name}:{node.lineno}: import is outside the algorithm boundary")
    compile(tree, str(path), "exec")


def check_scope(folder: Path, scope: str) -> None:
    if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
        raise ValueError("The candidate must be a regular directory.")
    allowed = SCOPES[scope]
    allowed_dirs = {parent for path in allowed for parent in path.parents}
    found = set()

    def raise_walk_error(error: OSError) -> None:
        raise error

    for dirname, dirs, files in os.walk(folder, onerror=raise_walk_error):
        current = Path(dirname)
        for name in (*dirs, *files):
            path = current / name
            relative = path.relative_to(folder)
            if path.is_symlink() or path.is_junction():
                raise ValueError(f"Links are outside scope: {relative}")
            if name in dirs and relative in allowed_dirs:
                continue
            if relative not in allowed or not path.is_file():
                raise ValueError(f"Path is outside scope: {relative}")
            found.add(relative)
    if found != allowed:
        raise ValueError(f"Missing files: {', '.join(map(str, sorted(allowed - found)))}")
    if scope == "magic-erase":
        check_magic_erase(folder / MAGIC_ERASER)


def stage_scope(folder: Path, scope: str) -> None:
    folder.mkdir()
    for relative in SCOPES[scope]:
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("stage", "check"))
    parser.add_argument("scope", choices=SCOPES)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "stage":
            stage_scope(args.folder, args.scope)
        else:
            check_scope(args.folder, args.scope)
    except (OSError, SyntaxError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"{args.command}: {args.scope} — {args.folder}")


if __name__ == "__main__":
    main()
