# Live follow-up calls: design

How a call works today and what Nov 3 adds (interruptions, Hindi and mixed speech).

## Pipeline

```
 phone page (browser)                    server (FastAPI)                         services
 ───────────────────                     ────────────────                         ────────
 mic ─ AudioWorklet ─ 16 kHz PCM16 ──ws──▶ /calls/{id}/live ── 1024-byte frames ──▶ Gnani live STT
                                          │                  ◀── speech_start, transcript ─┘
                                          │  LiveCall (ugharani/live.py)
                                          │    turn-taking, echo, interruptions
                                          │    history ──▶ Gemini (stream) ──▶ sentences ──▶ segments
                                          │                                              │
 speaker ◀ phone-line filter ◀ PCM16 ◀──ws─┤◀── trimmed, 0.4 s held back ◀── Timbre (stream, cached)
          ◀── events: line, duck, unduck, clear, end
```

The browser phone stands in for a phone line: `LiveCall` only sees PCM frames in and out, so a
telephony media stream (Exotel, Twilio) can replace the page without touching the agent.

## Turn-taking

| Situation | What the agent does |
|---|---|
| Call answered | waits up to 1.2 s for the customer's "હેલો", then the opening (bundled clip) |
| Customer finishes a sentence | Gemini streams the reply; "જી." plays from a clip at once, the rest follows in one piece |
| Customer adds more before the reply starts | the reply is restarted with everything they said |
| Reply slow (> 1.6 s) | a filler ("જી,") from a clip |
| Silence 8 s | "હેલો? સાંભળાય છે?", then after another 8 s a polite goodbye |
| Agent says `<END>` | finishes speaking, then hangs up |
| 4 minutes | wraps up politely |

## Interruptions (barge-in), added Nov 3

A person on the phone stops when the other side starts talking over them, unless it is just
"હા" / "હં" (listening noises). The agent should do the same, without being fooled by its own
voice leaking from the phone's speaker into its mic (echo).

Signals: Gnani sends `speech_start` when its VAD hears voice, and a `transcript` when the
utterance ends (after 500 ms of silence). The server knows exactly what audio it has sent and
when the phone will play it (`_speaking_until`), and which text each piece of audio carries.

Decision, in two steps:

1. **`speech_start` while the agent is audible → duck.** The phone lowers her voice to 25 %
   (a person hesitating), so the customer is not talked over at full volume. Nothing is lost:
   the audio keeps playing. If no transcript follows within 2 s, the volume comes back.
