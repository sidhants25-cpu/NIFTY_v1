# Python handover (H1-H3) and quick wins (Q1-Q3): spec

Author: Claude, for Sidhant. Written 31 Oct 2026 from `docs/AGENTIC_DESK_DISCUSSION_NOTES.md`
section 2B ("hand repetitive work from agents to Python") and the 30 Oct live paper run.
Status: **PROPOSED, not built.** Build one item at a time, outside trading hours, then run it live
for a few days before the next.

Guiding rule from the notes: move only work that is bookkeeping or pure logic, never judgment, and
never lower the quality of the output. Each item below says what stays with the agent.

Evidence is from `data/desk/board/2026-10-30.jsonl` and `data/logs/paper-20261030-*.log`. Note: the
board's `t` is the **snapshot** time, not the post time; time a call from the log lines.

---

## H1. Python writes the facts in the lead's brief; the lead writes only the judgment

**BUILT 2 Nov**, after the replay test below (see **Replay test of H1-H3**). Built as tested: the
head trader gets only the missing facts (`DESK_FACTS`), not a full DESK_STATE that would repeat
IDEAS, POSITIONS and RECS.

### Problem

The lead's `brief` (`LeadReport.brief`, `desk/agents/schemas.py:184`) is asked to list, every run:
each live idea with its status, backers, challengers and unanswered challenges; ideas that ended;
stale views (`LEAD` prompt, `desk/agents/prompts.py:98-112`). Python already holds every one of these
facts (`Conductor._lead_ideas`, `_ideas_ended`, the `STALE` list built in `conductor.py` ~line 880).
The lead reasons to restate them, and gets some wrong.

### Evidence (30 Oct)

| Count | What |
| --- | --- |
| 69 | lead BRIEF posts, about 470 characters each |
| 62 of 69 | carry an IDEAS line |
| 66 of 69 | mention stale views |
| 31 of 69 | re-announce i1 as dead (it died at 10:20) |
| 33 of 69 | say chain's challenge m314 on i4 is unanswered, though i4 died at 10:50 |
| 70 calls | `LeadReport`, avg about 5,100 reasoning tokens; the lead runs in front of most head-trader requests |

### Design

