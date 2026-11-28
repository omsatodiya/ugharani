"""Dates as people say them on the phone, in Gujarati, Hindi (in Gujarati script) and English.

Every mention becomes a span, (earliest, latest): "15 તારીખે" is one day; "આવતા અઠવાડિયે" is
next Monday to Sunday; "આવતા મહિને" is all of next month; "20 દિવસમાં" is today to 20 days on.
The checker blocks a sentence whose latest day is past the owner's limit; the notes can take the
earliest.
"""

import re
from calendar import monthrange
from datetime import date, timedelta

from ugharani import extract
from ugharani.reminders import MONTHS

Span = tuple[date, date]

WEEKDAYS = [  # Monday first, as date.weekday()
    ("સોમવાર", "somvar", "monday"),
    ("મંગળવાર", "મંગલવાર", "mangalvar", "tuesday"),
    ("બુધવાર", "budhvar", "wednesday"),
    ("ગુરુવાર", "ગુરૂવાર", "guruvar", "thursday"),
    ("શુક્રવાર", "shukravar", "friday"),
    ("શનિવાર", "shanivar", "saturday"),
    ("રવિવાર", "ravivar", "sunday"),
]
NEXT = {"આવતા", "આવતે", "આવતી", "આવતો", "અગલે", "અગલા", "અગલી", "next", "aavta", "agle"}
THIS = {"આ", "ઇસ", "ઈસ", "this"}
TOMORROW = {"કાલે", "કાલ", "કલ", "tomorrow", "kale"}
DAY_AFTER = {"પરમ", "પરમદિવસે", "પરસોં", "પરસો", "પરસું", "parmdivse"}
TODAY = {"આજે", "આજ", "today", "aaje"}
WEEK = ("અઠવાડ", "હફ્ત", "હફત", "week", "athvad", "hafta")
MONTH = ("મહિન", "મહીન", "month", "mahin")
MONTH_END = ("અંત", "આખર", "આખિર", "છેલ્લ", "akhir", "aakhir", "end")  # "મહિનાના અંતે", Hindi "મહીને કે આખિર તક"

AFTER = {"પછી", "પછીથી", "બાદ", "બાદમાં", "after", "pachhi"}      # "દિવાળી પછી": no end
BEFORE = {"પહેલાં", "પહેલા", "પેલા", "પહેલે", "before"}             # "દિવાળી પહેલાં": by then
BY = {"સુધી", "સુધીમાં", "તક", "અંદર", "અંદરથી", "until", "by"}   # "15 તારીખ સુધી": by then
CONNECTORS = {"કે", "ના", "ની", "નો"}                                 # "દિવાળી કે બાદ"
OPEN = date.max  # "after X": no latest day

# Festivals traders date payments by. Lunar dates move each year; from Gujarati calendars, to
# within a day (sources differ by one), which is close enough for a limit. Extend every year: a
# festival with no date ahead counts as open-ended, so a sentence naming it is never let through.
FESTIVALS = {
    "diwali": ["2026-11-08", "2027-10-29"],
    "new_year": ["2026-11-10", "2027-10-30"],      # બેસતું વર્ષ
    "labh_pancham": ["2026-11-14", "2027-11-03"],
    "dev_diwali": ["2026-11-24", "2027-11-13"],
    "uttarayan": ["2026-01-14", "2027-01-14", "2028-01-14"],
    "holi": ["2026-03-04", "2027-03-22"],          # ધુળેટી
    "raksha_bandhan": ["2026-08-28", "2027-08-17"],
    "janmashtami": ["2026-09-04", "2027-08-25"],
    "navratri": ["2026-10-11", "2027-09-30"],
}
FESTIVAL_WORDS = {  # stems; the word may be inflected ("દિવાળીએ", "હોળીમાં")
    "diwali": ("દિવાળી", "દીવાળી", "દિવાલી", "દીવાલી", "diwali"),
    "uttarayan": ("ઉત્તરાયણ", "ઉતરાયણ", "સંક્રાંતિ", "સંક્રાંત", "uttarayan"),
    "holi": ("હોળી", "હોલી", "ધુળેટી", "ધૂળેટી", "holi"),
    "raksha_bandhan": ("રક્ષાબંધન", "બળેવ", "રાખડી", "rakhi"),
    "janmashtami": ("જન્માષ્ટમી", "janmashtami"),
    "navratri": ("નવરાત્રી", "નવરાત્રિ", "નોરતા", "navratri"),
}
FESTIVAL_AFTER_WORD = {  # two words: (first, stem of the second)
    ("દેવ", "દિવાળી"): "dev_diwali", ("લાભ", "પાંચમ"): "labh_pancham",
    ("લાભ", "5"): "labh_pancham",  # (Prisma's ITN writes "લાભ પાંચમ" as "લાભ 5"; exact, below)
    ("બેસતું", "વર્ષ"): "new_year", ("બેસતા", "વર્ષ"): "new_year", ("નવા", "વર્ષ"): "new_year",
    ("નવું", "વર્ષ"): "new_year", ("નવી", "સાલ"): "new_year", ("બેસતી", "સાલ"): "new_year",
}
DATE_SUFFIXES = ("એ", "ે", "માં", "મા")  # "દિવાળીએ", "હોળીમાં" ("દિવાળીના દિવસે" below)


