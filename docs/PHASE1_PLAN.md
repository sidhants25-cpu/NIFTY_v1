# Phase 1 plan and handoff (draft, 2 Nov 2026)

**Status: a draft list, not an approved spec. Nothing here is built. No desk code has changed.**

## Read this first in the next session

Sidhant's feedback on this list (2 Nov):

> "What you are suggesting are interesting, but with the amount of data you have I think you can do a better job at fixing,
> refining and optimizing the entire desk workflow."

So the list below is a **starting point and is not enough on its own**. It is mostly a list of faults. The next session's job is
to use the data to design a better **whole workflow**, end to end. See "Next session" at the end.

**Where everything is**

| What | Where |
|---|---|
| Nine-day test: findings F30-F48, final report at the end | `docs/REPLAY_TESTS_NOV.md` |
| First 30 Oct review: findings F1-F29, timeline | `docs/SIM_REVIEW_30OCT.md` |
| Redesign proposal (from-scratch mesh), discussion log in section 21 | `docs/MESH_REDESIGN_PROPOSAL.md` |
| Replay harness and scripts (gitignored) | `data/replay_harness/v2/` |
| Each replay: every prompt and reply (`calls.jsonl`), board and ideas (`desk/desk.db`), log, trades | `data/replay_harness/v2/runs/dDD/` (08, 09, 14, 15, 26, 27, 28, 29, 30) |
| Summaries | `runs/final.txt`, `runs/repeat2.txt`, `runs/report_now.txt`, `runs/study_9days.txt`, `runs/vp/` |
| Stored market data for the nine days | `data/replay_harness/session_data/` |
| 125 days of 1-minute Nifty and stock data | `data/replay_harness/v2/runs/vp/hist/` |

The three docs are new and **not yet committed**. The branch is `claude/l6-numbers-length`, HEAD `7ac2f09`, clean otherwise.

Harness: `run_day.py DAY STORE` replays a day through the unchanged `scripts.run_desk`, and the clock runs 1:1 with real time while
any agent call is in flight. A full day takes about 3-4 hours; all nine ran in parallel. Replay calls cost about $1 a day.

Limits to remember: Upstox allows 2,000 calls per 30 minutes. Sending 8 model calls at once failed often; 3 at a time did not.

## What the test showed

Nine days: 5 trades, +₹981, 3,428 agent calls, $9.76, 265 head-trader rounds, 183 ideas, 40 armed. 2 of 15 big moves had a trade
during them.

- **The card decides, and the decision repeats** (F48). The same trade: a card needing 51.2% got ENTER 6 of 8; needing 59.5% got pass
  8 of 8.
- **Agents' direction did not beat "always long"** (F47). 55-56% right at 30 minutes against 59-61%. Good on trend days (65-71%), worse
  than a coin on the others (38-44%).
- **Trading more is not shown to pay.** The 35 armed ideas passed would net -₹8,999 at arming, measured through flawed cards (F36 is
  similar for blind setups).

Limits: nine days, most of them up; synthetic bid/ask; each day starts with no memory of earlier days; the Python-only study is
small per setup.

---

## The draft list

### Part A: wrong numbers

**1. Volatility reads too high near expiry (F30)**
- Issue: on expiry day IV read 32 with VIX at 17, so option sellers looked overpaid. The head trader tried to sell premium because of it.
- Cause: time to expiry is counted in clock hours, including nights and weekends.
- Fix: count trading time.

**2. The "normal move" is too big (F31)**
- Issue: on 30 Oct the desk said a normal 15-minute move was 38 points; the real figure was 24. Too big on all nine days, 1.3 to 2.8 times.
- Cause: it spreads a year's volatility over market minutes, ignoring that part of the movement happens overnight.
- Fix: measure it from how the market has been moving during the day. Stops, targets and alerts are sized from this number.

**3. Trade cards go stale (F41)**
- Issue: on 29 Oct a card needed a 56.6% win rate when written and 94.9% when the idea armed (target 21 points away, stop 116).
- Cause: levels are fixed when the idea is written, then the idea waits for a move, which uses up the distance to the target.
- Fix: set or re-check the levels when the idea arms.

**4. "Probability of profit" means nothing (F21, F33)**
- Issue: about 47% for every trade, and about 60% of passes quote it.
- Cause: it asks whether the trade is in profit at 15:15 if the market has no direction, which is near a coin flip for any trade.
- Fix: remove it. Show three outcomes from real volatility: hit the target, hit the stop, or time runs out (the most common, F32), with
  what each pays.

**5. A target the trade does not use (F37)**
- Issue: on 29 Oct the head trader passed because "the target needs 393 points" against an expected move of 302.
- Cause: an old expiry-profit rule for spreads. The trade is managed by its card.
- Fix: remove it; show only the card's targets.

