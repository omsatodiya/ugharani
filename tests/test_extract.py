from datetime import date

import pytest

from ugharani.extract import merge, parse

TODAY = date(2026, 10, 26)

# (transcript, kind, buyer, amount, due_days)
CASES = [
    # Prisma output from the smoke test, plus a due date
    ("રમેશભાઈ ને ₹2,40,000 નું માલ આપ્યું, 60 દિવસ", "credit", "રમેશભાઈ", 240000, 60),
    ("રમેશભાઈને ₹2,40,000 નો માલ આપ્યો, સાઠ દિવસ", "credit", "રમેશભાઈ", 240000, 60),
    ("સુરેશભાઈ ને બે લાખ ચાળીસ હજાર નું માલ આપ્યું, બે મહિના", "credit", "સુરેશભાઈ", 240000, 60),
    ("મહેશભાઈ ને ₹૫૦,૦૦૦ નો માલ, આવતા મહિને", "credit", "મહેશભાઈ", 50000, 30),
    # romanised / Hinglish, as typed or spoken
    ("Rameshbhai ne be lakh chaalis hazaar nu maal aapyu, saath divas", "credit", "Rameshbhai", 240000, 60),
    ("Rameshbhai ne 2.4 lakh nu maal aapyu, 60 divas", "credit", "Rameshbhai", 240000, 60),
    ("Kantaben ne 75,000 rupiya nu kapad, ek mahino", "credit", "Kantaben", 75000, 30),
    ("Mahesh ne 1,20,000 nu maal aapyu, 45 din", "credit", "Mahesh", 120000, 45),
    ("Patel sheth ko 3 lakh ka maal diya, dodh mahina", "credit", "Patel Sheth", 300000, 45),
    ("Rameshbhai ne 2 lakh, 60 divas", "credit", "Rameshbhai", 200000, 60),
    # payments received
    ("રમેશભાઈએ ₹50,000 જમા કરાવ્યા", "payment", "રમેશભાઈ", 50000, None),
    ("Rameshbhai e pachaas hazaar aapya", "payment", "Rameshbhai", 50000, None),
    ("Sureshbhai na 1 lakh malya", "payment", "Sureshbhai", 100000, None),
]


@pytest.mark.parametrize("text,kind,buyer,amount,due_days", CASES)
def test_parse(text, kind, buyer, amount, due_days):
    e = parse(text, today=TODAY)
    assert (e.kind, e.buyer, e.amount, e.due_days) == (kind, buyer, amount, due_days)
    assert e.complete


def test_due_date_is_computed_from_today():
    assert parse("Rameshbhai ne 2.4 lakh, 60 divas", today=TODAY).due_date == date(2026, 12, 25)


def test_saath_meaning_with_is_not_a_number():
    e = parse("Rameshbhai saath vaat thai, 2 lakh nu maal aapyu, 30 divas", today=TODAY)
    assert (e.amount, e.due_days) == (200000, 30)


def test_missing_fields_are_reported():
    e = parse("Rameshbhai ne maal aapyu", today=TODAY)
    assert e.missing == ["amount", "due_date"]
    assert not e.complete


def test_follow_up_answer_fills_only_the_missing_field():
    draft = parse("રમેશભાઈ ને ₹2,40,000 નું માલ આપ્યું", today=TODAY)
    filled = merge(draft, parse("60 દિવસ", today=TODAY))
    assert (filled.buyer, filled.amount, filled.due_days, filled.missing) == ("રમેશભાઈ", 240000, 60, [])

    # a later recording is a fix: what it says wins, the rest stays
    fixed = merge(filled, parse("ના, સાઈઠ નહીં, પિસ્તાળીસ દિવસ", today=TODAY))
    assert (fixed.buyer, fixed.amount, fixed.due_days) == ("રમેશભાઈ", 240000, 45)
    fixed = merge(fixed, parse("ના, રકમ સાડા ત્રણ લાખ", today=TODAY))
    assert (fixed.buyer, fixed.amount, fixed.due_days) == ("રમેશભાઈ", 350000, 45)


def test_payment_draft_stays_a_payment_and_needs_no_due_date():
    draft = parse("રમેશભાઈએ પૈસા જમા કરાવ્યા", today=TODAY)
    filled = merge(draft, parse("₹50,000", today=TODAY))
    assert (filled.kind, filled.amount, filled.due_date, filled.missing) == ("payment", 50000, None, [])