2. **`transcript` that started over the agent → decide:**
   - **echo**: the text matches what the agent was saying (character-bigram overlap ≥ 0.5 with
     the agent's lines of the last 15 s) → ignore, unduck
   - **backchannel**: one or two listening words ("હા", "હં", "જી", "ઓકે", "बराबर") while she is
     still talking → ignore, unduck
   - **interruption**: anything else → `clear` (the phone drops the agent's unplayed audio), the
     current reply task is cancelled, her line in the history is cut to what was actually played
     (by time, word-aligned) and marked with "…", and the customer's words get a fresh reply.
   - if she had already finished by the time the transcript came, it's a normal turn.

Why not stop on `speech_start` alone: on phones with weak echo cancellation, her own voice
triggers VAD at the start of every sentence and she would stop herself. Ducking costs nothing if
it was echo; stopping is only done on words that are clearly not hers.

Phone side: `duck` / `unduck` ramp the line volume (80 ms); `clear` stops every scheduled
buffer and resets the playback clock.

### Pause at once, then decide (Nov 4)

Ducking alone still sounded like she talked on for 2-3 s over the customer (Gnani's transcript
only comes after they stop). Now the server runs its own speech detector (`ugharani/vad.py`) on
every 20 ms of the customer's audio, so she **pauses** about 0.25 s after they start talking:

- **detector**: loudness, no model (free on Render's CPU). Talking = 10 of the last 12 windows
  above max(-35 dBFS, 3x the background noise, 2x her echo); stopped = 300 ms of quiet. The
  echo level is learned in her first 0.6 s after each silence (and she never pauses then).
- **phone**: `pause` fades her out in 30 ms and keeps her unplayed audio; `resume` goes on from
  the last gap before the word she was cut in (at most 0.4 s back), like a person picking up
  their sentence; `clear` drops it. The server sends nothing new while paused and shifts its
  timeline by the pause's length on resume.
- **decide**, on Gnani's words: her echo, "હા"/"હં", empty, or "હા" answering the question she
  was finishing → `resume`; real words → `clear` and answer. No words at all: resume 0.6 s after
  they stop (a cough), or 2 s if Gnani heard speech. Still talking after 8 s → she stops for them.
- never during the intro (who she is); never in her first 0.6 s (her echo starting).

Silero VAD was the alternative: better at noise vs speech, but it needs onnxruntime and a model
download, and it can't tell her echo from the customer either; the words decide anyway.

Found by the browser check (`fake_voice_server.py` writes `out/fake_mic.wav`, the scripted
customer as sound, for Chrome's fake mic): words begun as the intro ended paused her reply, but
were then taken as "said over the intro" and she resumed. Paused now always means stop for words.

## Staying within the owner's limits (Nov 5)

The owner's rules are settings (`followup.DEFAULTS`): a date for the whole payment at most
`promise_days` (7) ahead; part payments only if the last part comes within `split_days` (15).
The prompt states them as dates ("up to 12 નવેમ્બર"), not as rules Gemini has to work out.

A prompt can still slip, so `ugharani/guard.py` checks every sentence **in code** before it is
synthesised. It is never said if it:
- brings up a discount, interest or penalty, or a rate, unless it is handing that topic over
  ("ડિસ્કાઉન્ટ બાબતે શેઠ તમને ફોન કરશે"); also said without the word: a percentage ("2 ટકા",
  but not "સો ટકા", "definitely"), "ઓછું કરી આપીશું", "માફ કરી દઈશું" (not "માફ કરજો", "sorry")
- threatens legal action or stopping supply ("કોર્ટ", "વકીલ", "માલ બંધ", "ઓર્ડર નહીં મળે",
  "બ્લેકલિસ્ટ"): never, handed over or not
- names an amount that is not the balance, an open bill, something the customer said
  ("60 હજાર", "દોઢ લાખ" too) or what is left after it; her own amounts are read in words too
  ("75 હજાર", "એક લાખ દસ હજાર", "સવા લાખ")
- names a date whose latest day is past the 15-day limit, or a date past the 7-day limit for the
  whole amount (only a part payment may run past 7 days)

Dates are read by `ugharani/dates.py` as spans (earliest, latest): "15 તારીખે", "5 ડિસેમ્બરે",
weekdays, "કાલે", "પરમ દિવસે", "આવતા અઠવાડિયે" (next Monday to Sunday), "આવતા મહિને" (all of
next month), "જાન્યુઆરીમાં", "ત્રીસ દિવસમાં", "ત્રણ અઠવાડિયામાં", Hindi "અગલે હફ્તે"; "X પછી"
has no end ("દિવાળી પછી", "15 તારીખ પછી"), except a duration ("7 દિવસ પછી" is day 7); "X
પહેલાં" / "X સુધી" end at X. Festivals (દિવાળી, લાભ પાંચમ, દેવ દિવાળી, ઉત્તરાયણ, હોળી, …) come
from a table of dates for 2026-27 that must be extended each year. A payment on or by a festival
takes its next date; only "X પછી" may mean one just past ("દિવાળી પછી" a week after Diwali). With
no date ahead in the table, the festival counts as open-ended, so it is never let through.

In its place she says "એ બાબતે હું શેઠને વાત કરી દઉં છું, એ તમને ફોન કરશે." (a bundled clip), the
rest of that reply is dropped, and the reason is saved on the call (`calls.flags`) for the owner.

**After the call, a second opinion (Nov 15).** Threats, stopping supply and discounts can be said in
endless ways ("ટ્રેલર રવાના નહીં થાય", "લાયસન્સ રદ", "રાઉન્ડ ઓફ"); the word lists catch the common
ones. Gemini checking each sentence before it is spoken was measured on the free tier: median
2.3 s, 1 in 10 over 7.9 s, so it would have slowed every reply by ~2 s and still timed out half the
time. Instead `guard.audit` sends all her sentences from the call to Gemini in one request, next to
the notes; anything it finds is saved on the call (`calls.audit`, separate from `flags`: it *was*
said) and the owner's app shows it as a to-do with the line, to call and correct.

`scripts/guard_fuzz.py` tests both: Gemini writes rule-breaking and fine sentences (Gujarati, Hindi,
mixed; digits and words), and the misses are saved for a person to read. Results on Nov 15:

| | words, first run | words, after fixes, fresh sentences | after-call check |
|---|---|---|---|
| rule-breaking caught | 158/205 | 179/180 (dates, amounts, interest, rates: all) | 13/15 |
| fine ones blocked | 15/74 (20%) | 0/116 | 0/15 |

Also new in the prompt: the open bills ("which bill?"), statement and bank details promised on
WhatsApp (an owner task in the notes), dues kept private when someone else answers, an honest
answer to "are you a robot?", one try within the limits before handing over, never the same
sentence twice. "એક મિનિટ" / "હોલ્ડ કરો" is handled in code: an instant "હા જી, વાંધો નહીં." and up
to 60 s of silence before "હેલો?". Automatic calls go out only in the call hours (10-1, 4-7:30),
not on Sundays or the owner's festival days; "call now" works any time.

`scripts/agent_chat.py` scenarios (Gemini plays the customer, free): promise, paid, dispute,
hindi, robot, angry, big, long (asks for 25 days / half after a month), statement, hold, wrong
(the son answers), english (mixed, asks a discount). Found and fixed with them: the dues told to
the son, "તમારા વતી" in the robot answer, "the rest after a month" accepted silently.

## Hindi and mixed speech, Nov 3

Customers in Saurashtra answer in Gujarati, Hindi, or a mix with English trade words. Gnani's
live endpoint takes exactly one locale (`gu-IN`); Prisma v3 writes Hindi words in Gujarati
script, which Gemini understands. To verify with real audio:

- a scripted call where the customer speaks Hindi (Timbre, `hi-IN`), checking the transcripts
  and that the agent answers in simple Hindi (written in Gujarati script, read by the Gujarati
  voice)
- if `gu-IN` garbles Hindi, try `indic-auto` and compare on the same audio

## Conversation correctness (Phase 2, Nov 17)

The conversation's Gujarati word lists live in `ugharani/lang/gu.py` now: her fixed lines, the listening noises,
hold and call-back words, the Hindi and Gujarati marker words, and the checker's lists. Another
language will be a sibling file.

**Hold or call back.** "એક મિનિટ", "જરા રાહ જુઓ", "એક સેકન્ડ હં", "ફોન ચાલુ રાખો", "લાઈન પર રહો",
"रुकिए" are a hold: the fixed "હા જી, વાંધો નહીં." and up to 60 s of quiet. "બે મિનિટ પછી ફોન કરો",
"સાંજે ફોન કરજો", "હું સામેથી ફોન કરું", "busy છું", "અત્યારે ડ્રાઇવ કરું છું" are a call-back
(`agent.asks_for_callback`). Before, "બે મિનિટ" made it a hold, and she waited on a line the
customer had left. A call-back now goes to Gemini with a note on that turn: say she'll call
then, or ask once when, then goodbye. The next automatic call is the next day (reason `callback`),
not after `repeat_every_days`. The time they asked for goes into the owner's to-do. A call-back at
a set minute the same day needs a scheduler, so it waits for Phase 6.

**Hindi without false alarms.** Words Gujarati says too no longer count as Hindi: "પર" ("WhatsApp
પર"), "કા"/"કી", "તક", "સાથ", "ઠીક" ("ઠીક છે"), "હમ". Re-checking ~575 generated sentences changed 8
verdicts, all Gujarati sentences with "પર" that the old list had called Hindi.

**Gnani's language.** Each live transcript carries `detected_language_code`, judged from the
text's script. Her next reply follows a `hi-IN` even when the words carry no Hindi markers.
`STT_MULTI_LANGUAGE=1` opens live STT with `indic-auto`: the live endpoint refuses a list like
`gu-IN,hi-IN` ("exactly one locale is required"), though the docs show one. A first look on the 12
cached customer clips (a Timbre voice):
- `indic-auto` gave the same Gujarati as `gu-IN` on all 7 Gujarati lines, and wrote "UTR" where
  `gu-IN` wrote "યુટીઆર".
- Longer Hindi lines came back in Devanagari, marked `hi-IN`.
- Short ones ("हाँ बोलिए", "हाँ ठीक है") came back as Gujarati either way.
- Even `gu-IN` returned one Hindi line in Devanagari, marked `hi-IN`.

It stays off until Phase 3 measures real voices.

**Saying she's automatic.** The owner setting `disclose_ai` is on by default (a switch under
Kavya's rules). On, the intro is "હા નમસ્તે. હું જીનિયસ પોલીપ્લાસ્ટની ઓટોમેટિક આસિસ્ટન્ટ કાવ્યા બોલું
છું."; off, it is the earlier "હું કાવ્યા બોલું છું જીનિયસ પોલીપ્લાસ્ટમાંથી.". Both are bundled clips.
Sent back through Gnani, the disclosed clips transcribe as the same words.

**Notes checked against the call.** `agent.check_notes` checks the notes Gemini writes against
the call:
- The promised date must fall in a span `dates.py` reads from a line of the call, or be today
  when someone said "હમણાં" or "આજે".
- The amount must be one someone said (not a day: "25 તારીખે" is no ₹25), the balance, half of it
  (when half the money was offered, not "અડધા કલાકમાં"), or what is left after a part.
- An open end ("દિવાળી પછી") backs no date: any later day would pass.

Anything else is dropped, since a false promise would hold back the follow-up calls. The owner's
to-do then gets "નોંધ તપાસો: …".

**The conversation suite.** `scripts/agent_chat.py` plays 20 personas against her (Gemini as the
customer) and checks each call in code: rule stops, repeated sentences, a confirmation repeated
after a yes, the reply language, the call ending, and the notes' outcome and checks. Scenario
checks cover account numbers, the owner's to-do, dues kept from a wrong person, no promise that
someone will come to collect, and hold vs call-back. Gemini's free tier limits how many calls fit
in a day:

| Run (Nov 17-18) | Result | Found and fixed |
|---|---|---|
| all 20, first pass | 13/17 pass, 3 cut off by 503s | "હા બોલિએ" counted as Hindi; "જી, ઠીક હૈ." repeated; half the balance stopped though the customer offered half; a second confirmation after a yes |
| the 7 that didn't pass (4 failed, 3 cut off), again | 5/7 | the collect check was too strict; the last two above |
| 3 × 20 | 5/8 pass, then the daily quota (429) | "દિવાળી પછી કઈ તારીખે?" stopped as agreeing to "whenever"; the hand-over line was Gujarati to a Hindi speaker; the suite called a Hindi reply wrong when a Gujarati persona had switched to Hindi |
| all 20 after those fixes and the review fixes (Nov 18) | **20/20 pass** | none |

Exit codes: 0 all pass, 1 a failure, 2 cut off (no failure, but some calls didn't finish).

## Faster replies (Phase 4, Nov 29 - Dec 1)

Before: her first sound came **2.3-2.5 s** after the customer stopped (Nov 3 and the Nov 29
baseline call): Gnani's 500 ms of silence and its transcription (~0.9 s), then Gemini's first
sentence (~1 s, often "જી.", a clip, which played as soon as Gemini wrote it). Her first real
words waited longer still: Timbre's first audio over SSE took ~1.5-2.3 s for a new sentence.

| Change | What it does | Measured |
|---|---|---|
| Timings on every call | Each answered turn saved with the call (`calls.timings`), in ms from the customer stopping: `transcript`, `sound` (her first audio), `llm`, `words` (first real words); and `tts`, a duration: Timbre's own time to first audio for those words. The call log shows the typical and slowest reply; `scripts/latency.py` summarises the last calls | - |
| `commit` to Gnani | When our detector hears them stop (300 ms of quiet) and Gnani has their words open, `{"type": "commit"}` closes the utterance at once; not while her voice plays. `STT_COMMIT=0` turns it off | transcript ~0.75 s after speech ends instead of ~0.9 s (12 sessions). Lowering Gnani's own silence to 300 ms instead split a sentence at a pause |
| "જી." at once | On a transcript that gets a Gemini reply, "જી." or "હા જી." plays from its clip right away; Gemini's own opening acknowledgement is dropped. Once per answer: a reply restarted before it spoke doesn't say it twice. `ACK_AT_ONCE=0` turns it off | her first sound ~0.7 s after they stop |
| Timbre's websocket | One kept-open `wss://.../api/v1/tts` (opened while the phone rings, ~1.3-2 s), one request at a time. Socket down: that sentence goes over SSE at once, and the socket reopens in the background. No `start` within 1.2 s: that sentence goes over SSE, so it waits at most 1.2 s for the websocket. A sentence given up halfway drops the socket instead of reading its tail. `TTS_TRANSPORT=sse` turns it off | first audio 0.41 s against 1.48 s over SSE, 3.2x real time against 1.2x (`scripts/tts_trial.py`, 12 sentences each way) |
| Kept-open HTTP | One `httpx` client each for Gemini and Timbre SSE (`ugharani/clients.py`): no new TLS handshake per turn | - |
| No hold-back for clips | A clip from disk is sent as it is read; the 0.4 s hold-back is only for Timbre's stream | - |
| Gemini's cache | The system prompt is the same all call (per-turn notes go on the customer's turn); the log shows `cachedContentTokenCount` | 0 of ~2,000 prompt tokens cached on `gemini-3.5-flash-lite`: implicit caching doesn't apply at this size. Nothing gained, nothing to change |

Found and fixed along the way, on real calls:
- A line drop mid-reply said the goodbye and then the rest of the reply. The goodbye now cancels it.
- A cut-off reply kept fetching its unsaid sentences, holding Timbre (one request at a time) so
  the next reply waited behind them (~30 s once). They are cancelled with the reply.
- Her "હેલો? સાંભળાય છે?" came back through the speaker as "Hello, સાંભળાય છે?" (Latin letters),
  wasn't known as her echo, was answered, and looped for the rest of the call. Latin-letter
  words are left out of the comparison when at least two other words remain.
- The customer's "UTR હું સાંજે મોકલી દઈશ" merged by Gnani into her echo was dropped as echo (75%
  of it hers). A transcript with 12+ letters in a row she never said is theirs.
- A filler due while she was finishing her sentence was skipped, leaving silence until Gemini
  answered; it now plays 0.8 s after she stops.

**Result** (10 scripted real calls on Dec 1, `scripts/live_call.py`: 4 promise, 3 interrupt with
her voice leaking back at 0.3, 3 Hindi; one ended after its first turn with no answer to time,
so 9 counted, 44 answered turns):

| Stage, from the customer stopping | Median | 90th | Slowest |
|---|---|---|---|
| Gnani's words arrive | 0.61 s | 0.89 s | 1.70 s |
| **Her first sound** | **0.67 s** | **1.49 s** | **1.89 s** |
| Gemini's first sentence | 1.82 s | 2.45 s | 3.46 s |
| Her first real words | 1.47 s | 2.86 s | 4.79 s |

The target (her first sound: median <= 1.5 s, and no turn over 3 s) is met. Her first real words
are slower (slowest 4.79 s) when Gemini is slow; the filler fills that wait. 16 of the 44 turns were said
over her (the interrupt and Hindi scripts talk over her on purpose); those are timed from when
her audio ended, which is when the silence they hear begins. The phone adds its 60 ms jitter
buffer and the network to every number here.

What is still slow is Gemini on the free tier: it was slow to start in 5-15 turns per run of 10
calls, and twice in three days neither model answered within 6 s. The filler covers the wait;
the real words come when Gemini does. A browser call by a person is still to be made, to hear
whether "જી." at once feels right and the gap after it is natural.

## Tests

| Layer | How | Cost |
|---|---|---|
| unit / integration | `tests/test_live.py`: fake STT (scripted `speech_start` / transcripts), fake Timbre, fake Gemini, through the real websocket route | free |
| conversations | `scripts/agent_chat.py [--runs 3]`: 20 personas, Gemini plays the customer, pass/fail checks in code (below) | free (Gemini) |
| browser audio path | `scripts/fake_voice_server.py` + the phone page in Chrome | free |
| real end to end | `scripts/live_call.py <scenario>`: a script is the phone; a 2nd Timbre voice is the customer; `ECHO=0.3` leaks the agent's audio back into the mic like a phone speaker | Gnani credits |
| speed | `scripts/latency.py [--calls 10]`: each stage's median, 90th and slowest over the last calls' saved timings, against the 1.5 s target | free |
| Timbre transports | `scripts/tts_trial.py [--rounds 2]`: first audio and speed, SSE against the websocket, same sentences | Timbre credits |

`live_call.py` scenarios: `promise` (the happy path), `interrupt` (customer cuts in mid-reply
with "already paid", with echo leaking), `hindi` (customer speaks Hindi).

Budget for Nov 3: at most 3 real scripted calls (~20 Timbre requests, 3 short STT sessions).

## What the real calls showed (Nov 3)

Four scripted real calls (one more than budgeted, because the first exposed a bug):

| Call | Found | Fix |
|---|---|---|
| interrupt, echo 0.3 | **Feedback loop**: her filler ("અચ્છા,") leaked into the mic, was heard as the customer, restarted her reply, which played another filler… she never answered. Fillers weren't on the timeline, and the echo check only ran when > 0.4 s of her audio was left. | Fillers go on the timeline; every transcript that started while she was audible (or ≤ 0.2 s after) is checked for echo; no ducking in the first 0.6 s of her talking (that's her echo starting); at most one filler per 4 s. |
| interrupt, echo 0.3 (fixed) | Echo rejected 7 times on real Gnani transcripts (whole sentences, "જી.", "બરાબર", even "UTR" spelled in English). With echo present, Gnani merged her echo and the customer's words into one segment, so it became a normal turn after she finished, not a barge-in. | That fallback is fine; on phones with working echo cancellation the customer's own voice starts the segment. |
| hindi | Gnani (`gu-IN`) writes Hindi phonetically in Gujarati script ("અગલે સોમવાર કો 50,000 ભેજ દૂંગા") and Gemini understands it, but **answered in Gujarati**. A real barge-in fired (`clear`, her line saved as "બરાબર. તો 9 નવેમ્બરે …"). ~1.2 s silence after "બરાબર." while Timbre started a long sentence. | `agent.speaks_hindi` detects Hindi (Devanagari, or Hindi words in Gujarati script) and a note on the customer's latest turn asks for Hindi; the first sentence after the acknowledgement is synthesised alone (Timbre starts short text faster). |
| hindi (fixed) | She answers in Hindi: "ઠીક હૈ, તો અગલે સોમવાર કો ₹50,000 ઓર મહિને કે આખિર તક બાકી કા પેમેન્ટ, બરાબર ને?" One double confirmation. | Prompt: confirm only once; a "હા" said while she is still asking counts. Also: "હા" heard as she finishes a question is its answer, not a listening noise. |

Earlier (Nov 2-3): the phone ran dry mid-word (fixed by holding 0.4 s back per segment and trimming
Timbre's 0.3-1.1 s of padded silence); first audio is 1.3-1.6 s after the transcript, ~2.2-2.6 s
after the customer stops talking.
