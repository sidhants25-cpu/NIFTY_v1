# Agent mesh redesign: full proposal (draft for discussion)

2 Nov 2026. **A proposal, not a decision. Nothing here is built.**

**Read first: the nine-day test (REPLAY_TESTS_NOV.md, final report) changes the order of this proposal.** Fix the numbers the desk decides on (time to expiry, the normal-move yardstick, futures OI, cards at arming, trail, POP and the target rule) and measure before any mesh rebuild. Parts of sections 6, 7 and 8 are corrected there.

**Status and where things are (for picking this up in a new session)**
- Mandate (Sidhant, 2 Nov): after many piecemeal fixes since the first live run on 30 Oct, the desk
  feels fragmented. Simulate 30 Oct with every seat (head trader included) on DeepSeek high, review
  everything the Python and especially the agents do (logic flaws, duplicate work, workflow, packets,
  prompts, replies, schemas, speed), and say how the agent mesh would be designed from scratch. **No
  code changes.**
- Done: the replay to sim 12:17; 29 findings in [SIM_REVIEW_30OCT.md](SIM_REVIEW_30OCT.md); this
  proposal. Replay evidence: `data/replay_harness/run_2026-11-02_30oct_review/` (gitignored; how to
  re-run is in the review doc).
- **The desk is autonomous.** The head trader is an agent: DeepSeek, or Claude (interactive
  /desk-round or headless). Sidhant supervises and is not in the decision loop. Everything here that
  the head trader does, it does in its own reply, with no human to fill gaps.
- Not done: the afternoon replay (12:17-15:20); any building. Both docs are new and not yet committed.
- Next: Sidhant's questions on the redesign, then the decisions in section 20. Record answers in
  section 21.

It comes from a full-day replay of 30 Oct with every seat, the head trader included, on DeepSeek
(high), run on the code as it stands (`7ac2f09`). The 29 findings it answers (F1-F29), with
evidence and a minute-by-minute timeline, are in [SIM_REVIEW_30OCT.md](SIM_REVIEW_30OCT.md). Numbers
quoted from the replay are real. Numbers about the redesign are **estimates** and say so.

Contents
1. Why change
2. The idea in one paragraph
3. Design principles
4. The whiteboard (the shared desk state)
5. The seats: who reads what, who writes what
6. Python's trade menu
7. Honest odds
8. When agents are woken
9. The head trader's round
10. Managing an open trade
11. "Is this still true?": acting on fresh state only
12. Context, memory, the day plan and prompts
13. When things go wrong
14. Speed and cost
15. 30 Oct replayed in the redesign (expected)
16. What stays, what goes
17. How we would build and test it
18. Trade-offs and risks
19. Findings and where each is fixed
20. Open questions

---

## 1. Why change

The replay showed one root problem and four that follow from it.

### 1.1 The root: the desk is a group chat with no shared picture
Each analyst writes a paragraph (about 530 characters on average) and posts it. The other seats
are shown only its first sentence, cut at 200 characters (F1). On the live 30 Oct, 253 reviews
were posted and only 28 were ever replied to, so about 89% reached the rest of the desk only as
that preview. Sometimes the "first sentence" is not even the view: chain's tape entry at 09:30 was
the start of an answer to someone else's question.

Consequences seen in the replay:
- **Everyone redoes the analysis (F2).** The strategist, lead, risk officer, devil and head trader
  each receive the raw market as well, and each writes the same summary again: spot vs VWAP,
  opening range, ADX, PCR, max pain, VRP, breadth. The strategist averaged about 7,000 reasoning
  tokens and 75-120 seconds a call.
- **Agents are asked about things they cannot see (F5).** The strategist was woken seven times to
  "answer objection m37" when m37's text was not in its packet. Each time its answer was thrown
  away.
- **Numbers in prose go stale (F9).** The lead's plan said "spot sits on VWAP inside the opening
  range" after the breakout. The risk officer's text said one win rate and the card another.

### 1.2 Decisions land on a desk that has moved on (F10, F26, F28)
There is no single picture with a time on it. Each seat builds its own at a different moment, and
Python applies whatever comes back.
- 10:05: the head trader was asked about i3, which the strategist killed while the round was being
  prepared.
- 11:33: the strategist's reply, decided at 11:11 when i7 was only tracked, killed i7 two minutes
  after it armed. It was the setup the desk had waited all morning for.
- 11:49: the head trader's exit condition "spot below the biggest call wall" meant 23000 when
  written. When open interest moved, the biggest wall became 23500 and the condition fired falsely.

### 1.3 Noise wakes the desk; the trend does not (F11, F16, F17, F19, F22)
- Between 10:18 and 10:50 the trend label flipped UP / RANGE / DOWN five times. Each flip was a full
  head-trader round, and none had anything to trade.
- In the morning's 30-point chop a tripwire woke someone almost every minute, each wake costing
  20-120 seconds of model time.
- From 11:12 to 11:25, while spot broke 23000 and held, **no analyst was called**. Their tripwires
  were set for the chop (day lows, basis erosion), not for continuation.
- One request had the lead write its brief three times, framed three ways.

### 1.4 The trade maths blocks every trade (F7, F21, F24)
- Every trade card shows "probability of profit" of about 46.5%, for a bull spread, a bear credit
  spread or a put spread alike. It is measured as "in profit at 15:15 if the market has no
  direction", which for any near-the-money trade is a coin flip less costs. It is set against the
  card's "win rate needed", a different kind of number. Every seat, in every round, passed on that
  comparison.
- Ideas are invented from scratch, so most failed their own card (i1 needed 60% wins, i3 66%).
- Conditions were copied from the day's breadth extremes (advancers > 58.94, the day's high), so
  ideas could not arm. It happened live on 30 Oct too (i2, i3, i5).
- Result: 8 ideas in two hours, one trade, entered 21 minutes and about 50 points after the move
  started. It was also a spread capped at 23250 earning about ₹14 per point, where the live desk's
  plain 23000 call earned about ₹32.

### 1.5 Roles are miswired (F3, F4, F8, F12, F25, F27)
- The head trader cannot direct anyone. The live 30 Oct desk issued **zero** orders. In the replay
  the DeepSeek head trader tried to approve watches and give a mandate. Both were lost (no field
  for them), and the opening watches never went live.
- At 11:10 the head trader wrote "the 23000 break is real ... there is no IDEAS row at all". It
  agreed with the move and had no way to act.
- The risk officer often copied Python's draft card, and the lead argued trades instead of briefing.
- Once a trade opened, its own analysts could not set new tripwires.

---

## 2. The idea in one paragraph

**Replace the group chat with one shared whiteboard that Python keeps up to date every minute.
Each agent fills in its own box on it, in a short fixed format, and everyone reads the whole
whiteboard rather than previews of each other's paragraphs. Python lays out the standard trade
setups, priced with honest odds. One trade designer picks and adjusts a setup instead of inventing
one. The head trader reads one page, can give orders and can act on a setup directly. Agents are
woken only when something has clearly changed, and nothing an agent decides is applied if the desk
has moved on since it looked.**

---

## 3. Design principles

1. **One picture, one time stamp.** There is a single desk state per minute. Everything an agent
   reads comes from it, and everything an agent writes says which minute it read.
2. **Structure between agents, prose for colour.** What one agent needs from another travels as
   short typed fields (view, conviction, levels, conditions). A sentence or two of reasoning rides
   along, never cut.
3. **Python does everything that is bookkeeping or arithmetic.** Agents only judge: setups, prices,
   odds, briefs of facts, tripwires on standard levels, position numbers.
4. **Agents choose; they do not invent from scratch.** The designer starts from a priced menu. The
   head trader starts from a designed trade.
5. **Wake on meaning, not on noise.** A change must be clear and must hold before anyone is woken,
   and one event produces one message.
6. **Act only on fresh state.** A reply about something that has since changed is re-asked, not
   applied.
7. **The head trader commands.** Whatever the head trader wants the desk to do can be said in its
   reply.
8. **Degrade, never lose a decision.** A small slip in a reply costs that part, not the decision.
9. **Python does the work, agents do the judgment, and we measure the judgment.** Python takes the
   bookkeeping and arithmetic (laying out and pricing setups, odds, deciding when something really
   changed, the factual brief, freshness checks). The agents keep every question that needs reading
   the market: is this break real or a trap, which setup fits, where is the thesis wrong, how big,
   which structure, hold or exit, enter or pass. The risk is a rule-based system with agents
   rubber-stamping it. The check: compare the agents' choices against "take every armed menu row"
   on the same days. If the agents do not beat it, they are not adding value, and the numbers say so.

---

## 4. The whiteboard (the shared desk state)

Python rebuilds the whiteboard every minute after the snapshot. It is one object with a version
(the minute, e.g. `S1109`). Every agent's packet is a view of it.