**6. The trail exits too early (F39)**
- Issue: on 9 Oct a trade closed at +₹336 on a 17-point wiggle; held to 14:18 it was worth +₹3,019 before charges.
- Cause: 40% of the peak profit in rupees, unrelated to how far the market normally moves.
- Fix: base the distance on real market movement.

**7. Futures OI is false near rollover (F34)**
- Issue: on 27 Oct the desk read -41% when all contracts read -6%, and labelled it long unwinding for most of the day.
- Cause: front-month contract only.
- Fix: all contracts, as the morning brief already does.

**8. Ideas lock themselves out (F24, F40)**
- Issue: on 29 Oct every idea from 10:21 on needed futures OI above -0.85. OI stayed below it, and a 265-point trend went untraded. Other
  ideas needed breadth to beat the day's high.
- Cause: agents may only copy numbers from the packet, and day highs and lows are the handy ones. Nobody checks a condition is realistic.
- Fix: triggers should be price levels; OI and breadth stay as things to weigh. Needs the most design thought; options to Sidhant.

**9. Greeks reach nobody (F42, F43)**
- Issue: no agent sees gamma, theta or vega.
- Cause: computed but never added to cards.
- Fix: on each card, rupees per point, rupees per IV point, and the real cost of holding for the time limit. After fix 1: theta misleads
  until then.

### Part B: things getting lost

| # | Issue | Cause | Fix | Finding |
|---|---|---|---|---|
| 10 | Agents read only the first 200 characters of each other's reviews | Reviews cut to save space | Show the whole review | F1 |
| 11 | Told to answer messages they cannot see (274 dropped replies) | Inbox keeps only the last few | Include the text with the request | F5 |
| 12 | A slow reply can kill an idea that just armed | No check that the situation still holds | Apply a reply only if what it saw still holds | F26 |
| 13 | Rounds run on ideas that died during preparation | No re-check before asking | Cancel or re-aim the round | F10 |
| 14 | Opening tripwires never switch on | They wait for an approval the head trader cannot give | Switch them on directly | F3 |
| 15 | New tripwires blocked during a trade | Trade watches use the analyst's limit | Count them separately | F27 |
| 16 | An exit condition moved from 23000 to 23500 by itself | "Biggest call wall" read live | Lock the level when set | F28 |
| 17 | Whole head-trader answer rejected over one rounded number | Stricter check on that seat | Blank the number, keep the decision | F29 |
| 18 | A correct "fell by 237315" gets blanked | Check rejects the size of a negative | Accept it | F23 |
| 19 | Hypotheses thrown away as malformed | Memory shown in one shape, reply needs another | One shape | F6 |
| 20 | An entry blocked over ₹49 logs as "ENTER"; head trader not told | No feedback after the block | Report it and tell the head trader | F38 |
| 21 | Rounds fire because the trend label flipped | Any flip triggers a round | No round unless there is something to decide | F19, F35 |

### Not in this list
Rebuilding the agents, the whiteboard, merging strategist and risk, the trade menu, the tick engine, head-trader orders. See the proposal.
Volume profile: parked by Sidhant (F45).

### How to judge it
Same nine days, old against new: trades entered on the big moves, cards that make sense at arming, P&L. Fixing these may not make the
desk profitable, since the agents' direction did not beat "always long"; it does give a fair test.

---

## Next session: what Sidhant is asking for

Use the data to improve the **entire workflow**, not only list faults. The nine replays hold every prompt, reply, message and decision,
and these questions have not been asked of them yet:

**Which work changes decisions?**
- Which seats' output actually changes the head trader's decision or the idea that gets built? Test by removing a seat's output from a
  saved packet and re-asking (the repeat method in `v2/repeat2.py`).
- What do lead (23% of agent time), risk officer (12%) and devil add? How often does the risk officer change Python's draft card, and did
  it help?
- Which wake reasons lead anywhere? For each kind (watch, level, regime, ask, heartbeat): how many calls, and how many changed a view or
  led to an idea that armed or a trade?

**Where does the time go?**
- A waterfall per decision: market event → noticed → agents woken → idea → armed → card → decision → fill. Which steps cost the most,
  and what could be cut or run in parallel?

**What should agents be fed?**
- Which packet sections do replies actually cite? What can go, and does removing it change decisions (A/B on saved packets)?
- Which analyst reads have predictive value by feature, time of day, day type and conviction? Can the desk tell early what kind of day
  it is (label flips, for instance, tested as of 10:30 or 11:00 and not only at the close)?

**What should it trade?**
- Better cards: with a corrected yardstick, which stop, target, time limit and structure work, in Python alone? More option days can be
  fetched by contract (about 130 calls per expiry).
- Does the agents' choice beat rules? Compare "take every armed idea with corrected cards" against the desk.
- Exits: the trades lasted 9-18 minutes. What exit rules would have held the winners without giving back the losers?

**The result should be** a workflow design, with evidence for each part, that says what each seat does or whether it should exist, what
it reads, when it runs, and how the desk decides. Tested on replay before any live use, built with Sidhant's OK at each step.
