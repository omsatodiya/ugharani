"""Spoken dates as spans (earliest, latest). Today is Wednesday 4 November 2026."""

from datetime import date

import pytest

from ugharani import dates

TODAY = date(2026, 11, 4)
D = lambda m, d, y=2026: date(y, m, d)  # noqa: E731


@pytest.mark.parametrize("text, want", [
    ("15 તારીખે આપીશ", [(D(11, 15), D(11, 15))]),
    ("3 તારીખે", [(D(12, 3), D(12, 3))]),                       # the 3rd has gone: next month's
    ("5 ડિસેમ્બરે", [(D(12, 5), D(12, 5))]),
    ("10 ઑક્ટોબરનું બિલ", [(D(10, 10), D(10, 10))]),            # a recent past date: a bill's
    ("5 જાન્યુઆરીએ", [(D(1, 5, 2027), D(1, 5, 2027))]),
    ("કાલે મોકલી દઈશ", [(D(11, 5), D(11, 5))]),
    ("પરમ દિવસે", [(D(11, 6), D(11, 6))]),
    ("આજે સાંજે", [(TODAY, TODAY)]),
    ("શુક્રવારે", [(D(11, 6), D(11, 6))]),
    ("આવતા સોમવારે", [(D(11, 9), D(11, 9))]),
    ("બુધવારે", [(D(11, 11), D(11, 11))]),                       # said on a Wednesday: next week's
    ("અગલે સોમવાર કો", [(D(11, 9), D(11, 9))]),
    ("આવતા અઠવાડિયે", [(D(11, 9), D(11, 15))]),
    ("આ અઠવાડિયામાં", [(TODAY, D(11, 8))]),
    ("અગલે હફ્તે", [(D(11, 9), D(11, 15))]),
    ("આવતા મહિને", [(D(12, 1), D(12, 31))]),
    ("મહિનાના અંતે", [(TODAY, D(11, 30))]),
    ("20 દિવસમાં", [(TODAY, D(11, 24))]),
    ("ત્રીસ દિવસમાં", [(TODAY, D(12, 4))]),
    ("ત્રણ અઠવાડિયામાં", [(TODAY, D(11, 25))]),
    ("બે મહિનામાં", [(TODAY, D(1, 3, 2027))]),
    ("એક મહિના પછી", [(D(12, 4), D(12, 4))]),                    # "after a month": on that day
    ("સાત દિવસ પછી", [(D(11, 11), D(11, 11))]),
    ("જાન્યુઆરીમાં", [(D(1, 1, 2027), D(1, 31, 2027))]),
    ("નવેમ્બરમાં", [(TODAY, D(11, 30))]),
    ("ઑક્ટોબરનું બિલ", [(D(10, 1), D(10, 31))]),
    # bounded by the word after: after (no end), before, by
    ("15 તારીખ પછી", [(D(11, 15), dates.OPEN)]),
    ("15 તારીખે પછી", [(D(11, 15), dates.OPEN)]),
    ("20 તારીખ સુધીમાં", [(TODAY, D(11, 20))]),
    ("આવતા અઠવાડિયા પછી", [(D(11, 15), dates.OPEN)]),
    # festivals (Diwali 2026: 8 November)
    ("દિવાળી પછી", [(D(11, 8), dates.OPEN)]),
    ("દિવાળી કે બાદ", [(D(11, 8), dates.OPEN)]),
    ("દિવાળી પહેલાં", [(TODAY, D(11, 8))]),
    ("દિવાળીએ", [(D(11, 8), D(11, 8))]),
    ("દિવાળીના દિવસે", [(D(11, 8), D(11, 8))]),
    ("લાભ પાંચમ પછી", [(D(11, 14), dates.OPEN)]),
    ("દેવ દિવાળી સુધી", [(TODAY, D(11, 24))]),
    ("ઉત્તરાયણ પર", [(D(1, 14, 2027), D(1, 14, 2027))]),
    ("હોળી પહેલાં", [(TODAY, D(3, 22, 2027))]),
    ("દિવાળીની શુભકામનાઓ", []),
    # found in review (#2)
    ("બે-ત્રણ મહિના પછી", [(D(2, 2, 2027), D(2, 2, 2027))]),         # a range: the larger
    ("પંદરમી તારીખ પછી", [(D(11, 15), dates.OPEN)]),
    ("પહેલી તારીખે", [(D(12, 1), D(12, 1))]),
    ("મે મહિનામાં", [(D(5, 1, 2027), D(5, 31, 2027))]),
    ("મેમાં", [(D(5, 1, 2027), D(5, 31, 2027))]),
    ("મેં કીધું ને", []),                                             # "I said", not May
    ("10 નવેમ્બરે ₹70,000 અને 25 તારીખે", [(D(11, 10), D(11, 10)), (D(11, 25), D(11, 25))]),
    ("આ મહિને 10 તારીખે", [(D(11, 10), D(11, 10))]),
    ("આવતા મહિનાની 5 તારીખે", [(D(12, 5), D(12, 5))]),
    ("બીસ દિન બાદ", [(D(11, 24), D(11, 24))]),
    ("દો હફ્તે મેં", [(TODAY, D(11, 18))]),
    # in words, and with no date at all
    ("અગિયાર નવેમ્બરે", [(D(11, 11), D(11, 11))]),
    ("બાર તારીખે", [(D(11, 12), D(11, 12))]),
    ("પચીસ તારીખ સુધીમાં", [(TODAY, D(11, 25))]),
    ("નવી સાલ બેસી જાય પછી", [(D(11, 10), dates.OPEN)]),
    ("ગમે ત્યારે આપજો", [(TODAY, dates.OPEN)]),
    ("તમારી અનુકૂળતા મુજબ", [(TODAY, dates.OPEN)]),                                   # named, not as a date
    ("50 હજાર મોકલીશ", []),                                      # money, not a date
    ("હા જી, એક વાત કહું?", []),
])
def test_spans(text, want):
    assert dates.spans(text, TODAY) == want