| Section | Written by | Contents |
|---|---|---|
| `FACTS` | Python | The minute's market: spot, VWAP, OR, EMAs, ADX, futures, walls (with strikes), PCR, max pain, IV, VIX, breadth. Same features as today. |
| `CHANGES` | Python | What changed since the last minute that matters: levels crossed (confirmed), walls moved, labels changed (confirmed), analysts' "change my mind" conditions now true. |
| `LEVELS` | Python | Every price level around spot (OR, VWAP, walls at frozen strikes, CPR, morning levels) with distance in points and in normal 15-minute moves. Exists today on cards; becomes desk-wide. |
| `READS` | price, chain, vol, breadth | Each analyst's current form (4.1), with its time. |
| `MENU` | Python | The standard setups priced now (section 6). |
| `DESIGN` | trade designer | The live designed trades (at most 2), each with its card and status. |
| `BOOK` | Python | P&L, risk room, open positions with live card state, closed trades. Exists today. |
| `PLAN` | lead | What the desk is watching for today, each item OPEN / SUPPORTED / WEAKENING / DEAD. |
| `HEAD_TRADER` | head trader | Current view, standing orders, last decision. |
| `OPEN_QUESTIONS` | Python | Questions between seats not yet answered, with their text (not just ids). |

### 4.1 The analyst's form
Today each analyst writes an essay with optional posts, hypotheses and watches. In the redesign
each fills in:

```
view:        BULL | BEAR | NEUTRAL      (vol: SELL_PREMIUM | BUY_PREMIUM | NEUTRAL)
conviction:  LOW | MED | HIGH
levels:      up to 3   [feature id, role]   e.g. ["OC.CALL_WALLS.CALL_WALL_1", "support if held"]
flip_if:     up to 2   conditions Python can check, e.g. PX.SPOT < PX.OR_HIGH (2 min)
why:         one or two sentences, numbers copied from the packet
ask:         optional, one question to one seat
answer:      optional, answers to questions addressed to it (by id, text shown to it)
```

Example, price at 11:09:

```
view BULL, conviction MED
levels: [OC.CALL_WALLS.CALL_WALL_1 (23000) "support if held"], [PX.VWAP "the trend's floor"]
flip_if: PX.SPOT < 23000 for 2 min
why: Spot broke and held the 23000 wall with ADX 31 and the EMA stack up; fuel is short covering,
     so I expect a grind, not a surge.
```

Why this helps:
- **Short enough to show whole.** About 300 characters, against today's 530 cut to 200.
- **Typed where others need it.** The designer reads `levels` and `flip_if` directly. Python
  watches `flip_if`, so when an analyst's view has probably flipped the desk knows without waking
  anyone (that replaces most of today's ad hoc tripwires).
- **No posts as a separate channel.** A question is one field and its answer is another. Python
  shows each question with its text to the seat asked, and the answer to the seat that asked
  (fixes F5).

### 4.1.1 Is a short form enough for the other agents? (Sidhant's question, 2 Nov)
The agent still **thinks** as much as it likes; its reasoning tokens are unchanged. The short form
is only **what it hands to others**, like a desk analyst's morning sheet ("BULL above 23000, wrong
below 22975, watching call OI at 23000"). Other seats need the conclusion, the levels and what would
change it, not the whole chain of thought.

Compared with today, the other seats get more, not less:

| | Today | Redesign |
|---|---|---|
| What others see of a review | First sentence, cut at 200 chars (sometimes the wrong sentence) | The whole form, never cut |
| View and conviction | Yes | Yes |
| The levels it cares about | In prose, if they survived the cut | Typed field, feature ids |
| What would change its mind | Not shared (notebook only) | Typed conditions, watched by Python |
| Reasoning | Cut | 1-3 sentences, whole |

When a seat needs depth:
1. **It asks.** The answer comes back whole, with the question's text shown. That worked in the
   replay at 11:47: the manager asked chain whether 23000 had turned to support and got a precise,
   reasoned answer it acted on.
2. **The full reply is kept** on the board for audit and review; it is just not pushed into every
   packet.

The length of `why` is a dial, not a principle. If replays show 1-3 sentences lose something that
matters, it grows. What does not change: it is never cut, and it always travels with the typed fields.

### 4.2 What each seat sees
Every seat sees the same whiteboard, trimmed to what it needs:

| Seat | FACTS | LEVELS | READS | MENU | DESIGN | BOOK | PLAN | HEAD_TRADER | Day context |
|---|---|---|---|---|---|---|---|---|---|
| price | its features + short history | yes | others' (whole) | no | headline | no | yes | view | levels, recap |
| chain | its features + short history | yes | others' | no | headline | no | yes | view | levels, positioning |
| vol | its features + short history | no | others' | no | headline | no | yes | view | scale of VIX moves, events |
| breadth | its features + short history | no | others' | no | headline | no | yes | view | recap |
| designer | all, current only | yes | all | yes | yes | risk room, exposure | yes | view + orders | levels, lean, things to watch |
| devil | all, current only | yes | all | the row | the trade | exposure | yes | view | lean |
| lead | headline facts | no | all | no | yes | headline | yes | view + orders | full |
| manager | all, current only | yes | all | no | the open trade's | full | yes | view | levels |
| head trader | headline facts | yes | all | top rows | yes | full | yes | its own | full |

"Day context" is trimmed per seat (F13). Today every analyst gets about 3,000 characters of
morning context, 65% of its packet, much of it about other domains. Slow-changing parts go first in
every packet so the model's cache can reuse them.

---

## 5. The seats: who reads what, who writes what

Seven model seats, down from nine today (price, chain, vol, breadth, strategist, risk, manager,
devil, lead).

| Seat | Woken when | Writes | Typical size of reply |
|---|---|---|---|
| price, chain, vol, breadth | Opening; a confirmed change in their area; a question to them; heartbeat (20 min); before an entry if their read is old | Their form (4.1) | Small |
| **trade designer** (replaces strategist + risk officer) | Opening; a confirmed change; an analyst's view flips; a head-trader order; a designed trade's conditions near | Up to 2 designed trades (from the menu), kills, a short read | Medium |
| devil | Once, before the head trader is asked to enter | The strongest case against (or for, when the desk is flat in a confirmed move) | Small |
| head trader | Section 9 | Decision + orders | Small |
| trade manager | While a trade is open: entry, a card event (near stop, T1, giveback), an analyst flip, heartbeat (10 min) | Health, recommendations | Small |
| lead | Every 30 min, a confirmed big event (level, regime), a head-trader plan order, the close | The plan and the day's story | Medium |

### 5.1 Analysts
Same four domains. They write the form, read each other whole and answer questions with the
question's text in front of them. They lose the free posts (OBS) that filled inboxes, and their own
tripwires, which are replaced by `flip_if` plus Python's standard ones (section 8).

### 5.2 Trade designer (strategist and risk officer merged)
Today the strategist invents a structure and its conditions, Python checks whether it builds, and
the risk officer then writes its stop and targets, often keeping Python's draft (F8). That is three
steps, two seats and up to three minutes, and the result often failed its own card (F7).

The designer's one job: **turn the analysts' reads into at most two ready trades, starting from
Python's menu.** It reads `READS`, `PLAN`, `HEAD_TRADER` and `MENU`, then for a trade:
- picks a menu row (or two rows, for "either way" plans);
- may adjust it within bounds: the stop to a level an analyst named, the target to the next level,
  the time limit, single option vs spread, the strike by one or two steps;
- gives a size suggestion (ONE / TWO / THREE) and a short why;
- says what it is waiting for if nothing fits ("waiting for an OR break with breadth above 50").

Python re-prices the adjusted trade at once (the card, the odds) and shows the result on the
whiteboard. If the adjustment fails (stop inside noise, loss above the per-lot limit), Python says
why, and the menu row stays available as it was.

Example at 11:09 (illustrative): "Call-wall break up. Take the single 23000 CE rather than the spread: the move
has room to the 23400 wall, and the spread caps at 23250. Stop at 22975 (VWAP), where price says the
trend fails. T1 23070, T2 23130. 45 minutes. ONE lot: covering, not fresh longs."

### 5.3 Devil's advocate
Runs **once per entry decision**, on the exact trade the head trader is about to see. It argues
against it. When the desk is flat in a confirmed move, it argues for the best menu row in the
move's direction (today's CASE FOR, which failed at 11:10 because no idea existed). It does not run
on heartbeats or dead ideas (F10).

### 5.4 Desk lead
Keeps **the plan only**: what the desk watches for today, with status and evidence. Updated every
30 minutes, on a big confirmed event, or on a head-trader order. Python writes the factual brief
for each request: what changed, open questions, who disagrees with whom, what ended. Today that brief
costs a lead call per request, sometimes three (F22), and the lead drifted into arguing trades
(F12). At the close the lead writes the day's lessons, as today.

### 5.5 Trade manager
**Unchanged in role.** It worked in the replay: at 11:47 it asked chain whether 23000 had become
support, got a reasoned answer, and recommended moving the stop there, which the head trader
approved. Two small changes: it reads analysts' forms whole, and its wakes are fewer and clearer (a
"giveback" of ₹48 is not an event worth a call).

### 5.6 Head trader
Section 9.

---

## 6. Python's trade menu

