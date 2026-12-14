"""Reading the course pages: pure functions on parsed HTML, with no requests of their own (see courses.py for those)."""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Comment, Tag

from .parsing import safe_url
from .targets import FIELD_MAP


# Labels in the plan's top info table that clash with FIELD_MAP (its "Həftə" is a count).
PLAN_INFO_MAP = {
    "Professor adı": "professor",
    "Bölmə": "section",
    "Kafedra/Kurs/Qrup": "department_group",
    "Tələbələrin sayı": "student_count",
    "Kredit": "credits",
    "Saatlar": "hours",
    "Həftə": "weeks",
}

PLAN_TABLE_MAP = {
    "Dərsliyin növü": "book_type",
    "Müəllif": "author",
    "Dərsliyin adı": "title",
    "Nəşriyyat": "publisher",
    "Nəşr ili": "year",
    "Həftə": "week",
    "Movzu": "topic",
    "Tədris metodları": "teaching_methods",
    "Didaktik materiallar": "materials",
    "Avadanlıq": "equipment",
}

# Column labels of the list tabs (notices, board, materials, tasks); anything else falls back to FIELD_MAP.
TAB_COLUMN_MAP = {
    "Tarix": "date",
    "Sərbəst işin növü": "task_type",
    "Qiymətləndirmə": "evaluation",
    "Başlanğıc": "start_date",
    "Son gun": "end_date",
}

ATTEND_INFO_MAP = {
    "Fənnin adı": "course",
    "Saatların cəmi": "total_hours",
    "Həftəlik dərs saatları": "weekly_hours",
    "Kredit": "credits",
    "Qrup": "group",
    "Müəllim": "teacher",
}

# CSS classes of the attendance marks (see the legend on the page: i/e present, q/b absent, d/e not entered).
ATTEND_MARKS = {"ie": "present", "qb": "absent", "nd": "not_entered"}

SEND_VIEW = re.compile(r"send_view\(\s*['\"]?([^'\")\s]+)")

# `Məşğələ` is quiz 1 + midterm + quiz 2 = 40 points. Some courses still print an outdated maximum (e.g. `Məşğələ(30)`).
ATTENDANCE_COLUMN = re.compile(r"davamiyy", re.I)

MESGELE = re.compile(r"məşğələ", re.I)

MESGELE_MAX = "40"

SCORE_LABEL = re.compile(r"^(.*?)\s*\(\s*(\d+(?:[.,]\d+)?)\s*\)$")


def _clean(text: str) -> str:
    return " ".join(text.split())


def _is_hidden(tag: Tag) -> bool:
    """True if the element or an ancestor has an inline display:none (the site keeps old layouts hidden)."""
    return any("display:none" in (el.get("style") or "").replace(" ", "").lower() for el in (tag, *tag.parents) if isinstance(el, Tag))


def _visible_tables(content: Tag | BeautifulSoup) -> list[Tag]:
    return [table for table in content.find_all("table") if not _is_hidden(table)]


def _table_records(table: Tag, page_url: str) -> list[dict[str, str]]:
    """Records for a list table: the first row names the columns, unless the header is loose (see _loose_header).

    A lone cell spanning the table ("Qeyd olunmuş material yoxdur") is the site's empty state and is
    skipped. When a row opens a detail view with send_view(<id>), that id is returned as "id", and the
    first link in a row as "link".
    """
    rows = [(row, row.find_all(["td", "th"], recursive=False)) for row in table.find_all("tr")]
    rows = [(row, cells) for row, cells in rows if cells]
    if loose := _loose_header(table):
        header, data = loose, rows
    elif len(rows) >= 2:
        header, data = rows[0][1], rows[1:]
    else:
        return []
    labels = [_clean(cell.get_text(" ", strip=True)) for cell in header]
    keys = [TAB_COLUMN_MAP.get(label) or FIELD_MAP.get(label) or label or f"column_{i}" for i, label in enumerate(labels, 1)]

    records = []
    for row, cells in data:
        if len(cells) == 1 and (cells[0].get("colspan") or len(keys) > 1):
            continue
        row_keys = keys if len(cells) == len(keys) else [f"column_{i}" for i in range(1, len(cells) + 1)]
        record = {key: cell.get_text(" ", strip=True) for key, cell in zip(row_keys, cells)}
        if (detail_id := _detail_id(row)) is not None:
            record["id"] = detail_id
        link = next(
            (url for a in row.find_all("a", href=True) if not a["href"].strip().startswith("#") and (url := safe_url(urljoin(page_url, a["href"])))),
            None,
        )
        if link:
            record["link"] = link
        records.append(record)
    return records


def _loose_header(table: Tag) -> list[Tag]:
    """Header cells the portal writes straight into <thead>, with no row around them (`<thead><th>Movzu</th>...</thead>`).

    A header inside a row is not loose, and neither is a table without a <thead>."""
    thead = table.find("thead")
    if thead is None:
        return []
    return [cell for cell in thead.find_all(["td", "th"]) if cell.find_parent(["tr", "thead"]) is thead]


def _detail_id(row: Tag) -> str | None:
    for el in (row, *row.find_all(attrs={"onclick": True}), *row.find_all("a", href=True)):
        match = SEND_VIEW.search((el.get("onclick") or "") + " " + (el.get("href") or ""))
        if match:
            return match.group(1)
    return None


def _score_grid(table: Tag) -> list[list[str]]:
    """Like _grid, but the portal puts the score table's header cells straight in <tbody> without a <tr>."""
    loose = [c.get_text(" ", strip=True) for c in table.find_all(["td", "th"]) if c.find_parent("tr") is None]
    return ([loose] if loose else []) + _grid(table)


