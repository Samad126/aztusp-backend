"""The shape of the code: which parts may import which, and how long a file may get. No database needed.

These fail when a change blurs the layers (for example, scraping importing the API), so the structure does not erode quietly.
"""

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "app"
MAX_LINES = 420  # the longest file today (scraping/client.py) is 407; split a file before raising this

# Each area and the other areas it may import. An area missing here (api) may import anything.
ALLOWED = {
    "config": set(),
    "migrations": set(),
    "db": {"migrations"},
    "schemas": set(),
    "photos": set(),
    "observability": set(),
    "scraping": {"config"},
    "timetable": {"config", "scraping"},
    "watcher": {"config", "db", "observability", "scraping"},
    "main": {"api", "observability"},
}


def area_of(path: Path) -> str:
    return path.relative_to(APP).parts[0].removesuffix(".py")


def imported_areas(path: Path) -> set[str]:
    """The top-level areas of `app` that this file imports."""
    package = ["app", *path.relative_to(APP).parts[:-1]]
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                target = package[: len(package) - (node.level - 1)] + (node.module.split(".") if node.module else [])
            else:
                target = (node.module or "").split(".")
            if target[:1] != ["app"]:
                continue
            if len(target) > 1:
                found.add(target[1])
            else:
                found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "app" and len(parts) > 1:
                    found.add(parts[1])
    return found


FILES = [p for p in sorted(APP.rglob("*.py")) if p != APP / "__init__.py"]


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(APP)))
def test_a_module_imports_only_the_areas_its_layer_allows(path):
    area = area_of(path)
    if area not in ALLOWED:
        return
    extra = imported_areas(path) - {area} - ALLOWED[area]
    assert not extra, f"{path.relative_to(APP)} ({area}) imports {sorted(extra)}; it may import {sorted(ALLOWED[area])}"


def test_only_main_imports_the_api_package():
    users = [str(p.relative_to(APP)) for p in FILES if area_of(p) not in ("api", "main") and "api" in imported_areas(p)]
    assert users == []


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(APP)))
def test_a_file_stays_within_the_length_limit(path):
    lines = len(path.read_text().splitlines())
    assert lines <= MAX_LINES, f"{path.relative_to(APP)} has {lines} lines (limit {MAX_LINES}): split it by concern"


def test_the_layer_table_covers_every_area_but_the_api():
    areas = {area_of(p) for p in FILES}
    assert areas - set(ALLOWED) == {"api"}