Every minute Python prices a fixed set of setups for the market as it is. Today's `MENU` is close
to this, but it lists shapes at the money, not setups tied to the day's levels.

### 6.1 The setups (proposed starting set)
| Setup | Direction | Trigger (Python) | Default stop | Default T1 / T2 | Default structure |
|---|---|---|---|---|---|
| OR break up | BULL | spot > OR high, 2 min | below OR high (or VWAP if farther, beyond noise) | next level up / the one after | ATM call; call spread as alternative |
| OR break down | BEAR | spot < OR low, 2 min | above OR low (or VWAP) | next level down | ATM put; put spread |
| Call-wall break | BULL | spot > call wall #1 (strike frozen), 2 min | below the wall | next wall / next level | ATM call |
| Put-wall break | BEAR | spot < put wall #1 (frozen), 2 min | above the wall | next wall | ATM put |
| VWAP reclaim | BULL | spot crosses above VWAP after 15 min below, 2 min | below VWAP | OR high / next level | ATM call |
| VWAP loss | BEAR | mirror | above VWAP | OR low / next level | ATM put |
| Fade at call wall | BEAR | spot within X of wall #1, rejection candle | above the wall | VWAP | put or call credit spread |
| Fade at put wall | BULL | mirror | below the wall | VWAP | call or put credit spread |
| Pin | NEUTRAL | spot near max pain, low ADX, late session | outside both walls | time | iron fly / condor |

All levels come from `LEVELS` with **frozen strikes** for walls, set when the setup first appears,
so "the 23000 wall" stays 23000 (fixes F28). Triggers use price levels, not breadth extremes (F24).
Breadth and the other analysts weigh in through their reads, not as arming conditions.

### 6.2 What a menu row shows
(Illustrative numbers, not from the replay.)
```
id:          WALL_BREAK_UP
status:      ARMED since 11:10      (WAITING / ARMED / GONE)
trade:       BUY 23000 CE @ 41.2    (alternative: 23000/23200 CE spread @ 79.9)
stop:        22975 (VWAP)           38 pts, 1.0 normal moves
T1 / T2:     23070 / 23130
per lot:     loses ₹1,400 at stop; gains ₹2,200 at T1
odds:        reaches T1 before stop within 45 min: 52%   (section 7)
needs:       39% wins to pay
issues:      none
```

### 6.2.1 Is this menu enough? (Sidhant's question, 2 Nov)
**No.** The nine setups in 6.1 are a starting sketch. What 30 Oct actually offered shows clear gaps:

| Missing setup | What it is | 30 Oct example |
|---|---|---|
| Break and retest | A level breaks, price comes back to test it from the other side, holds, and goes | 23000 broke 11:08, retested 23043 at 11:42-11:45, then 23104. Arguably the best entry of the day |
| Failed break (trap) | A level breaks, cannot hold, and reverses through it | 10:18 broke the OR low to 22908; back inside by 10:23; then the rally |
| Pullback in a trend | In a confirmed trend, buy a dip to VWAP or the 5-minute EMA | After 11:10, dips to 23043 and 23065 in STRONG_UP |
| Previous-day high/low break | A wall break on yesterday's levels | 22961.95 (29 Oct high) crossed several times |
| Range trade | In a confirmed range, sell the edges with defined risk | 09:30-11:00: a 22908-22995 box |
| Volatility setups | Buy straddles/strangles into an event or a vol expansion; sell after | Not on 30 Oct; S5 has no setup today |
| Expiry-day setups | Pin to max pain; late gamma moves | Weekly expiry (3 Nov) |
| Opening setups | Gap and go, gap fill, in the first half hour | The desk decides only from 09:30 |

Two more things the menu needs:
- **A default structure per row, chosen by a Python rule, which the designer can change.** For
  example: a long option when volatility is cheap (VRP negative) and the move is fresh; a debit
  spread when volatility is rich or little time is left; a credit spread only in a confirmed range
  with rich volatility. On 30 Oct the S3 spread earned about ₹14 a point where the plain 23000 call
  earned about ₹32.
- **One exact definition per setup** (trigger, confirmation, levels, default stop and targets), so
  it means the same thing every day and its results can be counted.

**How to choose the menu: with data, not opinion.** The replay harness can run every candidate setup
over past recorded days in Python alone, with no model calls. That shows how often each triggers and
what followed (reached T1 first, reached the stop first, the move by the flat). Start with the
**8-10** setups that test best. Add one when day logs show the desk wanted a trade the menu did not
have (the designer's "waiting for ..." notes and the head trader's passes show this). Retire setups
that never pay. A bloated menu brings back the noise problem (section 8).

Proposed first set, to test: OR break (up/down), level break on walls and the previous day's
high/low, break and retest, failed break, pullback in a trend, fade at a wall in a range, pin and
expiry, volatility expansion.

### 6.3 Why a menu
- The designer starts from something that already prices and passes, so no idea fails its own card
  after a full round (F7).
- The same setups exist every day, so results are comparable across days. We can measure which
  setups work and how the desk's judgment adds to them.
- The head trader can act on a row directly when the desk agrees and nothing has been designed yet
  (F25).

---

## 7. Honest odds

### 7.1 The problem
Today's "probability of profit" (`today.POP_PCT`, `desk/strategies.py` `intraday()`) is the chance
the trade is in profit **at 15:15**, assuming **the market has no direction**. For any
near-the-money structure held a few hours that is always about 46-48% (F21).

It was then compared with the card's "win rate needed" (loss at stop ÷ (loss at stop + gain at
T1)), which is about **which level is hit first**. They are different questions. The comparison
vetoed nearly everything, and it was applied inconsistently: the same "60.4 vs 46.5" gave a
NO_GO on i6 at 10:28 and a GO on i7 at 11:27.

### 7.2 The fix
Show **the chance spot reaches T1 before the stop, within the card's time limit**, computed by
Python from the distances, the time and the current volatility. It is a standard barrier
probability; no new data is needed.

How it behaves:
- Stop 40 points away, T1 70 points away, 45 minutes: odds below 50%, because T1 is farther.
- Stop 70 away, T1 40 away: odds above 50%.
- Longer time: both hits more likely, ratio set by the distances.

Set against "win rate needed" (from the same stop and T1), it says plainly whether the trade pays
**if the market is a coin flip**. The desk's view (the analysts' reads) is the edge on top. A trade
needing 39% with odds of 52% pays without any view. A trade needing 60% with odds of 45% needs a
strong view and should say so.

Optional, later: tilt the odds by the desk's view (e.g. a small drift when three analysts are BULL
MED). That puts judgment into a number, so it is left out of the first version.

`POP_PCT` at the flat stays in Python's records. It is no longer shown to agents next to the
card.

---

## 8. When agents are woken

### 8.1 The rules
1. **One change check per minute, with a buffer.**
   - A level counts as crossed when spot is beyond it by a small margin (e.g. a fifth of a normal
     15-minute move) for 2 minutes.
   - A regime label counts as changed when the new label has held for 5 minutes and is not a return
     to a label left in the last 15 minutes.

   Spot hovering at a level or a label flickering wakes nobody (F11, F19). In the replay this alone
   removes the 5 regime-flicker rounds and the i1 arm/lapse repeats.
2. **Python's standard tripwires, always on.** OR high and low, VWAP, call wall #1 and put wall #1
   (frozen strikes), max pain, the morning levels. They need no approval, never expire and never
   count against anyone's limit (fixes F3, F27). Analysts' `flip_if` conditions are checked the same
   way.
3. **One event, one message, to the seats it concerns.**

| Event | Wakes | Message (example) |
|---|---|---|
| Spot confirms through a standard level | price, chain, designer | "spot broke the 23000 call wall and held 2 min" |
| Confirmed regime change | price, designer | "trend RANGE → UP held 5 min" |
| An analyst's `flip_if` holds | that analyst | "your flip condition holds: spot < 23000 for 2 min" |
| A menu row or designed trade arms | devil, then head trader | section 9 |
| A question to a seat | that seat (after its reply gap) | the question's text |
| Heartbeat | each analyst every 20 min, designer every 20 min | "heartbeat: anything changed?" |

Wakes queued while a seat is busy are merged into one current message ("since your last look:
spot broke 23000; chain turned BULL"), not a pile of reasons (F16).

### 8.2 Why this catches trends and ignores chop
Today's wakes are mostly agent-made tripwires on whatever was moving, so in the chop they fire
constantly and in a clean trend nothing fires (F17). With standard levels confirmed by a buffer,
chop inside the OR and around VWAP wakes nobody. A break of a real level wakes the right seats at
once, and their `flip_if` conditions then watch the trend for them.

---

## 9. The head trader's round

### 9.0 The head trader is an agent
The head trader is DeepSeek or Claude, never a person in the loop. Two consequences shape this
section:
- **Orders must be in the reply.** A person can type a terminal command; an agent can only write
  its decision. Today's orders (`scripts.trader order/kill/arm/approve`) were built for a person at
  a terminal. They were used zero times on the live 30 Oct, and the replay's DeepSeek head trader
  tried to give orders and lost them (F4). The redesign puts orders in the decision, with the same
  powers for DeepSeek, for Claude headless and for Claude through /desk-round.
- **Nobody fills the gaps.** At 11:10 there was no one to say "just buy the call". So the direct
  menu entry (9.4), the fresh-state check (11) and Python's guard rails (risk gate, kill switches,
  forced flat) must cover what a supervising person would otherwise catch.

