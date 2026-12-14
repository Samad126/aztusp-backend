"""The CSS selectors the scraper uses must compile with the installed soupsieve, and pick the right blocks."""

import re

import pytest
import soupsieve
from bs4 import BeautifulSoup

from app.scraping.client import section_blocks
from app.scraping.targets import TARGETS, Section


def selectors():
    for target in TARGETS:
        for group in (target.tables, target.pairs, target.fields):
            for name, selector in group.items():
                yield pytest.param(selector, id=f"{target.name}.{name}")
        for name, section in target.sections.items():
            for part in (section.container, section.requires, section.title, section.table):
                if part:
                    yield pytest.param(part, id=f"{target.name}.{name}.{part[:20]}")


@pytest.mark.parametrize("selector", list(selectors()))
def test_every_selector_compiles(selector):
    # A soupsieve upgrade that stops accepting one of them must fail here, not on the live portal.
    soupsieve.compile(selector)


HTML = """
<div id=a class="card"><div class="card-body"><h5 class="text-primary">A</h5></div></div>
<div id=b class="card"><div class="card-body"><div><h5 class="text-primary">B</h5></div></div></div>
<div id=c class="card"><h5 class="text-primary">C</h5></div>
<div id=d class="card"><div class="card-body"><h5 class="other">D</h5></div></div>
<div id=e class="card"><div class="card-body"><h5 class="text-primary">E</h5></div><div class="card-body"></div></div>
<div id=g class="card"><div class="wrap"><div id=inner class="card"><div class="card-body"><h5 class="text-primary">G</h5></div></div></div></div>
"""


def test_a_section_keeps_only_blocks_with_the_title_directly_in_the_card_body():
    section = next(s for target in TARGETS for s in target.sections.values() if s.requires)
    soup = BeautifulSoup(HTML, "html.parser")

    assert [block.get("id") for block in section_blocks(soup, section)] == ["a", "e", "inner"]


def test_a_section_without_a_requirement_keeps_every_block():
    soup = BeautifulSoup(HTML, "html.parser")

    assert len(section_blocks(soup, Section(container="div.card", title="h5", table="table"))) == 7


def test_no_selector_uses_a_nested_or_multi_step_has():
    # soupsieve 3 and later reject these; the rewrite in section_blocks replaces the one that used to be here.
    for target in TARGETS:
        for group in (target.tables, target.pairs, target.fields):
            for selector in group.values():
                assert not re.search(r":has\([^)]*[ >+~][^)]*[ >+~]", selector.replace(":-soup-contains", ""))