def test_a_festival_with_no_known_date_ahead_is_open_ended():
    assert dates.spans("દિવાળી પછી", date(2029, 11, 1)) == [(date(2029, 11, 1), dates.OPEN)]


def test_a_festival_on_its_day_must_be_ahead():
    """Diwali 2027 is the last in the table: "on Diwali" said after it is open-ended, not that past day."""
    later = date(2027, 11, 15)
    assert dates.spans("દિવાળીએ પેમેન્ટ આપી દેજો.", later) == [(later, dates.OPEN)]
    assert dates.spans("દિવાળી પછી", date(2027, 11, 5)) == [(date(2027, 10, 29), dates.OPEN)]  # (the recent one)


def test_month_end_in_hindi_past_a_connector():
    from datetime import date as d
    day = d(2026, 11, 28)
    end = [(day, d(2026, 11, 30))]
    assert dates.spans("મહીને કે આખિર તક કર દૂંગા", day) == end
    assert dates.spans("महीने के आखिर तक", day) == end
    assert dates.spans("મહિનાના અંતે", day) == end
    assert dates.spans("महीने के akhir तक कर दूंगा।", day) == end  # (Prisma wrote "akhir" in Latin)


def test_dates_as_prisma_writes_them():
    from datetime import date as d
    day = d(2026, 11, 28)
    fifth = [(d(2026, 12, 5), d(2026, 12, 5))]
    assert dates.spans("5 December એ ચેક જમા થશે.", day) == fifth  # English months, as Prisma writes
    assert dates.spans("5th December એ ચેક", day) == fifth
    assert dates.spans("3rd march", day) == [(d(2027, 3, 3), d(2027, 3, 3))]
    assert dates.spans("લાભ 5 પછી", day) == [(d(2026, 11, 14), dates.OPEN)]  # ITN: "લાભ પાંચમ"
    assert dates.spans("પેમેન્ટ તો પરસો હી", day) == [(d(2026, 11, 30), d(2026, 11, 30))]
    assert dates.spans("may be કાલે", day) == [(d(2026, 11, 29), d(2026, 11, 29))]  # ("may" alone)


def test_english_months_only_as_whole_words():
    from datetime import date as d
    day = d(2026, 11, 28)
    assert dates.spans("maybe 5 દિવસમાં આપીશ", day) == [(day, d(2026, 12, 3))]  # "maybe" is no May
    assert dates.spans("december 5 સુધી", day) == [(day, d(2026, 12, 5))]
    assert dates.spans("લાભ 50 પછી", day) == []  # (only "લાભ 5" is the festival)