### 9.1 When the head trader is asked
| Reason | Example |
|---|---|
| A designed trade or menu row arms | "WALL_BREAK_UP armed: spot > 23000 held 2 min" |
| The desk is flat in a confirmed move with a menu row in that direction | "Desk flat; spot broke 23000; row WALL_BREAK_UP ready" |
| An open trade's invalidation holds, or the manager recommends | as today |
| A confirmed regime change *when there is something to decide* | not on a flicker; not with nothing to trade |
| Heartbeat | every 30 min |

Rounds are at least 5 minutes apart except for open-trade events, as today.

### 9.2 What it reads (one page)
```
TRIGGER       why you are asked, one line
BOOK          P&L, risk room, open trades (Python)
THE TRADE     the designed trade or menu row: legs, stop, T1/T2, per-lot loss and gain, odds,
              win rate needed, the designer's why
DESK          the four analysts' forms, whole; who agrees with the trade, who does not
DEVIL         its case
PLAN          the lead's plan
FACTS         headline market; LEVELS
SINCE LAST    what changed since your last round (Python)
YOUR NOTES    your view and what you said to watch
```

### 9.3 What it writes
```
action:     ENTER | EXIT | HOLD | PASS
target:     the designed trade id or menu row id (ENTER), or the position (EXIT)
size:       ONE | TWO | THREE
approve:    the manager's recommendations to carry out
why:        thesis, and what would make it wrong
view:       working view, carried to the next round
orders:     zero or more of
              designer:  "design X" | "drop D2" | "prefer singles today"
              analyst:   "price: watch 23000" | "vol: focus on the expiry pin"
              lead:      "plan: drop COVERING"
              desk:      "pause new entries until 13:00"
```
Python carries out the orders at once and shows them on the whiteboard (fixes F4). The same orders
are available to Claude in the interactive /desk-round, so both head traders have the same powers.

### 9.4 Acting directly on a menu row
When the head trader agrees with a menu row that the designer has not taken up (or not yet), it may
answer `ENTER` with the row's id. Python checks the row still holds (section 11), the risk gate runs
as always, and it fills. The devil will have argued the row in the same round. This is the fast path
the replay lacked at 11:10 (F25).

### 9.5 Never lose a decision over a slip
A number in the head trader's text that is not in the packet is redacted in the text, as for the
analysts, instead of rejecting the decision (F29). The action, target and size are checked strictly,
as today.

---

## 10. Managing an open trade

- Python runs the card every 10 seconds as today: stop, T1, trail, T2, time limit, forced flat.
- Invalidation conditions use frozen levels (F28).
- The manager is woken on real events: entry, within half a normal move of the stop, T1, a
  giveback of at least a set share of the peak *in rupees that matter*, an analyst's flip on a
  feature the trade depends on, 30 minutes to the flat, and a heartbeat every 10 minutes.
- Its recommendations go to the head trader as today. A TIGHTEN must leave the stop beyond noise,
  the same rule as the card.
- Analysts keep their own tripwires while a trade is open (fixes F27). The trade's checks are
  Python's, and do not use the analysts' slots.

---

## 11. "Is this still true?": acting on fresh state only

Every reply carries the whiteboard version it read (e.g. `S1111`). Before Python applies anything:

| Reply | Check | If it fails |
|---|---|---|
| Designer kills or replaces a trade | The trade is in the status the designer saw | Not applied; designer re-asked with the new state |
| Designer proposes a trade | The menu row it adjusts still exists | Re-priced if it still builds, else re-asked |
| Head trader enters | The trade is armed now, the price is within tolerance (as today), the card passes | Not filled; round re-aimed at the current state |
| Head trader exits | The position is open | Ignored (as today) |
| Manager recommends | The position is open and its stop is where the manager saw it | Dropped |

A head-trader round whose trade dies while the round is being prepared is cancelled and, if there is
something else to decide, re-aimed (F10). The 11:33 kill of i7 by a reply decided at 11:11 cannot
happen (F26).

Idea and decision times are stamped with the time the reply is applied, not the time the call
started, so histories read in order.

---

## 12. Context, memory, the day plan and prompts