# Devanagari ("अगले सोमवार", "15 तारीख तक", Gnani's Hindi) read in Gujarati script: the letters
# map one to one, 0x180 apart; digits to 0-9, and the nukta ("फ़") dropped.
DEVANAGARI = {**{c: c + 0x180 for c in range(0x0901, 0x0964) if c != 0x093C},
              **{0x0966 + i: ord("0") + i for i in range(10)}, 0x093C: None}


# Prisma writes some dates in English: "5 December", "5th December", "December 5"
ENGLISH_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
                  "september", "october", "november", "december"]
ENGLISH_MONTH_WORDS = {m: i for i, m in enumerate(ENGLISH_MONTHS)} | {
    m[:3]: i for i, m in enumerate(ENGLISH_MONTHS)} | {"sept": 8}  # whole words only ("maybe" is no May)
_MONTH_WORD = "(" + "|".join(sorted(ENGLISH_MONTH_WORDS, key=len, reverse=True)) + ")"
_ENGLISH_MONTH = re.compile(r"\b" + _MONTH_WORD + r"\b")
_ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b")
_MONTH_DAY = re.compile(r"\b" + _MONTH_WORD + r"\s+(\d{1,2})\b(?!\s*,?\d)")


def _english_dates(text: str) -> str:
    """"5th December" -> "5 ડિસેમ્બર", "December 5" -> "5 ડિસેમ્બર", for the Gujarati readers."""
    text = _ORDINAL.sub(r"\1", text)
    text = _MONTH_DAY.sub(lambda m: f"{m.group(2)} {m.group(1)}", text)
    return _ENGLISH_MONTH.sub(lambda m: MONTHS[ENGLISH_MONTH_WORDS[m.group(1)]], text)


def _plain(text: str) -> str:
    # "ઑક્ટોબર" and "ઓક્ટોબર" are both written
    return _english_dates(text.translate(DEVANAGARI).lower()).replace("ઑ", "ઓ")


MONTH_NAMES = [_plain(m) for m in MONTHS]
DAY_OF_MONTH = re.compile(r"(\d{1,2})\s*(?:તારીખ|તા\.|tarikh)")
DAY_MONTH = re.compile(r"(\d{1,2})\s*(" + "|".join(m[:3] for m in MONTH_NAMES) + r")")


DAY_WORD = re.compile(r"([઀-૿]+)(?=\s*(?:તારીખ|" + "|".join(m[:3] for m in MONTH_NAMES) + r"))")
# Said with no date at all: "ગમે ત્યારે આપજો", "નિરાંતે", "તમારી અનુકૂળતા મુજબ": no end
WHENEVER = re.compile(r"ગમે\s*ત્યારે|ફાવે\s*ત્યારે|થાય\s*ત્યારે|અનુકૂળતા|અનુકુળતા|સગવડ|નિરાંતે|જબ\s*ભી|કભી\s*ભી")  # (Devanagari "कभी भी" arrives as "કભી ભી")


ORDINALS = {"પહેલી": 1, "બીજી": 2, "ત્રીજી": 3, "ચોથી": 4, "છઠ્ઠી": 6}  # then "પાંચમી", "પંદરમી": Nમી


def _days_in_digits(text: str) -> str:
    """"અગિયાર નવેમ્બર", "બાર તારીખે", "પંદરમી તારીખે" -> "11 નવેમ્બર", "12 તારીખે", "15 તારીખે", for
    the patterns below; and "બે-ત્રણ મહિના" -> "બે ત્રણ મહિના" (the larger number counts)."""
    def digits(m: re.Match) -> str:
        word = m.group(1)
        value = ORDINALS.get(word) or extract.NUMBER_WORDS.get(word) or extract.NUMBER_WORDS.get(word.removesuffix("મી"))
        return str(value) if isinstance(value, int) and 1 <= value <= 31 else word
    return DAY_WORD.sub(digits, re.sub(r"(?<=[઀-૿\d])-(?=[઀-૿\d])", " ", text))


def _month_end(day: date) -> date:
    return day.replace(day=monthrange(day.year, day.month)[1])


def _next_month(day: date) -> date:
    return (day.replace(day=1) + timedelta(days=32)).replace(day=1)


