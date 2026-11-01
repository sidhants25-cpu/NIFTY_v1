# Running fix list (first live paper session, 30 Oct 2026)

Found while reviewing the 30 Oct session as head trader. Evidence is from `data/desk/board/2026-10-30.jsonl`,
`data/desk/trader_state/2026-10-30.json`, `data/journal/trades-2026-10-30.jsonl` and
`data/logs/paper-20261030-*.log`. Status: **PROPOSED** (fix designed, waiting for OK), **OPEN** (found,
fix not yet designed) or **DISCUSS** (a trading-behaviour question, not a bug).

Day in one line: one trade (i6, S6 long 23000CE, 1 lot, 11:19 to 11:58, closed at T2 23100) for
+3536.5 net; 31 other rounds NO_TRADE; shadow ideas i1 (-1280.36) and i4 (-1197.07) were passed.

## Fixes

| # | Status | Issue | Evidence | Proposed fix |
|---|---|---|---|---|
| L1 | BUILT (1 Nov; also conductor.py T1 wake text and /desk-round) | **Agents describe T1 as "half booked" on a 1-lot trade.** Python is right (`desk/card.py:244`: 1 lot at T1 = stop to breakeven, nothing booked, runs to T2); only the agents' text is wrong | Risk m437/m438 on i6: "Half booked at T1 23064.37"; manager m551 "T1 done and the rest runs". The journal shows one fill, the whole lot, at T2 | Reword the five places in `desk/agents/prompts.py` (lines 177, 203, 222, 237, 327): "at T1, with 2 or more lots half is booked (rounded up) and the stop moves to breakeven; with 1 lot nothing is booked, the stop moves to breakeven and the lot runs to T2". Text only, no logic change |
| L2 | BUILT (1 Nov). Cause: the morning range was the wrong one, not the restart. The desk started at 09:12 and the feed's pre-open values made 09:12 the first bar, so the range covered about 09:10-09:25 (complete at 09:25); VWAP and the 5-minute indicators took in the same minutes. The 10:19 range (REST candles from 09:15) was right. Fix: `intraday_5m` drops bars before 09:15; replaying 30 Oct ticks now gives 22980.05 / 22919.9 (exchange 22980.35 / 22919.85). No persistence needed | **The opening range changed after the restart.** A finished 09:15–09:30 range should be fixed for the day | Before the 10:19 restart: OR_HIGH 22976.6 / OR_LOW 22924.8. After: 22980.35 / 22919.85. The manager's r1 tightened i6's stop to "OR_HIGH 22980.35" | Find out which bars `ind.opening_range` (`desk/snapshot.py:106`) sees after a restart (backfilled candles vs live ticks). Likely fix: compute the OR once after 09:30 and persist it (board kv or state), so a restart reuses it |
| L3 | BUILT (1 Nov). Cause found: Claude's own watcher script (`watch_desk.py`, session 9883b550) opened status.json every 2 s from about 09:45 and collided with a replace; it stopped reading the file at 10:19. Fix: `atomic_write` retries a locked rename (5 tries, about 0.5 s at most); `write_status` logs and skips a failed write; tests/test_files.py reproduces the real lock | **Desk crashed on a Windows file lock** | `paper-20261030-091253.log` ends at 10:16: `PermissionError: [WinError 5] Access is denied: 'data\\desk\\status.tmp' -> 'data\\desk\\status.json'` in `desk/files.py:14` (`os.replace`), called from `run_desk.py:316` `write_status`. Restarted 10:19 | `os.replace` fails on Windows while another process has the target open (a reader, an editor, antivirus). Retry the replace a few times with a short sleep, and never let a status write kill the desk (log and carry on). Check who reads `status.json` (`scripts.trader status`, `/desk-round`) |
| L4 | CLOSED (1 Nov): a manual restart by Sidhant to lift the strategist's daily idea cap (8), which it had reached with the day still running; settings.yaml now has no daily cap | **Second restart at about 13:50 with no error in the log** | `paper-20261030-101918.log` ends at 13:49:46 on a normal line; `paper-20261030-135023.log` starts 13:50:26 | Ask Sidhant whether it was a manual restart. If not, log unhandled exits (a top-level handler and an exit line) so the next one leaves a trace |
| L5 | OPEN | **Price feed dropped three times on keepalive timeouts** | `feed disconnected: sent 1011 (internal error) keepalive ping timeout` at 11:10:05, 12:34:20, 15:18:30. Feed is `websockets.connect(..., ping_interval=20, ping_timeout=20)` (`desk/upstox/feed.py:96`) | First measure each gap (disconnect to first tick after reconnect) and whether a snapshot went STALE. Then decide: a longer `ping_timeout` (e.g. 30 s) if the gaps are false alarms, or make sure heavy work never blocks the event loop that answers pings |
| L6 | DIAGNOSED (1 Nov), no fix chosen yet. Touches the prompts and the agent workflow, so the fixes are discussed one cause at a time. Full findings in **L6 findings** below | **Agent replies failed format checks** (a rejected head-trader reply is a NO_TRADE round) | Head trader 11:07 (m421 "Head trader reply failed validation", **actually a timeout**) and 14:29 (`TraderDecision`: string_too_long x3, list_type). Lead 13:10 (`LeadReport`: extra_forbidden x4, missing). Devil 13:36 (`DevilsAdvocate`: string_too_long, extra_forbidden) | To be decided per cause (see the list of next steps in L6 findings) |