1. **New Python block `DESK_STATE`** in the head trader's request packet (`conductor.py`, the
   request packet built around line 1185, next to `BRIEF`). Built fresh for every request:
   - `IDEAS_LIVE`: id, thesis, family, status (TRACKED / ARMED / ENTERED), backers (agent + msg id),
     challengers (agent + msg id), unanswered challenges (msg ids). Live ideas only.
   - `IDEAS_ENDED_TODAY`: id, how it ended (DEAD / KILLED / REJECTED / CLOSED) and why, in one short
     line each. No unanswered-challenge list for ended ideas. (Shadow trades were removed on 2 Nov
     2026; with them gone, dead ideas no longer linger in the lead's IDEAS.)
   - `POSITIONS`: open positions (id, idea, lots, net MTM), or `none`; plus positions closed today
     with reason and net P&L.
   - `STALE`: the specialists whose view is stale (the existing list).
   - `PENDING`: manager recs waiting for the head trader (ids), unanswered ASKs older than
     `mesh.chase_after_min` (msg ids, from, to).
2. **Shrink the lead's brief to judgment.** Change `LeadReport.brief` description and the `LEAD`
   prompt: "Python lists ideas, positions, stale views and pending items in DESK_STATE; do not
   repeat them. Your brief: the open splits that matter (both sides, msg ids) and why they matter
   for a decision now." Lower `max_length` from 600 to 400.
3. **Give the lead the same facts as input**, so its plan and splits rest on them: add the
   `POSITIONS` part to the lead packet (it has none today; see H2).
4. The head trader prompt (`HEAD_TRADER`, `prompts.py:263`) and `/desk-round`
   (`claude_commands/`) name DESK_STATE as the source of facts and BRIEF as the lead's judgment.

### What stays with the lead

`desk_plan` (story and items), thread states (SETTLED / UNRESOLVED / ESCALATED), which splits
matter, `escalate`, `chase`.

### Tests

- DESK_STATE lists a TRACKED, an ARMED and an ENTERED idea with backers and challengers; a DEAD
  idea appears only under `IDEAS_ENDED_TODAY`, and its unanswered challenges are not listed.
- A position closed at T2 shows under closed-today with its reason and net, and `POSITIONS` open
  is `none`.
- The lead packet carries `POSITIONS`.
- Prompt/schema snapshot tests updated for the shorter brief.

### How we judge it (a few live days, against 30 Oct)

- Lead `completion` and `reasoning` tokens per call, and wall time per call (from the log).
- Share of briefs that restate an ended idea or a closed position: target near zero.
- Head trader decisions unchanged in kind (no new rejections; same number of passes with a
  reason from today's data).

---

## H2. Python checks the lead's escalations against the facts

**BUILT 2 Nov: design steps 1 and 3, plus settling the manager's threads on a close.** Step 2 (the
escalation drop-check) is **not built**: in the replay a log-only version passed every escalation
and would have dropped none once the lead had the facts.

### Problem

An escalation sends a request to the head trader (`conductor.py:984`, "ESCALATE: ..."). On 30 Oct
7 of the lead's 24 escalations were about facts Python already knew, and at least three became full
head-trader rounds spent on a position that no longer existed.

### Evidence (30 Oct)

| Time | Escalation | Fact Python had |
| --- | --- | --- |
| 10:50 | "i4 marked DEAD while risk still treats it live ... rule whether v7 is closed" | i4 DEAD, v7 status |
| 12:03, 12:04 | split on tightening the i6 runner | i6 closed at T2, 11:58:39 |
| 12:28 | "i7 arm status unclear" | i7's condition states |
| 13:33 | runner from m557 "should re-confirm" | i6 closed |
| 13:52 | "Manager's runner plan (m557) is stale ... an open position rides on" | no open position |
| 14:27 | "Position view is stale: manager's last is 11:51" | no open position |

**Root cause:** the lead's packet (`conductor.py` ~880-915) has no positions. It sees the manager
only through `TAPE`, whose last view (11:51, "runner 23.65 pts from T2") stayed on the tape after
the trade closed, because the manager is only woken while a position is open.

### Design

1. **Give the lead the facts** (shared with H1): `POSITIONS` (open, closed today) in the lead
   packet, and drop the manager's row from the lead's `TAPE` when no position is open (or mark it
   `"closed: <id> <reason> <time>"`).
2. **Check each escalation before it becomes a request** (in `conductor.py` where `rep["escalate"]`
   is posted, line ~940; or in `validator.py` with the other lead checks). Drop it, and log the
   reason to the lead's `DROPPED`, when:
   - every idea id it cites (`i\d+`) has ended (DEAD / KILLED / REJECTED / CLOSED); or
   - it cites a manager message, a position id or a rec while no position is open and no rec is
     pending; or
   - it asks about an idea's arm or trigger state (Python knows it): replace with the fact instead.
3. Judgment escalations (a split between agents on a live idea or an open position) pass unchanged.

### Tests

- An escalation citing only a DEAD idea is dropped, with a DROPPED line; no request is raised.
- An escalation about a runner while `POSITIONS` is empty is dropped.
- An escalation on a split about a live ARMED idea passes and raises a request.
- The lead packet's TAPE has no stale manager row after a position closes.

### How we judge it

- Escalations dropped per day, and a manual read of each drop for a week (none should have
  mattered).
- Head-trader rounds raised by ESCALATE per day.

---

## H3. Python carries the position numbers; the manager writes only the thesis read

**BUILT 2 Nov**, without the "recommended in text but not filed" check, which the replay showed
to be harmful (see **Replay test of H1-H3**).

### Problem

The manager posted 32 messages while i6 was open (11:19 to 11:58), roughly every two minutes.
Almost every one opens by restating `POSITIONS` numbers it is given (net, peak, points to T1, points
to the stop, time left), e.g. m541: "PEAK 1454.0 down to NET_MTM 545.75 with TIME_LEFT_MIN 6.1 and
TO_TARGET_PTS 28.1". `ManagerReply`: 11 calls, avg about 3,900 reasoning tokens, on the
open-position path where speed matters most.

### Design

1. **Python stamps a fixed position line** onto the manager's CLAIM when it is posted
   (`mesh.record` / where the manager's review is posted, `conductor.py` ~1421), e.g.
   `[i6 1 lot | net 545.75 peak 1454.0 | T1 28.1 pts | stop 41.95 pts | 6.1 min left | T1 done: no]`,
   built from the same `POSITIONS` data the manager reads. Readers (head trader, lead, specialists)
   see the numbers next to the manager's words.
2. **Manager prompt** (`TRADE_MANAGER`, `prompts.py:235`): "Python prints each position's numbers
   next to your post; do not restate them. Say whether the thesis is alive and why, citing the
   features that decide it." Lower the manager's rationale `max_length` (600 to 400).
3. Recs (TIGHTEN, BOOK, EXIT, RAISE_TARGET) unchanged.

### What stays with the manager

Health (GREEN / AMBER / RED), the thesis read, the questions to specialists, and every rec.

### Related, found while checking (not part of H3; decide separately)

- The manager's 11:43 "TIGHTEN to PX.EMA9_5M" and 11:45 "BOOK" were written in prose and never
  filed as recs, so they never reached the head trader. Python could tell the manager (via
  `DROPPED`) when its text recommends an action it did not file.
- The card cannot trail a moving line (m549: "EMA9 is not a price level I can tighten to").

### Tests

- A manager CLAIM on the board carries the position line, matching `POSITIONS`.
- Prompt snapshot test for the new instruction.

### How we judge it

- Manager reasoning tokens and wall time per call.
- Time from a manager rec to the head trader's ruling (30 Oct: r1 about 4 min, r2 about 4 min).

---

## Replay test of H1-H3 (2 Nov)

30 Oct replayed twice through the real desk (`data/replay_harness`), every seat on DeepSeek at high
effort, the head trader included: A on the current code, B with H1-H3 in a scratch copy. Stopped
around 11:30 (A) and 12:55 (B), once Sidhant had seen enough. Both entered the same trade at
11:09 (S3 B23000CE/S23200CE, 1 lot).

| | A (current) | B (H1-H3) |
| --- | --- | --- |
| Lead briefs copying the IDEAS table | 26 of 34 | 0 of 41 |
| Briefs with "stale views: none" boilerplate | 29 of 34 | 3 of 41 |
| Median brief | 484 chars | 356 chars |
| Lead seconds per call, median / p90 | 54 / 77 | 37 / 52 |
| Escalations / requests raised by one | 14 / 1 | 10 / 0 |
| Head trader seconds per call (median) | 13.9 | 13.2 |

- H1: the briefs became judgment ("Taking i2 now is off-gate…"); the lead settled an "is it
  armed?" question from the trigger values instead of escalating it (A escalated the same
  question at 10:28); the head trader used DESK_FACTS correctly (10:28, 10:45, 10:50).
- H2: after B's trade closed (11:31) the manager's view read "no open trade: i6 closed…", its
  threads were settled, the lead's next brief said "Book is flat (i6 closed 11:31)", and no
  escalation or late reply about the closed trade followed up to 12:55.
- H3: on the same trade, A's manager re-typed the numbers ("gave back a 459.82 peak to -140.35;
  T1 23100.0 needs 91.4 pts in 38.0 min…"); B's wrote the thesis read with Python's line beside it.
- **The "rec not filed" text check was harmful and is not built.** It read the word EXIT in the
  manager's question to vol ("does the bleed make EXIT the cleaner risk cut?") as an unfiled
  recommendation and told the manager so. Same packet sent 8 times each way: with that note the
  manager filed EXIT 4 of 8 times, without it 0 of 8. B's 11:31 exit came from it. The prompt line
  "an action you want taken must be filed in recs" stays.

Found and fixed in the same build:
- **A trigger reason as of the packet.** An idea's "ARMED" reason reached the head trader after
  the idea had died while the request was being prepared (i4 armed 10:26, request 10:28, the
  strategist's kill landed in between). HEADER.TRIGGER now appends "[since then DEAD: …]".
- **A rec already ruled on raised a second request** (r1 approved at 11:15, "MANAGER r1" request
  at 11:16). The position trigger now drops reasons for recs that are no longer pending.
- **The trade manager timed out at 90 s** (11:20, on the open trade). It gets its own 180 s
  (`DESK_MANAGER_TIMEOUT_S`), like the lead and the risk officer.
- POSITIONS `PEAK` is rounded to 2 decimals (it printed as 459.81894713250165).

Found, not fixed: an idea's history can be out of time order. An agent's change is stamped with
the time its call started, so i4 shows ARMED 10:26 and then DEAD 10:24 (the kill landed after
10:26). IDEAS_ENDED and DESK_FACTS then show the earlier time.

---

## Q1. Round timeline report (measurement; changes nothing in the desk)

### Problem

We cannot show that a speed change kept quality unless we can time each round. Today the timing
has to be rebuilt by hand from three log files, and the board's `t` is the snapshot time, not the
post time (the strategist's i6 post shows 11:09; its reply arrived 11:12:14).

### Design

A script, `scripts/round_timeline.py DATE` (reads only; safe to run any time):

1. Parse `data/logs/paper-<date>-*.log` (all restarts) for: `watches fired`, `woke [...]`,
   every `llm <Schema> chars=... prompt=... completion=... reasoning=...` line (seat, end time,
   tokens), `rejected` / `kept, dropped` lines, `idea iN ARMED`, `request HH:MM (...)` (decision
   time, kind, outcome), `ENTER` / `EXIT` lines, feed disconnects.
2. Join with `data/journal/trades-<date>.jsonl` (fills) and the snapshots
   (`data/desk/snapshots/<date>.jsonl`: spot at each minute).
3. Per request (head-trader round): trigger time, request time, decision time, lag, outcome, the
   seat calls that ran between trigger and decision (seat, end time, tokens), rejections in the
   path, and **spot at trigger vs spot at decision vs spot at fill**.
4. Per seat for the day: calls, median and p90 tokens, rejections, dropped parts.
5. Output: a markdown table to stdout and `data/reports/timeline-<date>.md`; a `--csv` option.
6. Note: a seat call's start time is not logged, only its end. Either estimate (previous wake) or
   add one INFO line at call start in `desk/agents/desk.py` (`llm <Schema> start`), which is a
   one-line logging change, nothing else.

### Baseline

Run it on 29 Oct (replay run5 log) and 30 Oct (live). Hand-built figures for 30 Oct to check
against: 30 requests, request-to-decision median 192 s, max 310 s; i6 from spot over 23000
(11:09:45) to fill (11:19:55) about 10 minutes.

### Tests

A fixture log (a few lines of each kind, two restarts) gives the expected rows.

---

## Q2. Head trader: trim an over-long field instead of rejecting the whole reply

### Problem

Any fault in the head trader's reply rejects it (`desk/agents/validator.py:16`). `_ask` retries once
(`desk/agents/desk.py:55`, `retries=1`), so each rejection adds a whole extra head-trader call to
the decision path, and two in a row become a forced NO_TRADE ("Head trader reply failed
validation.", `conductor.py:1088`).

### Evidence (30 Oct)

| Time | Cause | Result |
| --- | --- | --- |
| 09:26 | number not in packet: `22809` (the brief's CPR bottom 22809.35, rounded) | retried |
| 09:37 | numbers not in packet: `+55`, `+128` | retried |
| 11:07 | failed twice | **forced NO_TRADE** (m421), in the i5/i6 window |
| 11:30 | number not in packet: `34.65` | retried |
| 14:29 | `thesis` over 800, `working_view` over 300, `watch` over 200 characters, a `list_type` error | retried |

### Design

1. **Length:** for `thesis`, `invalidation`, `working_view` and `watch`, cut an over-long string at
   the last sentence end within the limit (or at the limit), and log
   `kept, trimmed: <field> <from>-><to> chars`. No second call.
2. **Numbers stay strict in `thesis` and `invalidation`** (that is where a decision is argued). In
   `working_view` and `watch` (notes for later rounds) redact an unknown number to `?` as D1 does
   for analysts, and log it.
3. Everything else (action, idea id, size, approvals, a `list_type` error in `inval`) still rejects.
4. Tell the head trader in its next packet (`DROPPED`-style line) what was trimmed or redacted.

### Tests

- An 850-character thesis is cut to at most 800 at a sentence end and the decision stands.
- An unknown number in `watch` becomes `?`; one in `thesis` still rejects.
- A bad `idea_id` still rejects.

---

## Q3. Team charter in the shared prompt (BUILT 2 Nov)

### Problem

The shared `RULES` (`desk/agents/prompts.py:3`) says "You are part of an intraday Nifty options
desk" and lists the packet sections, but no prompt says who the teammates are, what each owns or
whom to ask for what. The `to` field of a post (`Note.to`, `desk/agents/schemas.py:48`) lists only
"price, chain, vol, breadth, devil, lead, opus"; the strategist, risk and manager are missing,
though agents do address them (e.g. m17 chain -> strategist, m480 manager -> breadth).

### Design

1. Add a short block to `RULES` (about 10 lines), e.g.:
   ```
   The desk (address by these names):
   - price: trend, VWAP, opening range, ADX, futures basis and OI build-up
   - chain: OI walls, PCR, max pain, expected move
   - vol: VIX, IV, skew, VRP, events; recommends size
   - breadth: constituents, weighted advance and above-VWAP, banks vs rest
   - strategist: turns the reads into conditional trade ideas
   - risk: writes each idea's trade card (stop, targets, max loss), GO or NO_GO
   - devil: argues against the top idea (or for a trade when the desk is flat in a move)
   - manager: open positions; recommends tighten, book, exit
   - lead: keeps the desk plan, settles threads, briefs and escalates to the head trader
   - opus: the head trader; the only one who decides
   Ask the owner of a domain, not the desk at large.
   ```
2. Fix `Note.to`'s description to list every addressable seat; check `validator.py` accepts the
   same list (it must already, since such posts reached the board).

### How we judge it

Wrong-addressee or dropped posts (`kept, dropped: ... recipient`) per day, and the share of
ASKs sent to the owner of the feature they cite. Speed effect expected to be small.

---

## C1. Cleaner inboxes: no repeat OBS from agents, no duplicate watch notice from Python (BUILT 2 Nov: v2 prompt, `post` descriptions, watch notice out of its owner's INBOX with its note in WAKE; not yet run live)

### Problem

An agent's review (`rationale`) is posted as its CLAIM and reaches every other agent through the
TAPE. Agents also post an OBS to the whole desk that mostly restates it. A desk-wide OBS lands in
every agent's INBOX (`desk/board.py:30`), which holds only the last 6 messages (`board.py:28`), so
repeats push out real questions and challenges. An OBS does not wake anyone (only ASK and
CHALLENGE do, `conductor.py:446`), so this costs output and inbox space, not extra calls.

Live 30 Oct: 142 of 184 agent OBS posts were sent to the whole desk in the same call as that
agent's CLAIM.

### Change

**Approved by Sidhant (31 Oct) for the cleaner inboxes.** Build with the revised wording (v2)
below, and re-run the same-packet test on v2 before it goes live.

Tested wording (v1), in `RULES` (`desk/agents/prompts.py:32-35`), after "or an OBS for the desk).":

> Your review (rationale) already reaches every agent through their TAPE, so an OBS that restates
> or summarises it is noise in everyone's INBOX: never post one. Post an OBS only for something
> your review does not say that another agent needs now (a level that just broke, a data problem,
> a warning outside your view). Most calls need no OBS; no post at all is normal.

**Revised wording (v2, to build)**: drops "no post at all is normal", which made some agents skip
useful posts too (see "Side effect" below), and makes replies explicit:

> Your review (rationale) already reaches every agent through their TAPE, so never post an OBS
> that restates or summarises it: it only fills everyone's INBOX. Post an OBS only for something
> your review does not say that another agent needs now (a level that just broke, a data problem,
> a warning outside your view). This limits OBS only. Always ANSWER every ASK or CHALLENGE
> addressed to you (re its id), and SUPPORT or CHALLENGE an IDEA or claim that your features bear
> on, exactly as before.

Also update the `post` field descriptions to match (`AnalystBase.post`, `schemas.py:92`;
`StrategistReply.post`, `schemas.py:276`): "messages to other agents: ANSWER every ASK or
CHALLENGE addressed to you, ASK, SUPPORT, CHALLENGE; OBS only for news your review does not say".

### Side effect seen in the test (why v2)

With v1, agents dropped the repeats as intended, but a few calls also dropped a useful post: an
agreement (SUPPORT) or a reply to a teammate (ANSWER). Same packet, same moment, only the prompt
different:

- Price, packet 2: current prompt both times "SUPPORT m125" plus a repeat OBS; v1 once "SUPPORT
  m125", **once nothing**.
- Vol, packet 8: current prompt "SUPPORT m96" both times (once also "ANSWER m110"); v1 once
  "SUPPORT m96", **once nothing**.
- Strategist, packet 12: current prompt answered m18 and m15; v1 **answered only m15**.

Totals over the same-packet test: ANSWER 17 to 13, SUPPORT 10 to 8, CHALLENGE 7 to 6. Part of
this is run-to-run noise (with the current prompt the same packet was also answered one time and
not the other), but not all of it. Why it matters: an unanswered question stalls a thread and the
lead has to chase it later; a missing SUPPORT makes an idea look less backed than it is, which can
tip the head trader to NO_TRADE.

**v2 tested (31 Oct, same 15 packets, 2 replies each per prompt, strategist on its live 180 s):**

| | Current prompt | v1 | v2 |
| --- | --- | --- | --- |
| OBS to the whole desk | 14 | 1 | 1 |
| Replies with no post at all | 0 of 30 | 7 of 29 | 2 of 30 |
| Replies to an ASK or a CHALLENGE (re one) | 6 | not split out | 5 |
| SUPPORT / CHALLENGE / ANSWER | 11 / 7 / 19 | 8 / 6 / 13 | 22 / 9 / 5 |
| Median call time (s) | 33.6 | | 26.5 |
| Same stance as a current-prompt reply | 14/15 (current vs itself) | | 50/60 |

Reading:
- The repeats stay gone and the empty replies are mostly back (2 of 30, against 7 of 29 on v1).
- Replies to real questions and challenges held: 5 against 6, within noise.
- The ANSWER count fell because agents now label a reply to another agent's OBS "SUPPORT" (agree)
  instead of "ANSWER" (9 such ANSWERs became SUPPORTs). The desk treats any reply with `re` as an
  answer (`board.py:168`), so nothing stalls; and once the repeat OBS are gone there is less to
  reply to.
- Watch on idea threads: an agent's latest SUPPORT or CHALLENGE there counts as backing or
  challenging the idea (`conductor.py:1273`). If replies to questions start arriving as SUPPORT or
  CHALLENGE on an idea thread, the IDEAS backers/challengers could shift. Not seen in this test
  (2 of 2 ASK replies stayed ANSWER), but check on the first live day.
- Stance: 50/60 same, a little below the current prompt's own repeatability (14/15). The 10
  differences are neighbours at LOW conviction (BULL vs NEUTRAL, BEAR vs NEUTRAL, NO vs MIXED),
  never BULL against BEAR. Small sample; watch, not a blocker.

**Verdict: v2 is the wording to build.**

**Check for v2 (done above; repeat if the wording changes):** re-run the same-packet test (`exp/paired.py`, 15 packets x 2 x 2). Pass if OBS to
the whole desk stays near zero and ANSWER / SUPPORT / CHALLENGE counts are within noise of the
current prompt. On the first live day, check that every ASK and CHALLENGE addressed to an agent
got an ANSWER (board: `to` + `re` links).

### Test of v1 (31 Oct, DeepSeek, effort high, no repo change; scripts in the session scratchpad `exp/`)

1. **Two replays of 30 Oct, 09:10 to 10:35** through the real desk (`data/replay_harness`), the
   live morning brief; A current prompt, B with the change. About 82 model calls each.

   | | A (current) | B (change) |
   | --- | --- | --- |
   | Specialist + strategist OBS posts | 35 (28 repeating the same call's CLAIM) | 1 |
   | Messages per specialist INBOX (median) | 6 (full) | 3 |
   | Share of INBOX that is OBS | 49% | 29% (all from Python, see "Python's part" below) |
   | ASK between agents | 3 | 8 |
   | Head-trader decisions | 7, all NO_TRADE | 7, all NO_TRADE |

2. **Same-packet test** (removes run-to-run noise): 15 real packets from A (3 each: price, chain,
   vol, breadth, strategist), each sent twice with the current prompt and twice with the change.

   | | Current | Change |
   | --- | --- | --- |
   | OBS to the whole desk | 17 | 1 |
   | ANSWER / SUPPORT / CHALLENGE | 17 / 10 / 7 | 13 / 8 / 6 |
   | Median post text (chars) | 594 | 306 |
   | Median rationale (chars) | 552 | 530 |
   | Median call time (s) | 29.6 | 28.1 |
   | Same stance as a current-prompt reply | 12/13 (current vs current) | 48/53 |

   Reading: repeats are gone; the review itself and the stance are unchanged (agreement with the
   current prompt equals the current prompt's agreement with itself); per-call time barely moves,
   because most completion tokens are reasoning. A few SUPPORT and ANSWER posts were also skipped
   (some answered questions became SUPPORT or CHALLENGE; a few calls posted nothing). Watch that on
   the first live day: an ASK or CHALLENGE addressed to an agent must still get an ANSWER.
   (Four strategist calls in the same-packet test timed out at the test's 90 s; the live strategist
   has 180 s. Not a prompt effect.)

### Benefit

Cleaner inboxes and smaller prompts for every reader (B's specialist prompts were about 5-13%
smaller), and fewer questions lost to a full inbox (the B1 failure of 29 Oct). Not a large
per-call speed gain on its own.

### Python's part: a watch notice is shown twice to its owner

Once the agents' repeats were gone, the OBS left in the inboxes were all Python's (B: 43 of the
inbox messages across 54 specialist and strategist calls). Two kinds:

| Python post | Who gets it | Useful? | Run B inboxes |
| --- | --- | --- | --- |
| `Watch <x> fired. <note>` (`conductor.py:404`) | only the watch's owner (`to=w.owner` for specialists and strategist) | **No, a duplicate**: the same agent is already told in `DESK.WAKE` ("WATCH ... fired"), the reason it was called | 20 |
| Idea notes (`ideas.py:469`: priced numbers, ARMED, DEAD, card issues), on the idea's thread | every agent (an IDEA thread is desk-wide) | Yes: what agents SUPPORT or CHALLENGE against | 23 |

(Correction to an earlier statement in the session: the watch notices are **not** sent to the
whole desk. The code already addresses them to the owner.)

**Issue:** the watch notice takes one of the owner's 6 INBOX slots to repeat what WAKE already
says, and can push out a real question. Live 30 Oct: 82 watch notices.

**Fix:** keep the post on the board (the head trader's SINCE_YOU_LOOKED, the lead and the log use
it), but leave Python's own watch notices out of the owner's INBOX:
`Board.inbox` (`desk/board.py:154`) skips messages with `f == "python"` whose text starts
`Watch ` when the reader is the addressee. Or, simpler, post the watch notice with a kind the
inbox does not carry (e.g. `NOTE`, not in `DESK_WIDE`). Idea notes stay as they are.

Test: a fired watch appears in the owner's WAKE and not in its INBOX; an idea note still appears
in every inbox; replay B's inbox share of Python messages falls from 29% to about the idea notes
alone.

Expected effect: small (one slot per fired watch), but it finishes the inbox cleanup the prompt
change started.

### Found during the test (not built; next candidate)

- **Lead and risk officer time out at 90 s.** BUILT 2 Nov: both get their own 180 s (`DESK_LEAD_TIMEOUT_S`, `DESK_RISK_TIMEOUT_S`), like the strategist. Live 30 Oct: the lead abstained on timeout 4 times
  (09:27, 10:01, 10:08, 13:58) and the risk officer once (09:56); replay A: risk 3 times, lead
  once. A timeout wastes 90 s and produces nothing; risk sits on the entry path. Options to test:
  their own longer timeout (as D3 did for the strategist), or lower reasoning effort for these
  seats.

---

## Order and constraints

- Build order: Q1 first (measurement), then H1, then H2 (shares the `POSITIONS` addition), then
  H3. Q2 and Q3 are small and independent; slot them in when convenient.
- No code, config or `.env` changes during a trading session. Propose, then build on Sidhant's OK.
- Python computes every number; agents interpret. Nothing here gives an agent a new number to type.
- Run `pytest -q` after each item; replay a past day before running it live.