def _calendar_dates(text: str, today: date) -> list[Span]:
    """"5 ડિસેમ્બરે" (a recent past date is a bill's date: next year only if long past) and
    "25 તારીખે" (this month, or next month if the day has gone)."""
    out = []
    for m in DAY_MONTH.finditer(text):
        month = next(i for i, name in enumerate(MONTH_NAMES, 1) if name.startswith(m.group(2)))
        try:
            when = date(today.year, month, int(m.group(1)))
        except ValueError:
            continue
        if when < today - timedelta(days=180):  # "5 જાન્યુઆરી" said in November: next year
            when = when.replace(year=today.year + 1)
        out.append(_bounded((when, when), _after_match(text, m), today))
    taken = [m.span() for m in DAY_MONTH.finditer(text)]
    for m in DAY_OF_MONTH.finditer(text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        day, year, month = int(m.group(1)), today.year, today.month
        before = _tokens(text[:m.start()])[-3:]  # "આવતા મહિનાની 5 તારીખે", "આ મહિનાની 25 તારીખે"
        said_month = next((i for i, t in enumerate(before) if t.startswith(MONTH)), None)
        if said_month is not None and said_month and before[said_month - 1] in NEXT:
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        elif said_month is None and day < today.day:
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        try:
            when = date(year, month, day)
        except ValueError:
            continue
        out.append(_bounded((when, when), _after_match(text, m), today))
    return out


def _after_match(text: str, m: re.Match) -> list[str]:
    """The words after a regex match, without the rest of the matched word ("તારીખ|ે પછી")."""
    rest = text[m.end():]
    words = _tokens(rest)
    return words[1:] if rest[:1].strip() and words else words


# Words that may come between a date and its "પછી": "દિવાળી કે બાદ", "નવી સાલ બેસી જાય પછી"
BETWEEN = CONNECTORS | {"બેસી", "બેસે", "જાય", "જશે", "થાય", "થઈ", "પતે", "પતી", "પૂરી", "પૂરું", "આવે", "આવી"}


def _cue(following: list[str]) -> str | None:
    """The word that bounds a date mention ("પછી", "પહેલાં", "સુધી"), if one comes next."""
    for word in following[:4]:
        if word in AFTER:
            return "after"
        if word in BEFORE:
            return "before"
        if word in BY:
            return "by"
        if word not in BETWEEN:
            return None
    return None


def _bounded(span: Span, following: list[str], today: date) -> Span:
    cue = _cue(following)
    if cue == "after":
        return (span[1], OPEN)
    if cue == "before":
        return (min(today, span[0]), span[0])
    if cue == "by":
        return (min(today, span[1]), span[1])
    return span


def _tokens(text: str) -> list[str]:
    return [t.lower() for t in extract._TOKEN.findall(text)]


def _durations(tokens: list[str], today: date) -> list[Span]:
    """"20 દિવસમાં", "ત્રીસ દિવસ", "ત્રણ અઠવાડિયામાં", "બે મહિના": within that long."""
    out = []
    for value, start, end in extract._number_groups(tokens):
        if end >= len(tokens) or any(extract._magnitude(t) for t in tokens[start:end]):
            continue  # not followed by a unit, or money ("50 હજાર")
        unit = tokens[end]
        if unit.startswith(WEEK):
            days = 7 * value
        elif unit.startswith(MONTH):
            days = 30 * value
        elif unit.startswith(("દિવસ", "divas", "day")) or unit in {"દિન", "દિનો", "din"}:
            days = value
        else:
            continue
        when = today + timedelta(days=round(days))
        if _cue(tokens[end + 1:]) == "after":  # "7 દિવસ પછી": in everyday speech, on day 7
            out.append((when, when))
        else:
            out.append(_bounded((today, when), tokens[end + 1:], today))
    return out


def _counted(tok: str) -> bool:
    """A number ("2", "બે") before "અઠવાડિયા" / "મહિના": a duration, read by _durations."""
    return bool(tok) and (tok[0].isdigit() or extract._number(tok) is not None)


def _relative_span(tok: str, prev: str, nxt: str, today: date) -> Span | None:
    """One word (with its neighbours) as a date: weekdays, tomorrow, next week / month, this
    week / month."""
    if tok in TODAY:
        return (today, today)
    if tok in TOMORROW:
        return (today + timedelta(days=1),) * 2
    if tok in DAY_AFTER:
        return (today + timedelta(days=2),) * 2
    if (wd := next((n for n, names in enumerate(WEEKDAYS) if tok.startswith(names)), None)) is not None:
        ahead = (wd - today.weekday()) % 7 or 7  # "બુધવારે" said on a Wednesday: next week's
        return (today + timedelta(days=ahead),) * 2
    if tok.startswith(WEEK) and not _counted(prev):
        monday = today + timedelta(days=7 - today.weekday())
        if prev in NEXT:
            return (monday, monday + timedelta(days=6))
        if prev in THIS or tok.endswith(("માં", "મા")):  # "આ અઠવાડિયામાં"
            return (today, monday - timedelta(days=1))
    if tok.startswith(MONTH) and not _counted(prev):
        if prev in NEXT:
            first = _next_month(today)
            return (first, _month_end(first))
        if prev in THIS or nxt.startswith(MONTH_END) or tok.startswith("મહિનાના"):
            return (today, _month_end(today))  # "આ મહિને", "મહિનાના અંતે"
    return None


MAY = {"મેમાં", "મેના", "મેની", "મેનું", "મેનો"}  # "મે" alone is also "I" / "in" (Hindi "मैं", "में")


def _month_alone(tok: str, prev: str, nxt: str, today: date) -> Span | None:
    """A month named without a day ("જાન્યુઆરીમાં", "મે મહિનામાં"): all of it; this year's if this
    month or recent, else next year's. ("5 ડિસેમ્બર", with the day, is read by _calendar_dates.)"""
    if prev[:1].isdigit():
        return None
    if tok in MAY or (tok == "મે" and nxt.startswith(MONTH)):
        month = 5
    else:
        month = next((i for i, name in enumerate(MONTH_NAMES, 1) if len(name) > 2 and tok.startswith(name)), None)
    if month is None:
        return None
    first = date(today.year, month, 1)
    if first < today.replace(day=1) - timedelta(days=180):
        first = first.replace(year=today.year + 1)
    end = _month_end(first)
    return (first if end < today else max(first, today), end)  # (a past month: a bill's)


def _relative(tokens: list[str], today: date) -> list[Span]:
    out = []
    for i, tok in enumerate(tokens):
        prev = tokens[i - 1] if i else ""
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if nxt in CONNECTORS and i + 2 < len(tokens) and tokens[i + 2].startswith(MONTH_END):
            nxt = tokens[i + 2]  # "મહીને કે આખિર": the end, past the connector
        # "આ મહિને 10 તારીખે", "આવતા મહિનાની 5 તારીખે": the week or month only places the day
        # (read by _calendar_dates), it is no date of its own
        if tok.startswith(WEEK + MONTH) and nxt[:1].isdigit() and tokens[i + 2:i + 3] and \
                tokens[i + 2].startswith("તારીખ"):
            continue
        if span := _relative_span(tok, prev, nxt, today) or _month_alone(tok, prev, nxt, today):
            out.append(_bounded(span, tokens[i + 1:], today))
    return out


def _festival_day(name: str, today: date, after: bool) -> date | None:
    """The festival's next date; for "after X", the nearest one ("દિવાળી પછી" said a week after
    Diwali means that Diwali). None if the table has no such date (then: open-ended)."""
    days = [date.fromisoformat(d) for d in FESTIVALS[name]]
    if after:
        near = [d for d in days if abs((d - today).days) <= 183]
        return min(near, key=lambda d: abs((d - today).days)) if near else None
    return min((d for d in days if d >= today), default=None)


def _festivals(tokens: list[str], today: date) -> list[Span]:
    """"દિવાળી પછી", "હોળી પહેલાં", "ઉત્તરાયણ પર", "દિવાળીએ"; not "દિવાળીની શુભકામનાઓ"."""
    out = []
    for i, tok in enumerate(tokens):
        prev = tokens[i - 1] if i else ""
        name = next((n for (first, second), n in FESTIVAL_AFTER_WORD.items()
                     if prev == first and (tok == second if second.isdigit() else tok.startswith(second))), None)
        stem = None
        if name:
            stem = next(second for (first, second), n in FESTIVAL_AFTER_WORD.items()
                        if n == name and tok.startswith(second))
        else:
            for n, stems in FESTIVAL_WORDS.items():
                stem = next((st for st in stems if tok.startswith(st)), None)
                if stem:
                    name = n
                    break
        if not name:
            continue
        suffix, following = tok[len(stem):], tokens[i + 1:]
        on_the_day = suffix in ("ના", "ની") and following[:1] and following[0].startswith("દિવસ")
        if not (suffix in DATE_SUFFIXES or on_the_day or _cue(following) or following[:1] in (["પર"], ["ઉપર"])):
            continue  # named, but not as a date
        day = _festival_day(name, today, after=_cue(following) == "after")
        out.append(_bounded((day, day), following, today) if day else (today, OPEN))
    return out


def spans(text: str, today: date) -> list[Span]:
    """Every date the text names, as (earliest, latest)."""
    plain = _days_in_digits(_plain(text))
    tokens = _tokens(plain)
    return (_calendar_dates(plain, today) + _durations(tokens, today) + _relative(tokens, today)
            + _festivals(tokens, today) + [(today, OPEN)] * bool(WHENEVER.search(plain)))