def _find_score_table(content: Tag | BeautifulSoup) -> Tag | None:
    """The score table by its `Toplam` (total) column, for when the usual id is missing."""
    tables = [t for t in content.find_all("table") if t.find("table") is None and "toplam" in t.get_text().lower()]
    return tables[0] if tables else None


def _text(cell: Tag) -> str:
    return _clean(cell.get_text(" ", strip=True))


def _mark(number: str, cell: Tag) -> dict:
    classes = {c for el in (cell, *cell.select("[class]")) for c in el.get("class", [])}
    return {"session": number, "status": _text(cell) or None, "mark": next((ATTEND_MARKS[c] for c in classes if c in ATTEND_MARKS), None)}


def _student_rows(journal: Tag, count: int) -> list[list[Tag]]:
    """Cells of every student row: number, id and name, one cell per class meeting, then the totals."""
    return [
        cells
        for row in journal.find_all("tr")
        if row.find_parent("thead") is None and len(cells := row.find_all(["th", "td"], recursive=False)) >= 3 + count
    ]


def _attendance_info(table: Tag) -> tuple[dict[str, str], dict[str, str]]:
    """Course summary and the legend of mark codes.

    Row 1 holds the labels (one cell spans two rows and holds the dates), row 2 the values and
    row 3 the legend ("Davamiyyət : i/e", "Mühazirə : M", ...), one cell per entry.
    """
    rows = [_cells(row) for row in table.find_all("tr")]
    rows = [cells for cells in rows if cells]
    if len(rows) < 2:
        return {}, {}
    labels = [c for c in rows[0] if not c.get("rowspan")]
    info = {ATTEND_INFO_MAP.get(_own_text(l), _own_text(l)): _own_text(v) for l, v in zip(labels, rows[1])}
    if period := next((c for c in rows[0] if c.get("rowspan")), None):
        info["period"] = _own_text(period)
    legend = {}
    for cell in rows[2] if len(rows) > 2 else []:
        name, _, code = _own_text(cell).partition(":")
        if code:
            legend[name.strip()] = code.strip()
    return info, legend


def _cells(row: Tag) -> list[Tag]:
    """Every cell of the row, in order. An unclosed <td> makes the parser nest the cells after it inside it,
    so they are not direct children of the row."""
    return [cell for cell in row.find_all(["td", "th"]) if cell.find_parent("tr") is row]


def _own_text(cell: Tag) -> str:
    """The cell's text without the text of the cells nested inside it (see _cells)."""
    texts = [s.strip() for s in cell.find_all(string=True) if s.find_parent(["td", "th"]) is cell and not isinstance(s, Comment)]
    return _clean(" ".join(text for text in texts if text))


def _cell_texts(head: dict[str, list[Tag]], label: str, count: int) -> list[str]:
    cells = head.get(label, [])[1 : 1 + count]
    texts = [_text(c) for c in cells]
    return texts + [""] * (count - len(texts))


def _own_row(journal: Tag, numbers: list[str], username: str) -> list[Tag] | None:
    """The journal row of this student: the one whose identifier column matches, else the only data row."""
    rows = [
        cells
        for row in journal.find_all("tr")
        if row.find_parent("thead") is None and len(cells := row.find_all(["th", "td"], recursive=False)) >= 3 + len(numbers)
    ]
    own = next((c for c in rows if _clean(c[1].get_text(" ", strip=True)).lower() == username.lower()), None)
    return own or (rows[0] if len(rows) == 1 else None)


def _plan_info(soup: BeautifulSoup) -> dict[str, str] | None:
    """Professor / department / credits row.

    Read it from the table when the page has one. Older pages had unbalanced <!-- comments, so
    the table ended up inside a comment string; then read its cells straight from the text.
    """
    for table in soup.find_all("table"):
        grid = _grid(table)
        if len(grid) >= 2 and "Professor adı" in grid[0] and len(grid[0]) == len(grid[1]):
            return {PLAN_INFO_MAP.get(label, label): value for label, value in zip(grid[0], grid[1])}
    text = soup.find(string=lambda s: s and "Professor adı" in s)
    if text is None:
        return None
    start = text.rindex("<tr", 0, text.index("Professor adı"))
    segment = text[start : text.index("</table>", start)]
    rows = [re.findall(r'list_title1">([^<]*)</td', row) for row in segment.split("</tr>")]
    rows = [[" ".join(cell.split()) for cell in row] for row in rows if row]
    if len(rows) < 2 or len(rows[0]) != len(rows[1]):
        return None
    return {PLAN_INFO_MAP.get(label, label): value for label, value in zip(rows[0], rows[1])}


def _grid(table: Tag) -> list[list[str]]:
    return [
        [cell.get_text(" ", strip=True) for cell in row.find_all(["td", "th"], recursive=False)]
        for row in table.find_all("tr")
    ]


def _grid_records(table: Tag, key_map: dict[str, str]) -> list[dict[str, str]]:
    """Records for a table whose first row is the header (cells are <td>, not <th>)."""
    grid = _grid(table)
    if not grid:
        return []
    headers = [" ".join(label.split()) for label in grid[0]]
    keys = [key_map.get(label) or FIELD_MAP.get(label) or label or f"column_{i}" for i, label in enumerate(headers, 1)]
    return [dict(zip(keys, row)) for row in grid[1:] if len(row) == len(keys)]
