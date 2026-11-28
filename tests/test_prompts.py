"""The recording prompts: our own readers and the scorer must get every expected value from each
prompt's own text (amounts, the date, names, digits), or the scorer would blame Prisma for what
is our reader's gap."""

from datetime import date

import pytest

from ugharani import dates, guard, hearing
from ugharani.lang.gu_prompts import BY_ID, PROMPTS

DAY = date(2026, 11, 28)
DIGIT_WORDS = {"u01", "u02", "u03"}  # said as words; the scorer reads only digits yet (being fixed)


def test_prompts_are_unique_and_varied():
    assert len(BY_ID) == len(PROMPTS) == 50
    assert {p.kind for p in PROMPTS} == {"amount", "date", "name", "mode", "digits", "hindi", "mixed"}


@pytest.mark.parametrize("p", [pytest.param(p, id=p.id, marks=[pytest.mark.xfail(strict=True)]
                                            if p.id in DIGIT_WORDS else []) for p in PROMPTS])
def test_each_prompt_scores_perfectly_on_its_own_text(p):
    assert set(p.amounts) <= guard._numbers(p.text)
    assert p.dated == bool(dates.spans(p.text, DAY))
    clip = hearing.Clip(id=p.id, source="synthetic", speaker="x", text=p.text, lang=p.lang,
                        recorded_on=DAY.isoformat(), prompt_id=p.id)
    got = hearing.score(clip, p.text)
    assert got["failed"] == [], got["failed"]
    for check, has in (("amounts_ok", p.amounts), ("date_ok", p.dated), ("names_ok", p.names),
                       ("digits_ok", p.digits)):
        assert got[check] is (True if has else None), check