## Discussion items

| # | Status | Question | Evidence |
|---|---|---|---|
| Q1 | DISCUSS | **Is "no fresh longs" too strict on a short-covering day?** Not a coded rule: agents kept refusing to add or re-enter because futures OI was falling (short covering, not new buyers). The strategist then made it a trigger in i8 (`PX.FUT_OI_CHG_PCT > -0.13`), which never fired | Morning brief predicted COVERING (FII index futures net -238023). Afternoon: STRONG_UP, ADX up to 43.7, spot reached 23110.9; FUT_OI_CHG_PCT fell -0.81 to -1.28 all afternoon; no second trade. C1 (29 Oct) already told agents that covering into a heavy FII short can fuel a breakout. Does it need to be stronger, or was staying out right? |
| Q2 | DISCUSS | **Manager's exit timing under the time limit.** The manager recommended booking at 11:45 (NET_MTM 740.38, peak 1454.0, TIME_LEFT_MIN 4.1); the trade then reached T1 at 11:49 and T2 at 11:58 for +3536.5 net | m548/m549. Was the time-limit pressure pushing for exits too early, or was it reasonable risk control that happened not to matter? |

## L6 findings (agent replies that fail the checks)

Investigated 1 Nov from the 30 Oct board, journal and logs. Written as if D1 ("degrade, don't
reject") did not exist, so every item below is something an agent got wrong. Today D1 repairs or
drops some of these for the analysts (not the head trader); the counts say which.

### How a reply is checked today
- Every agent fills a form (a pydantic schema). The form says which fields exist, their type and
  the longest text allowed. Python then checks every number in the text against the agent's data
  pack, and every message id and feature name it refers to.
- A failed reply is sent back once with the error ("Your previous reply was rejected: ... Fix it").
  That second call costs the same time and money as the first.
- D1 (analysts only): over-long text is cut at the last full sentence inside the limit; extra
  fields that are empty or nested are removed; a faulty optional item (a post, a watch, a
  hypothesis) is dropped; foreign numbers are replaced with "?". If even one error in a reply
  cannot be repaired, the whole reply is rejected, including the parts that could have been repaired.
- The head trader gets no repair: any error means a retry.

### The causes, with 30 Oct counts

**1. Numbers that are not in the data pack (about 50).**
- Rounded copies: "22809" for CPR_BC 22809.35, "23107" for 23107.3, "1.3" for 1.32. In 34 of 46
  numbers checked, the number was within rounding of a real value.
- Numbers the agent worked out itself: point differences ("+55", "+128"), distances ("428",
  "-68"), percentages, sums ("1524.1"), large OI totals ("461955", "626340").
- Head trader rejections from this: 09:26 ['22809'], 09:37 ['+55', '+128'], 11:30 ['34.65'].
- Analysts: 30 numbers replaced with "?" and 17 posts or hypotheses dropped.
- Checked and ruled out: a range written as "23088-23107" is NOT a problem. The checker reads
  the second number as -23107 but compares its size without the sign, so it passes.

**2. Text over its length limit.**
- Limits: thesis 800, working_view 300, watch 200 (head trader); devil rationale 600.
- Full rejections: head trader 14:29 (thesis, working_view and watch all too long), devil 13:36.
- It is routine, not rare. Replaying three real head-trader rounds: thesis 1024, 873 and 1404
  against 800 (9% to 75% over); working_view 359 against 300 once. The head trader's accepted
  replies sit right at the limit (thesis up to 799, watch 200), so it may already be squeezing.
- The analysts' cuts are silent (no log line), so the day's count is not known.
- What a cut throws away: only the end of that one field, after the last full sentence that
  fits. The rest of the reply is kept. On the 1404-character thesis, about 600 characters are
  lost; if the key point was at the end, it is gone.

**3. Not following the form (4 full rejections).**
- An extra field nobody asked for: the devil's `"rationale_note": "ok"` (13:36).
- Fields in the wrong place: the lead put threads, brief, escalate and chase inside desk_plan,
  so the real top-level brief was missing (13:10).
- The wrong type: `inval: null` where a list was due (head trader 14:29); a number where text was
  due (a watch threshold); one post too garbled to read.

**4. Pointing at things that do not exist or are not allowed (about 40, all dropped items).**
- Replying to a message id the checker says the agent was not shown: 30 cases, 22 of them the
  strategist answering challenges on its ideas (m81, m103, m198 ...). Often the id was in the
  agent's data (DESK_PLAN, the brief text), but outside the 6 latest inbox messages the checker
  counts as shown.
- A feature name that does not exist: "OCR.PCR_OI" (typo), "TOP_CANDIDATE.cand.today.costs"
  (too deep): 2.
- A post addressed to "python", which is not an agent: 5 (redirected to the desk).
- A watch on a feature that is not in the per-minute snapshot (DAY_CONTEXT breadth): 3 (risk).
- A watch threshold not in the data pack: 3. A watch comparing two things on different scales
  (PX.BASIS_PTS against PX.EMA9_5M): 1.

**5. No reply at all: timeouts (6 whole calls lost).**
- Not a form fault, but it costs the same. Lead x4 (09:27, 10:01, 10:08, 13:58), risk x1 (09:56),
  head trader x1 (11:07). The limit is 90 s.
- The 11:07 head-trader timeout was logged as "Head trader reply failed validation" and the round
  became NO_TRADE. The journal shows the real cause: "transport: The read operation timed out".
- The lead is the slowest and the most expensive seat: on average 5,992 output tokens per call,
  5,128 of them hidden reasoning (the most was 9,786); $0.342 of the day's $1.323.

**Totals.** 6 full rejections (each needed a second call; all passed the second time), 6
timeouts (whole calls lost), and 93 items repaired or dropped inside replies that were kept.

### Tests done on 1 Nov
- **Strict form mode** (the gateway's `json_schema` with `strict: true`, instead of today's
  `json_object` with the form pasted into the prompt):
  - The gateway does enforce the form: no extra fields, no nulls for lists, text stops at the limit.
  - All 11 of the desk's real forms were accepted in strict mode.
  - But 7 of 22 calls were refused ("This response_format type is unavailable now"), so it is not
    reliable on this gateway.
  - Strict mode stops text mid-word at the limit ("...chain/", "PX.FUT_BU"), so it cuts worse
    than D1's sentence cut.
  - One head-trader round (09:35) took 99.9 s and 5,136 reasoning tokens in strict mode against
    24 s and 585 in today's mode (single samples, not conclusive).
- **Speed:** the length limits were set to keep calls quick, but hidden reasoning is most of each
  call (the lead: about 5,100 reasoning tokens against about 900 visible). Shorter visible text
  barely changes call time. Reasoning effort and the size of the data pack matter more.
- Scripts: `scratchpad/strict_test.py` (toy form) and `scratchpad/strict_real.py` (real forms and
  three real head-trader rounds) in the 1 Nov Claude session.

### Next steps (one cause at a time, nothing built yet)
1. **Numbers:** why agents round and compute, and whether the prompt, the data pack or the
   checker should change (for example, give the differences agents keep computing).
2. **Length:** whether the limits are still right now that they are known not to drive speed,
   and what should happen to an over-long head-trader reply.
3. **Form:** the extra or misplaced fields and the nulls (prompt wording, examples, or repair).
4. **References:** what counts as "shown" for message ids (the strategist's answers to
   challenges), and the watch and "python" mistakes.
5. **Timeouts:** the 90 s limit against the lead's reasoning length, and fix the 11:07 label so a
   timeout is not reported as a failed check.

### Cause 1 (numbers): re-read from the logs and fixed (2 Nov, built uncommitted, not yet replayed)

Re-read every faulty number in the three 30 Oct logs against the board text and the snapshots:
43 redacted in 30 analyst replies, 4 in 3 rejected head-trader replies. Not hallucination; the
prompts and the packet invited them:
- **A. Own record as a rounded spot range (17-18):** "my BULL calls at 23088-23107 were wrong",
  every value a MY_RECORD spot with the decimals dropped (23087.5, 23107.3). Asked for by the
  rule "judge your own record from MY_RECORD".
- **B. Distances worked out (12, plus the head trader's +55 / +128):** risk "VWAP 53.1 pts below
  spot (1.35 normal moves)" = PX.SPOT 23008.6 - PX.VWAP 22955.5, / noise 39.43; devil "159.01
  pts of headroom to its STOP".
- **C. Changes worked out (4):** chain "PUT_WALL_1 lost 626340 OI", breadth "RELIANCE subtracts 9.83".
- **D/E. Other rounding (22809 for 22809.35) and a strike Python had not given (23150).**
- Not recoverable: the 17 dropped posts and hypotheses, 3 watches, the head trader's rejected
  texts (only the bad numbers were logged); 34.65 (head trader 11:30) could not be traced.

Built:
1. **Fault log:** every reply that fails a check (rejected, or kept with parts dropped or
   redacted) is kept whole with its packet in `data/desk/faults/<date>.jsonl`
   (`desk.agents.desk.set_fault_log`, set by `run_desk`); `scripts.trader decide` keeps its
   rejected decisions there too.
2. **Rounded copies pass:** a number of 4 or more significant digits within one unit of its last
   digit of a packet value passes (`validator.SHORTENED_MIN_DIGITS`). On 30 Oct this accepts 19 of
   the 47 (all of A and D's 22809) and no worked-out number. With 3 digits the risk officer's own
   1.35 passed against an unrelated value, so 3 was rejected.
3. **Prompt:** name your calls by time, not by spot (RULES, MY_RECORD line).
4. **Changes given:** SINCE_LAST_REVIEW and INBOX refs are `[then, now, change]` for numbers
   (`mesh.then_now`); RULES says to copy the change, never subtract.
5. **Distances given:** the Trade Card carries `spot`, `stop_pts`, `stop_moves`, `t1_pts`,
   `t2_pts` (`card._distances`); the risk officer, devil and head-trader prompts point to them and
   to LEVELS.

Still open: what happens to a number that still fails (step 6), decided from the fault log after
a replay of 30 Oct. Note: `_repair` trims over-long text for every seat, the head trader
included (since 29 Oct), not only D1; this belongs to cause 2.

### Cause 2 (length): no reply is rejected or cut for length (2 Nov, built uncommitted)

Sidhant's call: the length guidance stays in the prompts as it is, but Python accepts whatever
length comes. Free-text fields keep their `maxLength` in the schema the agents see (byte-identical
to before, via `schemas._text`), but pydantic no longer enforces it; `_repair`'s trimming
(`_trim`, in place since 29 Oct for every seat, the head trader and `scripts.trader decide`
included) is removed. On 30 Oct at least 9 of 31 head-trader watches had been cut mid-sentence.
Unchanged: id lengths (12), the item counts (posts, watches, ...), and the TAPE's first-sentence
`view` of a review (a separate question: other seats see about a third of each review).
