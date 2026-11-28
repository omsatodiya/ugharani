# Hearing Gujarati (Phase 3, Nov 28)

The question: does Prisma, set up exactly as on a call (live websocket, `gu-IN`, ITN, the
call's VAD settings and keyterms), give our readers the right amount, date, name and digits?
Word error rate is reported too, but it is not the target: a wrong word that keeps the amount
does no harm, and Prisma writing "12,500" for "બાર હજાર પાંચસો" counts as wrong words while
being exactly right.

## How it is measured

| Piece | What |
|---|---|
| `ugharani/lang/gu_prompts.py` | 50 lines a dealer might say: amounts, dates, names, payment modes, UTR digits, Hindi, mixed. Made-up names and numbers. |
| `tests/test_prompts.py` | Our own readers must get each prompt's values from its text, so a miss is Prisma's, not ours |
| `/record.html` | Volunteers read the prompts (see README, "Recording page") |
| `scripts/stt_data.py` | `synthetic` (each prompt in 2 Timbre voices), `fleurs` (Google FLEURS `gu_in`), `pull` (the recording page's export), `indicvoices` (gated, needs `HF_TOKEN`) |
| `scripts/stt_eval.py` | Streams each clip through Prisma live at real speed and scores it (`ugharani/hearing.py`); `out/stt_eval/<run>.md` and `.json` |

```
uv run python scripts/stt_data.py synthetic --voices Tarika,Riyaa
uv run python scripts/stt_data.py fleurs --limit 40
uv run python scripts/stt_data.py pull https://<server> --key <DEMO_KEY>
uv run python scripts/stt_eval.py --run NAME [--source recorded] [--keyterms call|none|FILE]
                                  [--language indic-auto] [--substitutions FILE] [--rest]
```

A dropped connection, or a session that hears nothing at all, is tried once more. A run states
its clips and the worst case (clips × 2 sessions with retries), and never opens more than
`--max-sessions` (default 200) in all, retries included: a retry past that is not made and its clip
is reported not run ("session budget used"). Any failure stays with its clip; a clip whose last
attempt failed, or got only Prisma errors, is listed under "Not run", not scored as a miss.

## Results

140 clips: the 50 prompts in two Timbre voices (Tarika, Riyaa) and 40 FLEURS read sentences
(real people, for WER only).

| Run | Amounts | Dates | Names | Digits | WER (synthetic / FLEURS) |
|---|---|---|---|---|---|
| baseline: readers as they were, keyterms = call | 30/34 | 28/36 | 27/32 | 2/2 | 0.32 / 0.47 |
| readers fixed (below) | **36/36** | **39/40** | **36/36** | **5/6** | 0.25 / 0.21 |
| readers fixed, no keyterms (synthetic) | 36/36 | 40/40 | 35/36 | 5/6 | 0.28 / - |
| readers fixed, `indic-auto` (synthetic) | 36/36 | 39/40 | 36/36 | 5/6 | 0.26 / - |

The fixed runs are scored with the final readers and scorer (re-scored from the saved
transcripts after the review fixes, no new sessions). The baseline also lost 20 clips to dropped connections and a session cap that counted retries,
and 19 more came back empty (sessions that went quiet while the network was failing; the same
clips were heard in every later run). Those are now retried; the later runs heard every clip. Its FLEURS WER is from the 22 of 40 clips that came back.

### What the misses were

Apart from the empty sessions, almost every miss was **our reader**, not Prisma. Prisma heard the words; we didn't read them:

| Text (Prisma's, or the prompt's own) | Was read as | Fix |
|---|---|---|
| "બાર હજાર પાંચસો" (prompt text) | 12,000 | hundreds as one word: "પાંચસો", "નવસો", "બસો" |
| "નવ્વાણું હજાર નવસો નવ્વાણું" (prompt text) | 99,000 | the same, plus a number after the hundreds |
| "પોણા 2,00,000" (ITN of "પોણા બે લાખ") | 2,00,000 | a fraction before a round ITN number is of its lakh: 1,75,000 |
| "5 December એ", "5th December" | no date | English month names, ordinals, "December 5" |
| "લાભ 5 પછી" (ITN of "લાભ પાંચમ") | open date from today | "લાભ 5" is the festival |
| "પરસો" | no date | "પરસો", "પરસું" beside "પરસોં" |
| "મહીને કે આખિર તક", "महीने के akhir तक" | no date | the month end past a connector, in Hindi and Latin |

What Prisma itself got wrong, in the 300 prompt clips scored after the fixes (3 runs × 100):
- "કલ" (Hindi "tomorrow") heard as "કર" in one voice, in 2 of 3 runs: no date. Her confirmation
  ("તો કાલે ₹2,00,000, બરાબર ને?") is what catches this on a call.
- The digit "છ" heard as "છે" in one voice in every run: "0039 છે બે" for 003962. Digit strings
  said one by one are the weakest spot (5/6). A UTR is never a promise; the owner checks it.

### Keyterms and language

- **Keyterms**: with the call's terms (business name and payment words) names were 36/36 and
  WER 0.25; without, 35/36 (the business name came back in Latin) and 0.28. Dates were 39/40
  with them and 40/40 without; the one miss is "કલ" heard as "કર", which also happened under
  `indic-auto` and not in every run: run-to-run variation on 100 clips, not an effect of the
  keyterms. A small gain on names
  and WER, then, so calls now send the payment words too (`gu.PAYMENT_TERMS`), as measured. To be
  re-checked on the volunteers' recordings.
- **`indic-auto`**: the same accuracy as `gu-IN`, and it called only 1 of 10 Hindi clips Hindi
  (9 came back as `gu-IN`); no Gujarati clip was called Hindi. It adds nothing over the word
  check from Phase 2, so `STT_MULTI_LANGUAGE` stays off.
- **Substitution map**: not needed. No repeated mishearing showed up that a fixed replacement
  would fix safely ("છે" → "છ" would break every sentence with "છે" in it).

## What this does and doesn't show

The synthetic clips are clean, studio-like Timbre voices: an upper bound. FLEURS gives real
voices, but read Wikipedia sentences with no amounts or dates. The real test is the volunteers'
recordings on phones, with accents, noise and the way people actually say "સાડા ત્રણ લાખ": the
page, export, pull and scorer were checked end to end on Nov 28 (4 clips uploaded through the
API, exported with the owner key, pulled and scored: 4/4). The accuracy target (proposed: 95% on
amounts and dates) is to be agreed once those numbers exist.
