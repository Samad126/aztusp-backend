"""Turn dashboard HTML into plain Python structures."""

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from .targets import FIELD_MAP, Section, Target

SKIPPED_INPUT_TYPES = {"submit", "button", "image", "reset", "file"}


def safe_url(url: str, schemes: tuple[str, ...] = ("http", "https")) -> str | None:
    """`url` when its scheme is one of `schemes`, else None. Portal pages are written by teachers, so a link can be
    `javascript:` (also `JavaScript:` or with a tab inside, which browsers ignore); the frontend renders these as hrefs."""
    cleaned = "".join(ch for ch in url if ch >= " " and ch != "\x7f").strip()
    return cleaned if urlparse(cleaned).scheme.lower() in schemes else None


def is_total(row: dict[str, str], label: str) -> bool:
    return next(iter(row.values()), None) == label


SEND_VIEW = re.compile(r"send_view\(\s*['\"]?([^'\")\s]+)")


def parse_table(table: Tag) -> list[dict[str, str]]:
    """Turn an HTML <table> into a list of {column name: cell text} records."""
    thead = table.find("thead")
    # Some pages put <th> straight into <thead> without a <tr>.
    header_row = (thead.find("tr") or thead) if thead else None
    rows = table.select("tbody tr") or [
        row for row in table.find_all("tr") if row.find_parent("thead") is None
    ]
    if header_row is None and rows and rows[0].find("th"):
        header_row, rows = rows[0], rows[1:]

    headers = (
        [cell.get_text(" ", strip=True) for cell in header_row.find_all(["th", "td"], recursive=False)]
        if header_row
        else []
    )
    if not headers:
        # Header cells placed straight in the table (or <tbody>) with no <tr> around them.
        headers = [c.get_text(" ", strip=True) for c in table.find_all(["th", "td"]) if c.find_parent("tr") is None]

    records = []
    for row in rows:
        cells = [cell.get_text(" ", strip=True) for cell in row.find_all(["td", "th"], recursive=False)]
        if not cells:
            continue
        keys = column_keys(headers, len(cells))
        record = dict(zip(keys, cells))
        # A row that opens a detail view with send_view(<id>) gets that id.
        opener = row.find(onclick=SEND_VIEW) or (row if SEND_VIEW.search(row.get("onclick", "")) else None)
        if opener is not None and (match := SEND_VIEW.search(opener.get("onclick", ""))):
            record["id"] = match.group(1)
        records.append(record)
    return records


def column_keys(headers: list[str], width: int) -> list[str]:
    """Use the header names, falling back to column_N for blank or repeated ones."""
    if len(headers) != width:
        return [f"column_{i}" for i in range(1, width + 1)]
    seen: set[str] = set()
    keys = []
    for i, name in enumerate(headers, start=1):
        key = name if name and name not in seen else f"column_{i}"
        seen.add(key)
        keys.append(key)
    return keys


def map_keys(result: dict) -> dict:
    """Rename site labels to the English keys in FIELD_MAP; unknown labels are kept as-is."""

    def rename(row):
        return {FIELD_MAP.get(clean, clean): value for label, value in row.items() if (clean := " ".join(label.split()))}

    result["tables"] = {k: [rename(r) for r in rows] for k, rows in result["tables"].items()}
    result["pairs"] = {k: rename(row) for k, row in result["pairs"].items()}
    result["totals"] = {k: rename(row) if row else row for k, row in result["totals"].items()}
    result["sections"] = {
        k: [{**sec, "rows": [rename(r) for r in sec["rows"]]} for sec in secs]
        for k, secs in result["sections"].items()
    }
    return result


def parse_pairs(table: Tag) -> dict[str, str]:
    """Turn a two-column label/value <table> into {label: value}."""
    pairs = {}
    for row in table.find_all("tr"):
        cells = row.find_all(["td", "th"], recursive=False)
        if len(cells) == 2:
            pairs[cells[0].get_text(" ", strip=True)] = cells[1].get_text(" ", strip=True)
    return pairs


def form_payload(form: Tag) -> dict[str, str]:
    """Collect every named input in the form, including hidden CSRF tokens."""
    payload = {}
    for element in form.find_all("input"):
        name = element.get("name")
        kind = (element.get("type") or "text").lower()
        if not name or kind in SKIPPED_INPUT_TYPES:
            continue
        if kind in {"checkbox", "radio"} and not element.has_attr("checked"):
            continue
        payload[name] = element.get("value", "")
    return payload


def section_blocks(soup: BeautifulSoup, section: Section) -> list[Tag]:
    """The blocks of a section: what `container` matches, narrowed to those that match `requires` too."""
    blocks = soup.select(section.container)
    if section.requires:
        blocks = [block for block in blocks if block.select_one(section.requires)]
    return blocks


def has_target_content(soup: BeautifulSoup, target: Target) -> bool:
    """Whether the page has any element the target looks for (an empty table still counts: it is the student's real data)."""
    selectors = [*target.tables.values(), *target.pairs.values(), *target.fields.values()]
    if not selectors and not target.sections:
        return True
    return any(soup.select_one(selector) for selector in selectors) or any(section_blocks(soup, section) for section in target.sections.values())


def describe_page(soup: BeautifulSoup) -> str:
    """A short, personal-data-free description of a page for the logs: its title, size and whether it is only scripts."""
    title = soup.title.get_text(" ", strip=True)[:80] if soup.title else None
    text = soup.get_text(" ", strip=True)
    return f"title={title!r} chars={len(str(soup))} text_chars={len(text)} forms={len(soup.find_all('form'))}"