def test_ben_with_agent_sign_keeps_the_name():
    e = parse("કાંતાબેને ₹25,000 જમા કરાવ્યા", today=TODAY)
    assert (e.kind, e.buyer, e.amount, e.missing) == ("payment", "કાંતાબેન", 25000, [])


# Real Prisma transcripts from testing, 2026-11-01
@pytest.mark.parametrize("text, amount, days", [
    ("સુરેશભાઈને 2,00,040 હજારનો માલ આપ્યો 60 દિવસની મુદત", 240000, 60),  # half-converted by ITN
    ("દિનેશભાઈને 50 હજારનો માલ", 50000, None),
    ("5 લાખ 50,000 નો માલ", 550000, None),
    ("સવા લાખ, પંદર દિવસ", 125000, 15),
    ("પોણા બે લાખ", 175000, None),
    ("fifty thousand, thirty days", 50000, 30),
])
def test_amounts_and_days_as_prisma_writes_them(text, amount, days):
    e = parse(text, today=TODAY)
    assert (e.amount, e.due_days) == (amount, days)


def test_misheard_three_is_asked_again_not_saved_as_3_days():
    assert parse("થ્રી દિવસ", today=TODAY).due_days is None


def test_every_number_up_to_99_has_a_gujarati_word():
    from ugharani.extract import NUMBER_WORDS
    gujarati = {v for w, v in NUMBER_WORDS.items() if not w.isascii() and isinstance(v, int)}
    assert set(range(1, 100)) <= gujarati


def test_irregular_gujarati_number_words():
    from ugharani.extract import NUMBER_WORDS
    for word, value in {"અગિયાર": 11, "ચૌદ": 14, "ઓગણીસ": 19, "બાવીસ": 22, "અઠ્ઠાવન": 58, "સત્તર": 17,
                        "પંચાવન": 55, "નેવ્યાસી": 89, "નવ્વાણું": 99}.items():
        assert NUMBER_WORDS[word] == value, word
    assert parse("રમેશભાઈને અઠ્ઠાવન હજારનો માલ, ત્રીસ દિવસ", today=date(2026, 11, 4)).amount == 58000


def test_hundreds_written_as_one_word():
    from ugharani import guard
    assert guard._numbers("બાર હજાર પાંચસો રૂપિયાનું બિલ") == {12500}
    assert guard._numbers("નવ્વાણું હજાર નવસો નવ્વાણું") == {99999}
    assert guard._numbers("દસ હજાર બસો") == {10200}
    assert guard._numbers("પાંચ સો પચીસ રૂપિયા") == {525}
    assert guard._numbers("પચાસ હજાર પાંચ તારીખે") == {50000}  # (a day after it isn't added)


def test_a_fraction_before_prismas_round_number_is_of_the_lakh():
    from ugharani import guard
    assert guard._numbers("પોણા 2,00,000 આ અઠવાડિયે") == {175000}  # as Prisma wrote "પોણા બે લાખ"
    assert guard._numbers("સાડા 3,00,000 બાકી") == {350000}
    assert guard._numbers("સવા 1,00,000") == {125000}
    assert guard._numbers("સાડા 7,000") == {7500}
    assert guard._numbers("સાડા 12,500") == {12500}  # (not round: the fraction isn't of it)


def test_hundreds_beside_days_and_durations():
    from ugharani import guard
    assert guard._numbers("નવસો નવ્વાણું રૂપિયા") == {999}  # hundreds at the start, then the rest
    assert guard._numbers("પચાસ હજાર બસો દિવસમાં આપીશ") == {50000, 200}  # (200 days, not ₹50,200)
    assert parse("પચાસ હજાર બસો દિવસમાં આપીશ", TODAY).amount == 50000
    assert guard._numbers("પાંચ સો પંદર તારીખે આપીશ") == {500}  # the 15th, not ₹515


def test_hundreds_word_before_a_magnitude_and_may_as_maybe():
    from ugharani import guard
    assert guard._numbers("બસો હજાર") == {200000}
    assert guard._numbers("નવસો હજાર રૂપિયા") == {900000}
    assert guard._numbers("પચાસ હજાર may be") == {50000}  # ("may" here is "maybe", not a month)