Every model call is stateless: the model remembers nothing between calls. **An agent's memory is
exactly what Python puts in its packet, and its behaviour is shaped by its prompt.** So this section
is where most of the agents' quality is decided. It builds on the four memory layers agreed on
29 Oct (facts, each agent's own memory, shared desk memory, across days) and keeps two earlier
decisions: the morning context is guidance, never rules, and no Python grades or hit rates (each
agent judges its own record from facts).

### 12.1 How it works today, measured (replay 30 Oct)

**What an agent reads each call** (average characters, replay):

| Seat | Packet (user) | Its own market data | Morning context | Desk chatter (inbox, plan, tape, notebook, watches) | Other |
|---|---|---|---|---|---|
| price | 10,700 | about 1,500 (14%): PX, 1-hour history, regime, data health | 3,160 (30%) | 5,800 (54%) | |
| strategist | 18,800 | about 950 (5%): PX, OC | 5,340 (28%) | 6,160 (33%) | MENU 3,350; IDEAS 1,330 |
| head trader | 19,700 | MARKET 2,460 (12%) | 5,290 (27%) | DESK, watches, brief | IDEAS, BOOK |

System prompts: 2,700 (lead) to 11,300 (strategist) characters, plus the full JSON schema appended
on every call. Prompt-cache hits: **23-29%** for the specialists, lead and head trader, 45-54% for
the strategist, risk officer and manager.

**What goes wrong with it today:**

| Area | Problem | Evidence |
|---|---|---|
| Packet | An analyst's own market data is a small part of what it reads; most is other domains' context and desk chatter | Table above |
| Packet | The live parts come first, so the cacheable prefix ends early | Cache hits 23-29% (F13) |
| Packet | Others' views arrive as a 200-character cut | F1 |
| Packet | Messages are referenced by id without their text | F5 |
| Packet | Numbers in other agents' prose go stale; agents copy them | F9 |
| Memory | The notebook (stance and up to 3 hypotheses) is replaced by each reply; nothing the agent learned earlier in the day survives unless it rewrites it | Strategist's hypotheses changed every call; three bias reversals in two hours (F18) |
| Memory | Memory is shown in a different shape from the one the reply must use | F6, four seats |
| Memory | Idea and decision times are stamped at a call's start, so histories read out of order | 10:50 and 11:33 notes |
| Day plan | The lead rewrites the whole plan, with numbers in prose, every few minutes | Plan at 09:30 still said "spot sits on VWAP inside the opening range" (F9) |
| Day plan | Plan items are not linked to any trade, so the plan and the ideas drift apart | Ideas i1-i8 never named a plan item |
| Prompts | Rules that the code no longer has | "Longer replies are rejected" (F14) |
| Prompts | Incident history written into prompts ("run5: ...", "30 Oct: ..."), and machinery the agent cannot act on (wake kinds, thread ids, Python internals) | `prompts.py`, `RULES` and `STRATEGIST` |
| Prompts | No dictionary of what each feature means, its units and its usual range; each agent infers it | Watches rejected for comparing features of different kinds (timeline 10:30-10:40); the prompts carry a special rule against comparing a day-cumulative % with a previous day's full-day value, a mistake run5 made (29 Oct) |
| Prompts | No worked example of a good reply | Shape errors (F6), unknown ids (F5) |

### 12.2 Principles

1. **Memory is what Python puts in the packet.** Nothing is "remembered" any other way. So every
   piece of memory has an owner, a format, a size limit and a rule for what is dropped.
2. **One source per fact.** A number comes from Python's facts, never from another agent's prose.
   Agents' text never carries a number another agent needs; the typed fields carry feature ids.
3. **A budget per seat.** Each seat's packet has a size target (12.3), and tests check it.
4. **The seat's own work first.** An analyst's packet is mostly its own domain: its features, their
   history, what changed, its own memory. Other domains arrive as the other seats' forms, not as raw
   data.
5. **Stable first, live last.** The order of blocks is fixed: what never changes in the day first,
   then what changes rarely, then what changes each call. That maximises the prompt cache, which
   saves time as well as cost.
6. **Show memory in the shape the agent writes.** What it said last time appears exactly as its own
   output format (fixes F6).
7. **Current state plus a compact history, not a log.** Memory is summarised by Python as it ages; no
   chat history is ever replayed.
8. **Facts by Python, judgment by agents.** Python writes timelines, ranges, records and distances.
   Agents write views, notes to themselves, plan statuses and lessons.

### 12.3 The packet: five blocks in a fixed order

Every seat's packet has the same five blocks, in this order:

| # | Block | Changes | Contents |
|---|---|---|---|
| 1 | **System prompt** | Never in the day | Charter, role card, feature dictionary for its domain, output format with one example (12.7) |
| 2 | **Day block** | Once at 09:15, then only on a plan-level event | The morning context trimmed for the seat (12.4); the levels table with frozen ids; for the designer, the setup definitions |
| 3 | **Memory block** | On the seat's own calls | Its last form, its notes to itself, its record (12.5) |
| 4 | **Desk block** | When the desk changes | The plan (12.6); the other seats' current forms, whole; questions to it and answers to its questions, with text; head-trader orders to it |
| 5 | **Now block** | Every call | WAKE (one merged message); CHANGES since its last look; its domain's facts now and their history at 5-minute steps; data health |

Size targets (estimates to be set from replays; characters of the user packet):

| Seat | Target | Today (replay average) |
|---|---|---|
| price, chain, vol, breadth | 5,000-6,000 | 9,900-11,400 |
| trade designer | 9,000-10,000 | strategist 18,800 + risk 14,000 (two seats) |
| devil | 5,000 | 8,900 |
| trade manager | 7,000 | 13,100 |
| lead | 7,000 | 10,900 |
| head trader | 9,000-10,000 | 19,700 |

Example: the price analyst's packet at 11:09 (illustrative, abbreviated)

```
DAY      levels: OR_HIGH 22980.35, OR_LOW 22919.85, PREV_HIGH 22961.95, CALL_WALL_1 23000 (frozen),
         PUT_WALL_1 22900 (frozen), CPR ..., morning levels ...
         context: recap of 29 Oct (price lines only); futures scale today (LIVE_SCALE for PX only)
MEMORY   my last form (10:56): BULL LOW, levels [OR_HIGH "pivot"], flip_if [SPOT < VWAP 2 min],
                               why "spot back above VWAP, but breadth lags"
         my notes: "23000 call wall is today's pivot"; "futures OI falls on rallies: covering"
         my record: 09:20 NEUTRAL LOW 22944.9 | 09:30 BULL LOW 22974.7 | ... | 10:56 BULL LOW 22964.5
                    | now 23004.85
DESK     plan: UP_BREAK SUPPORTED, RANGE_HOLD WEAKENING, ... (12.6 format)
         chain 11:01 NEUTRAL MED levels [CALL_WALL_1 "cap, OI building"] why "..."
         vol 11:02 ..., breadth 11:05 ..., designer: waiting for "OR break with breadth"
         question to me from designer (11:06): "Is the break above 22980 holding on volume?"
NOW      WAKE: spot broke the 23000 call wall and held 2 min
         CHANGES since 10:56: SPOT 22964.5 → 23004.85 (+40.35); ADX 29.8 → 31.2; FUT_BUILDUP ...
         PX now: SPOT, VWAP, EMAs, ADX, OR, basis, futures OI/price change ...
         history (5-min steps, last hour): SPOT, VWAP, ADX, FUT_OI_CHG_PCT
```

### 12.4 The morning context, trimmed per seat

Today every analyst gets about 3,000 characters of the morning context, much of it about other
domains (FII cash for the price analyst, VIX scale tables for chain). The brief is split by domain
when it is loaded:

| Part of the brief | price | chain | vol | breadth | designer | head trader | lead |
|---|---|---|---|---|---|---|---|
| Levels (frozen ids) | yes | yes | | | yes | yes | yes |
| Recap of the last sessions | its lines | its lines | its lines | its lines | short | short | full |
| Positioning (FII/DII, participant OI) | futures part | options part | | | yes | yes | yes |
| LIVE_SCALE | PX features | | VIX | breadth | | | |
| Lean, thesis, things to watch | no | no | no | no | via the plan | via the plan | yes |
| Risks and caveats | | | events | | yes | yes | yes |
| Lessons from recent days | its seat's | its seat's | its seat's | its seat's | desk | desk | desk |

The lean and thesis reach the analysts only through the plan, as items to test, so their reads stay
their own (as agreed on 29 Oct).

### 12.5 Memory, layer by layer

**Layer 1: facts (Python).**
- Snapshots every minute, the day's range of each live feature, and level crosses: as today.
- New: **the day's event log**, Python's timeline written as short lines:
  - levels crossed (confirmed)
  - regime changes (confirmed)
  - setups armed and gone
  - designed trades
  - entries, exits and stop moves
  - head-trader decisions and orders

  Example: `11:08 spot crossed above CALL_WALL_1 23000 (held 2 min)`;
  `11:11 ENTER WALL_BREAK_UP 1 lot @ 23004.85`. Each seat sees the events since its last look in
  full and the day's key events before that (at most about 12 lines). This replaces the story the
  lead writes in prose today, so the story of the day is always current and always right.

**Layer 2: each seat's own memory.**

| Part | Written by | What it holds | Limit | Ageing |
|---|---|---|---|---|
| Last form | the seat | Its latest form (4.1), exactly as it wrote it | 1 | Replaced by the next |
| Notes to self | the seat | Up to 3 short lines it wants to remember today ("23000 is today's pivot"; "breadth lags price today"). It rewrites them each call: keep, change or drop | 3 lines, about 120 chars each | Carried until it drops them |
| Record | Python | Each of its forms today: time, view, conviction, its first level, spot (VIX for vol) then; and spot now | All day | The last 6 in full; earlier ones merged into runs ("09:20-10:45 NEUTRAL ×6, spot 22944.9 → 22957.3") |
| Questions | Python | Questions it asked and was asked today, with text, answers and status | Open ones and the last 3 closed | Closed ones drop after 30 min |

Notes to self are the missing piece today. Hypotheses are replaced on every reply, so an analyst that
realised at 10:20 "the put wall at 22900 is holding every dip" has to rediscover it. `flip_if` covers
"what would change my mind"; notes cover "what I have learned today".

No scores or hit rates. The record shows calls and what spot did since; the seat judges itself, as
today's MY_RECORD does (agreed 29 Oct).

**Layer 3: shared desk memory.**
- The whiteboard: the current picture (section 4).
- The plan (12.6).
- The head trader's view, standing orders and recent decisions (as TRADER_STATE today, plus orders).
- Designed trades: live ones in full; ended ones as one line each with why they ended ("D3 dropped
  11:33: replaced by D4 (stop at VWAP)"), last 5.
- Open trades and today's closed trades (Python).

**Layer 4: across days.**
- DESK_LOG (Python facts), the lead's lessons, the last plan: as today, read by the next morning brief.
- New: each seat writes **one lesson for itself** at the close (e.g. chain: "a call wall that sheds
  OI while spot sits under it is a break signal, not a cap"). The next mornings give each seat its
  own last 3 lessons in its memory block. Guidance, not rules.
- New: per-setup results across days (armed, taken, how they ended), from Python, for the designer
  and for the menu study (6.2.1).

**Restarts.** All of it lives in the desk database, so a restart rebuilds every packet the same way.

**What memory is not.** No chat history, no other seats' old prose, no full logs in packets. The board
keeps everything for audit and review, outside the packets.

### 12.6 The day plan, start to close

**What it is.** The desk's shared answer to "what are we looking for today, and how is it going?".
Guidance, never a rule: it never gates an entry.

**Its format.** Up to 5 items, each:
```
id:        UP_BREAK
thesis:    Short covering carries spot through the 23000 call wall
setups:    [OR_BREAK_UP, WALL_BREAK_UP, BREAK_RETEST_UP]       (links to the menu)
evidence:  for [PX.FUT_OI_CHG_PCT, BR_SUMMARY.PCT_ADVANCING], against [OC.CALL_WALLS.CALL_WALL_1 OI]
facts:     (Python, each minute) spot vs 22980.35 / 23000; FUT_OI_CHG_PCT now; advancers now;
           linked setups: WALL_BREAK_UP ARMED 11:10
status:    OPEN | SUPPORTED | WEAKENING | DEAD               (the lead)
note:      one line, the lead's judgment, no numbers          (the lead)
```

**Its life through the day.**

| When | What happens |
|---|---|
| 08:45 | The morning brief writes the context and the things to watch (guidance) |
| 09:15 | Python seeds the plan: one item per thing to watch, with its setups and evidence lists, status OPEN |
| Each minute | Python refreshes each item's `facts`. Facts only; no status |
| 09:30 | The lead's first statuses, after the opening range |
| Every 30 min, a confirmed big event, or a head-trader order | The lead updates statuses and notes, may add or drop items (at most 5) |
| Any time | The head trader may order a change ("plan: drop COVERING", "plan: add a FADE item") |
| 15:20 | The last plan goes into DESK_LOG with the lessons |

**Who uses it.**
- Analysts: as context, which items their domain bears on.
- Designer: to choose which setups to design. A designed trade names the plan item it expresses.
- Head trader: to weigh a trade against the day's story.
- Lead: owns it.

Today the plan and the ideas never met. Ideas i1-i8 named no plan item, and the plan's items named no
trade.

**Why the lead no longer writes numbers into it.** The facts are Python's and refreshed every minute,
so the plan cannot go stale (F9). The lead writes only status and judgment.

### 12.7 Prompts

**The structure of every system prompt.** Four parts, in this order, fixed for the day:

| Part | Size target | Contents |
|---|---|---|
| 1. Charter (shared by all seats) | about 800 chars | The desk, its seats and who decides; the desk is autonomous; Python computes every number; copy numbers, never work them out; cite feature ids; guidance vs rules |
| 2. Role card (one per seat) | 1,000-1,500 chars | The job in one sentence; what it receives (by block name); what it decides; how a good one thinks (e.g. price: what separates a trend from a range, a real break from a probe); what it never does |
| 3. Feature dictionary (per domain) | 1,000-2,000 chars | Each feature id it reads: meaning, units, how it behaves through the day (e.g. "FUT_OI_CHG_PCT: day-cumulative %, starts near 0 at the open; compare with LIVE_SCALE, never with a previous full day"), typical range |
| 4. Output format | 500-1,000 chars | The fields and their meaning, and one worked example taken from a good real reply in a replay |

Target: 3,500-5,000 characters per seat. Today: 6,200 for each analyst and 11,300 for the
strategist, before the schema.

**Rules for prompts.**
1. **No incident history in prompts.** "run5: ..." and "30 Oct: ..." explain to us why a rule exists.
   They belong in the docs, not in what the model reads.
2. **Nothing the agent cannot act on.** No thread mechanics, wake kinds or Python internals, unless
   the agent needs them to decide.
3. **Every rule is true in the code.** A prompt that says "longer replies are rejected" when they
   are not (F14) teaches the model the desk lies. A test checks that each rule named in a prompt
   (lengths, limits, counts) matches the code's constants.
4. **The feature dictionary is generated** from one registry in the code (the same one Python uses
   to compute the features), so it cannot drift from what the packet holds.
5. **Examples come from real replies.** One curated example per seat, picked from replays, updated
   when the format changes.
6. **Versioned and replay-tested.** Each prompt has a version id, logged with every call. A prompt
   change is an A/B on a replay before it goes live, as with H1-H3.
7. **Stable for the cache.** Nothing that changes during the day goes into the system prompt.

**Example role card (trade designer, sketch).**
```
You are the trade designer. Your one job: turn the desk's reads into at most two ready trades,
starting from Python's menu, or say what you are waiting for.
You receive: the day block (levels, setup definitions), your memory (your last design, notes,
record), the desk (the plan, the four analysts' forms, the head trader's view and orders), and
now (the menu priced this minute, what changed, the book).
You decide: which menu row fits which plan item, and how to adjust it within bounds (stop at a level
an analyst named, target at the next level, single option or spread, strike within two steps, time
limit), and a size suggestion.
A good designer: trades what the analysts see, not what the morning hoped; prefers the setup whose
stop is a level an analyst would call "plainly wrong"; does not change direction without a
confirmed change on the whiteboard; says "nothing fits" when nothing does.
Never: invent a structure that is not a menu row; type a number that is not in the packet; keep a
trade alive whose plan item is DEAD.
```

### 12.8 Output schemas

- **Same shape in and out.** Whatever a seat wrote last time appears in its memory block in exactly
  that shape (F6).
- **Small and typed.** Enums for views and statuses; feature ids for levels; conditions as
  [feature, op, threshold]; free text only in `why`, `note` and answers.
- **One example per schema**, from a real reply (12.7).
- **Validation degrades, never loses the decision.** A bad optional part is dropped and the seat is
  told next call. A number not in the packet is blanked in free text. Typed fields (actions, ids,
  sizes, levels) are checked strictly. The head trader is included (F29).

### 12.9 How context and prompts are tested

- **Size budgets are tested.** A unit test builds each seat's packet from a recorded minute and checks
  it against its target (12.3).
- **Prompt-code agreement is tested** (12.7 rule 3).
- **Replays measure, per seat:**
  - packet size and cache-hit rate;
  - tokens and seconds per call;
  - dropped parts;
  - whether replies use what each block gives (e.g. do analysts cite their notes; does the designer
    name plan items);
  - how often a seat reverses its view without a confirmed change on the whiteboard.
- **Every prompt or packet change is an A/B on the same replay day**, judged on those measures and on
  the decisions.

---

## 13. When things go wrong

| Problem | Today | Redesign |
|---|---|---|
| A seat times out | Abstains; old read stays on tape; woken again (F20) | Its form is marked stale with its age; others see that. Re-asked on the next real event, not every minute |
| A reply has a number not in the packet | Analysts: redacted; head trader: whole reply rejected (F29) | Redacted everywhere in free text; typed fields checked strictly |
| A fall written as its size ("shed 237315") | Redacted (F23) | Accepted (the size of a packet value) |
| A reply in the wrong shape | Optional parts dropped as "malformed" (F6, 4 seats) | Packets show memory in the same shape the reply uses, so the agent copies the right one |
| An order the head trader gives fails | No orders in the reply at all | Python says why on the whiteboard; the head trader sees it next round |
| The feed or data goes stale | DATA.STATUS; entries blocked | Same |

### 13.1 What the redesign does and does not fix (Sidhant's question, 2 Nov)

| Problem seen | Cause in the replay | Redesign | Fully solved? |
|---|---|---|---|
| Timeouts (chain 90 s, strategist to 119 s, chain abstained 10:21) | Big packets; long reasoning spent re-summarising; many calls at once through one gateway | Smaller packets (trimmed context, no re-summarising); fewer calls; the designer chooses from a menu instead of composing | **Reduced, not removed.** Model speed varies. A slow call marks that seat's form "stale, age N" instead of breaking anything |
| Numbers not in the packet | Agents doing arithmetic or rounding (71.85 → 71); copying stale numbers from others' prose; the validator's handling of falls (F23) | Levels and conditions travel as feature ids, not typed numbers; Python supplies distances; fewer numbers in free text; F23 fixed | **Mostly.** An agent can still write a wrong number in `why`; it is blanked, never a rejection |
| Head trader's whole reply rejected (F29) | Strict checking on one seat only | Blank the bad number, keep the decision | **Yes** |
| Answers dropped as "unknown message id" (F5) | Woken to answer messages it was never shown | Questions arrive with their text; ids come from the whiteboard | **Yes** |
| Hypotheses dropped as malformed (F6, four seats) | Memory shown in one shape, the schema wants another | One shape everywhere | **Yes** |
| Watches dropped (duplicate, cap, scale) | Agent-made tripwires as the main mechanism | Python's standard tripwires; agents add few | **Mostly** |

F23, F29, F6 and F27 are cheap and wrong under any design, which is why they are stage 0 (section 17).

---

## 14. Speed and cost

### 14.1 Today (replay, 09:20-12:17, 190 calls)
| Seat | Calls | Avg seconds | Max | Note |
|---|---|---|---|---|
| strategist | ~20 | 75-80 | 119 | slowest; ~7,000 reasoning tokens |
| lead | ~30 | 44 | 90 | up to 3 per request |
| chain | ~20 | 64-70 | 90 | timed out once |
| risk officer | ~10 | 41 | 66 | |
| specialists (price, vol, breadth) | ~25 each | 20-23 | 32 | |
| head trader | 19 | 18 | 144 | one rejection retry |

A typical entry path today: the analysts read → the strategist proposes (60-120 s) → Python builds
it (next minute) → the trigger holds 2 minutes → the risk officer writes a card (40-60 s) → a request
(refresh, then the lead and devil in parallel, then the head trader: 60-150 s). Live, that is
**5-8 minutes** from a clear setup to a fill, before any stale kill or re-proposal.

### 14.2 Redesign (estimates, to be measured on replay)
- **Fewer calls.**
  - No lead brief per request (Python writes it), and the lead runs about every 30 minutes.
  - No separate risk officer.
  - The devil only on entries.
  - No flicker rounds, and far fewer tripwire wakes.

  Estimate: **40-50% fewer calls**.
- **Shorter calls.**
  - The designer chooses from a menu instead of composing from scratch.
  - Analysts write a short form.
  - Nobody re-summarises the market.

  Estimate: the designer at 30-50 s, analysts 15-20 s.
- **A shorter path to a fill.** The level is confirmed and the right seats are woken (20 s) → the
  designer picks the row (30-50 s) → the devil (20 s) → the head trader (20 s). **About 2-3
  minutes**, or about 1 minute on the direct menu path when the desk already agrees.

---

## 15. 30 Oct replayed in the redesign (expected, not tested)

| Time | Today's design (replay) | Redesign (expected) |
|---|---|---|
| 09:20-09:30 | Opening reads; 11 opening tripwires never go live | Opening reads; standard tripwires live from 09:30 |
| 09:30-10:50 | 6 ideas, 9 head-trader rounds, all NO_TRADE; 5 on regime flicker | Chop inside the OR and around VWAP wakes few seats. OR-break-up row arms ~09:35 (spot 22987): the designer may take it or not, on the reads (the wall overhead, thin breadth). One or two rounds, not nine |
| 10:18 | Spot breaks OR low to 22908; bear idea never arms (breadth gate) | OR-break-down row arms only if the break clears the buffer and holds 2 min (not checked yet); if it does, one round on a priced put with honest odds |
| 11:08 | Spot crosses 23000; no idea live | Call-wall-break row arms at 11:10; price, chain, designer woken at once |
| 11:10 | Head trader: "the break is real ... no IDEAS row" | Designer picks the 23000 CE; devil; head trader ENTER ~11:11 |
| 11:33-11:38 | i7 killed by a stale reply; i8 entered 11:38 at 23059 | Already in since ~11:11 at about 23005 |
| 11:47 | Manager tightens to 23000 on chain's answer | Same |
| 11:49 | False exit review (wall re-ranked) | Does not happen (frozen strike) |
| 11:58 | Spot 23104; i8 short of T1 | T1 23070 reached; stop to breakeven; runs |

This is an expectation built from what the replay showed, not a result. The point of section 17 is to
find out.

---

## 16. What stays, what goes

**Stays**
- Python computes every number; agents only copy numbers.
- Market data, features, regime labels, pricing, the paper broker, the risk gate, kill switches,
  persistence. These held up in the replay.
- The morning brief and day context (trimmed per seat).
- Trade cards and their mechanics (stop, T1, trail, T2, time limit, forced flat).
- The trade manager.
- MY_RECORD (each agent judging its own calls).
- The board, as the audit log.
- Paper trading by default; live only with the existing approvals.

**Changes**
- The group chat (TAPE previews, inbox threads, OBS posts) → the whiteboard and the forms.
- Strategist + risk officer → one trade designer, starting from Python's menu.
- Today's ideas (invented conditions) → designed trades built from menu setups on frozen levels.
- Agent-made tripwires as the main wake → Python's standard tripwires, confirmed changes, and
  `flip_if`.
- The lead's per-request brief → Python's factual brief; the lead keeps the plan.
- The devil on every request → the devil on entries.
- POP at the flat next to "win rate needed" → odds of T1 before the stop.
- A head trader with no orders → orders in the reply, and direct menu entry.
- Apply whatever comes back → apply only if still true.
- Packets assembled ad hoc per seat → five fixed blocks with budgets and cache order (12.3).
- The whole morning context to every analyst → trimmed per seat (12.4).
- A notebook replaced each call → last form, notes to self, record, questions; plus Python's event
  log; plus a lesson per seat across days (12.5).
- A free-prose plan rewritten often → a structured plan seeded by Python, facts by Python, status by
  the lead, linked to setups (12.6).
- Prompts grown by incident → charter, role card, generated feature dictionary, worked example;
  versioned, tested against the code, replay-tested (12.7).

---

## 17. How we would build and test it

### 17.0 Testing on history: what Upstox provides (checked 2 Nov 2026, read-only, on Sidhant's account)
The redesign rests on assumptions, so every stage is to be tested on recorded days, not only 30 Oct.
Upstox can supply about two years of them:

| Data | API | Depth (tested) | Detail |
|---|---|---|---|
| Nifty spot, India VIX, Nifty 50 stocks | Historical Candle V3 (`/v3/historical-candle/...`), all plans | 1-minute from Jan 2022 (docs); 375 bars on 8 Jan 2025 (tested) | 1 month per request for 1-15 minute intervals |
| Expired weekly options | Expired Instruments (`/v2/expired-instruments/expiries`, `/option/contract`, `/historical-candle/{key}/{interval}/{to}/{from}`), Upstox Plus; the account has access | 109 Nifty expiries, 3 Oct 2024 to 27 Oct 2026 | Every strike (188-306 per expiry), 1-minute OHLC with volume and **open interest**; full days returned for Jan 2025, Jun 2025, Apr 2026, Oct 2026 |
| Expired futures | Same family (`/future/contract`) | Same | Contract list returned |
| Options not yet expired | Historical Candle V3 | Until expiry | How 30 Oct was fetched (`data/replay_harness/fetch_day.py`) |

Forum reports (not official) mention occasional empty data for some expiries, e.g. 26 Dec 2024.
Check each fetched day for gaps.

**To be synthesised, as for 30 Oct:**
- bid/ask: about 0.25% of price, at least a tick, at most ₹2; calibrate from the live tick logs of
  28-30 Oct;
- the path inside a minute (open, nearer extreme, other extreme, close);
- the option chain, rebuilt per minute from the candles;
- untraded strikes carried forward;
- FII/DII and participant OI for past morning briefs (scanx / NSE archives; check old dates);
- past scheduled events in `config/events.yaml`.

The desk's own DESK_LOG does not exist before 30 Oct.

**Limits of synthetic data:** costs are understated in fast markets and on far strikes, and fills
inside a minute are approximate. Outcomes should be read with that margin.

**Two kinds of test:**
1. **Python-only studies over all ~500 days.** No model calls; minutes to run.
   - The menu: how often each candidate setup triggers and what followed (T1 first, stop first),
     by time of day, volatility and expiry day.
   - Calibration of the honest odds (section 7) against what actually happened.
   - Wake rules: how many wakes and flicker rounds a buffer gives against the real moves caught.
   - Call vs spread on the same setups.
2. **Full agent replays on a chosen set of days:** trend up, trend down, range, expiry day, gap,
   event day, high VIX. About 2 hours and model cost per day. Each stage is A/B tested on the same
   set: today's design against the new one, on identical data.

**Rate limits (Upstox docs, checked 2 Nov).** 50 calls a second, 500 a minute, **2,000 per 30 minutes**,
per user, for standard APIs including historical candles. Expired instruments are not named on the page;
assume the same. Going over "might result in temporary suspension of access". On 2 Nov about 3,600
calls in under 30 minutes (my estimate) brought about 11 minutes of 429s.

Budget for history (estimates, not yet tested):
- Pulling a day at a time, as `v2/fetch_hist.py` does (2 calls per contract, about 190 contracts), is
  about 380 calls a day: 500 days would take about 190,000 calls, about 48 hours.
- Pulling by contract is far cheaper: one request per option contract for its whole life (about 130 per
  weekly expiry) and one per stock per month. About 15,000 calls for two years, about 4 hours at the
  limit.

**To build first (needs Sidhant's OK):**
- a general fetcher (past contracts through the expired API, by contract, not by day, paced for the
  30-minute limit);
- a day store (about 1 MB a day);
- the harness taking any stored day;
- then the study scripts.

Built in stages, each replay-tested on 30 Oct (and two or three other recorded days) before the
next, the same way as the H1-H3 changes. Each stage is useful on its own.

| Stage | What | Fixes | Risk |
|---|---|---|---|
| 0 | Small independent fixes: negative-number check (F23); head-trader redaction instead of rejection (F29); hypothesis shape (F6); prompt's length rule (F14); position watches off the analysts' cap (F27); frozen wall strikes in watches (F28) | 6 findings | Low |
| 1 | Honest odds: barrier probability on the card; POP off the agents' packets | F21, part of F7 | Medium: changes every decision |
| 2 | Fresh-state check on kills, entries, recs; time stamps at apply | F10, F26 | Low |
| 3 | Wake rules: confirmation buffers, Python's standard tripwires, one message per event | F3, F11, F16, F17, F19 | Medium |
| 3b | Prompts rewritten to 12.7 (charter, role cards, generated feature dictionary, worked examples, prompt-code test), on today's seats first | F14, part of F6, F13 | Medium; can start early, it does not need the new structure |
| 4 | Analyst forms and the whiteboard; full reads to everyone; questions with their text; the five-block packet with budgets and cache order (12.3); trimmed morning context (12.4); memory layers (12.5): event log, notes to self, record, questions | F1, F2, F5, F9, F13 | High: the heart of the mesh |
| 4b | The structured day plan (12.6): seeded by Python, facts by Python, status by the lead, linked to setups | F9, part of F12 | Medium |
| 5 | Menu of setups; trade designer replaces strategist + risk officer | F7, F8, F18, F24 | High |
| 6 | Head trader orders and direct menu entry; lead to plan-only; devil on entries | F4, F12, F22, F25 | Medium |

How each stage is judged on replay (the same day, the same data, A against B):
- time from a clear setup to a fill;
- number of model calls, and seconds per decision;
- rounds with nothing to decide;
- entries, and P&L;
- what the agents wrote: did they use the new information, did they repeat each other?

---

## 18. Trade-offs and risks

- **Less free conversation.** Agents talk through forms and questions, not open posts. Some useful
  side remarks may be lost. The `why` field and one question per reply are kept for that, and the
  board still records everything.
- **The menu narrows ideas.** A setup not on the menu cannot be traded without the designer adjusting
  a row. Mitigation: the designer may adjust within bounds, and the menu grows from day logs (which
  setups were wanted and missing).
- **Python carries more logic.** Setups, odds and wake rules are code, and code can be wrong in
  ways every agent will then trust. Each needs tests, and the replay needs to show it.
- **Honest odds can still mislead.** A barrier probability assumes no direction and today's
  volatility. It is a fair baseline, not a forecast, and must be labelled as such.
- **A big change to a desk that has traded live once.** That is why it is staged, with each stage
  tested on replay before going live, and why stage 0 to 2 come first: they are small and fix things
  that are wrong under any design.
- **The replay itself has limits.** It does not wait for the background seats (strategist, risk,
  manager, lead), and agent time costs no market time. Speed claims must be checked by seconds per
  call, then live.

---

## 19. Findings and where each is fixed

| Finding | What it is | Fixed in |
|---|---|---|
| F1 | Reviews cut to 200 chars on the tape | 4 (forms, read whole) |
| F2 | Same market summary written by 3-4 seats | 4, 5 |
| F3 | Opening tripwires never go live | 8 (standard tripwires) |
| F4 | Head trader cannot give orders | 9.3 |
| F5 | Asked to answer messages not shown | 4.1 (questions with text) |
| F6 | Memory shown in a different shape from the schema | 12.5, 12.8, 13 |
| F7 | Ideas fail their own card | 6, 7 |
| F8 | Risk officer copies Python's draft | 5.2 (merged seat) |
| F9 | Numbers in prose go stale | 4 (typed fields), 12.5 (event log), 12.6 (plan facts by Python) |
| F10 | Rounds on dead ideas | 11 |
| F11 | Arm/lapse repeats | 8.1 |
| F12 | Lead argues trades | 5.4 |
| F13 | Morning context dominates packets | 4.2, 12.3, 12.4 |
| F14 | Prompt says long replies are rejected | stage 0, 12.7 (rule 3) |
| F15 | Latency hidden by the replay | 14, 17 |
| F16 | One event, many wake reasons | 8.1 |
| F17 | Tripwire churn; noise in chop, silence in trend | 8 |
| F18 | Ideas live minutes; direction flips | 5.2, 6, 12.5 (notes to self), 12.6 (trades linked to plan items) |
| F19 | Regime flicker rounds | 8.1 |
| F20 | Timeouts | 13, 14 |
| F21 | POP is the same for every trade | 7 |
| F22 | Lead runs several times per request | 5.4 |
| F23 | A fall's size is redacted | 13, stage 0 |
| F24 | Gates at the day's extreme | 6.1 |
| F25 | Head trader cannot act on a move | 9.4 |
| F26 | Stale reply kills an armed idea | 11 |
| F27 | Open trade blocks analysts' tripwires | 10, stage 0 |
| F28 | Ranked wall changes a threshold's meaning | 6.1, 10, stage 0 |
| F29 | Head trader rejected for one rounded number | 9.5, stage 0 |

---

## 19a. Additions proposed by Sidhant, 2 Nov (tested: see REPLAY_TESTS_NOV.md, F42-F46)

**Greeks in the desk's decisions.** Show on each card and on the book: rupees per Nifty point (delta), how that
changes over a move (gamma), rupees per IV point (vega), and the cost of holding for the time limit, in rupees and
Nifty points. Theta must come after the time-to-expiry fix (F30, F43): as computed today it looks far too small for an
intraday holder. To consider: delta to choose strike and structure; chain gamma as a pin or trend read (untested beyond 9
days).

**A live volume profile from the constituents.** Python, cheap, feasible (F44): rupees traded per 5-point Nifty bin,
POC, VAH, VAL, developing through the day, on the whiteboard. As context for price and the designer, **not as a
trigger**, until it shows an edge: first tests found no better reaction than at arbitrary levels (F45). Still to test:
value by index weight, high- and low-volume nodes, multi-day composites, whether agents with it decide better.

**Two clocks.** Analysis stays on 1-minute bars. A tick engine handles stops, targets, P&L, the daily stop, touches of
standard levels, and confirmation timers (F46). It does not fire trades on a touch: 69% of touches of yesterday's high
or low failed. Record ticks from now on, to test sub-minute rules.

---

## 20. Open questions

1. **Rebuild or patch?** Stages 0-3 work inside today's design. Stages 4-6 are the rebuild. Do we
   commit to the full path, or decide after stage 3?
2. **Odds first?** Stage 1 changes every decision. Do it on its own, replayed on several days?
3. **The analyst form.** Which fields, how many levels and `flip_if` conditions, and do we keep a
   free `why`?
4. **The menu.** Which setups to start with, and the default stop and target rules for each.
5. **The designer's freedom.** Within which bounds may it adjust a row? May it ever propose a setup
   that is not on the menu?
6. **Head-trader orders.** Which ones, and which need confirmation (e.g. "pause entries")?
7. **Direct menu entry.** Always allowed, or only when at least N analysts agree?
8. **Interactive Claude.** Same orders and fast path in /desk-round, so both head traders have the
   same powers?
9. **How we judge it.** Which recorded days to replay, and what counts as better.
10. **The setup study.** Which recorded days to test candidate setups on (Python only, no model
    cost), and the bar a setup must clear to join the menu (6.2.1).
11. **The `why` length.** Start at 1-3 sentences and widen if replays show lost nuance (4.1.1)?
12. **Packet budgets.** Are the size targets in 12.3 right, or do we set them from a first replay?
13. **Notes to self.** Three lines per seat, rewritten each call: enough, and should the lead or the
    head trader see other seats' notes?
14. **Per-seat lessons across days** (12.5): yes, and how many days to carry?
15. **The plan.** Who may add items (lead only, or the head trader too by order)? Five items enough?
16. **Prompt rewrite first?** Stage 3b can be done on today's seats before the rebuild, as a test of
    12.7 on its own.

---

## 21. Discussion log

Questions asked about this proposal, the answers given, and decisions taken, newest last.

| Date | Question or decision | Answer / outcome |
|---|---|---|
| 2 Nov | Proposal written; Sidhant to ask questions on the redesign | Questions below |
| 2 Nov | Q1. Does Python get a far bigger role, and the agents a narrower one? | Python gets more of the work (setups, pricing, odds, change detection, factual briefs, freshness checks); agents keep all the judgment and spend less effort on re-summarising and formatting. Risk: rule-based system with rubber-stamping agents; guarded by designer adjustments, head-trader passes, and measuring agents against "take every armed row". Principle 9 added (section 3) |
| 2 Nov | Q2. How do other agents work with short forms and 1-2 lines of reasoning? | The agent thinks as much as before; the form is only what it hands over, and others see it whole (more than today's 200-char cut). Depth by asking (answers come back whole) and the full reply is kept for audit. `why` length is a dial to set from replays. Section 4.1.1 added |
| 2 Nov | Q3. Does it solve timeouts, unidentified numbers, rejections? | Timeouts reduced, not removed; numbers mostly; F29, F5, F6 yes; watches mostly. Section 13.1 added |
| 2 Nov | Q4. Sidhant is not the head trader; the desk is autonomous, the head trader is DeepSeek or Claude | Agreed; earlier chat wording ("you") was wrong. Makes orders-in-the-reply and direct menu entry more necessary. Status block and section 9.0 added |
| 2 Nov | Q5. Is the trade menu enough? | No. Missing: break and retest, failed break, pullback in a trend, previous-day levels, range trade, volatility, expiry, opening setups; plus a rule-based default structure per row. Choose 8-10 by testing setups over recorded days in Python alone. Section 6.2.1 added |
| 2 Nov | The redesign was too thin on memory and context across the day, the day plan, the datapack fed to agents, and the prompts. "If this is a redesign, do it properly." | Agreed. Section 12 rewritten in full: today measured (an analyst's own market data is about 14% of its packet; cache hits 23-29%); principles; the five-block packet with budgets and an example; the morning context trimmed per seat; memory in four layers (event log; last form, notes to self, record, questions; desk memory; per-seat lessons across days); the structured day plan from 08:45 to the close; prompts (charter, role card, generated feature dictionary, worked example, rules); schemas; how they are tested. Build stages 3b and 4b added; questions 12-16 added |
| 2 Nov | Can past days be simulated from Upstox data, so the redesign is tested on outcomes, not assumptions? | Yes. Checked on Sidhant's account (read-only): the Expired Instruments API gives 109 Nifty weekly expiries (3 Oct 2024 to 27 Oct 2026), every strike, 1-minute candles with volume and OI; spot, VIX and stocks at 1 minute from Jan 2022. Bid/ask and intra-minute path synthesised as for 30 Oct. Plan: Python-only studies over ~500 days (menu, odds, wake rules, structure), plus full agent replays on a chosen set of day types. Section 17.0 added. Fetcher and studies not built; awaiting OK |
| 2 Nov | Add greeks, a proxy volume profile from constituents, and live-feed tracking? | Tested. Greeks: barely used today; add to cards and the book, after the time fix (theta misleads as computed). Volume profile: feasible live and cheap; no evidence yet that its levels matter; include as context, not a trigger. Live tracking: stops and P&L every 10 s; tripwires only once a minute; move protection and noticing to ticks, keep confirmation at the minute scale, since faster rules fail more. Section 19a added; findings F42-F46 |

| 2 Nov | Volume profile, after seeing F45 | Sidhant: leave it. Parked: not in the design for now |
| 2 Nov | Nine-day test complete | 5 trades, +₹981, 3,428 calls. Decisions repeat and follow the card (F48); agents' direction no better than always long (F47). Recommendation changed: numbers first, then measure, then decide on the mesh |
