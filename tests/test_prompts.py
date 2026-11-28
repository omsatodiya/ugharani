"""The recording prompts: our own readers must get each one's expected values from its text,
or the scorer would blame Gnani for what is our reader's gap."""

from datetime import date

import pytest

from ugharani import dates, guard
from ugharani.lang.gu_prompts import BY_ID, PROMPTS

DAY = date(2026, 11, 28)
READER_GAPS: set[str] = set()  # (none left; 3.4 fixed "હજાર પાંચસો" and Hindi "મહીને કે આખિર")


def test_prompts_are_unique_and_varied():
    assert len(BY_ID) == len(PROMPTS) >= 50
    assert {p.kind for p in PROMPTS} == {"amount", "date", "name", "mode", "digits", "hindi", "mixed"}


@pytest.mark.parametrize("p", [pytest.param(p, id=p.id, marks=[pytest.mark.xfail(strict=True)]
                                            if p.id in READER_GAPS else []) for p in PROMPTS])
def test_our_readers_get_what_each_prompt_says(p):
    assert set(p.amounts) <= guard._numbers(p.text)
    assert p.dated == bool(dates.spans(p.text, DAY))
