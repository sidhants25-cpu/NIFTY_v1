# Phase 1 review: what the simulations show and what to do

2 Nov 2026. **A proposal. Nothing here is built and no desk code has changed.**

Based on my own re-read of the raw logs of every simulation: the nine full replays (8, 9, 14, 15, 26, 27, 28, 29, 30 Oct: 3,428 model
calls, every prompt and reply), the first 30 Oct review replay, run5 and run6 (29 Oct), and the live 30 Oct database. Numbers come from
new read-only scripts (see the appendix). This replaces the draft list in [PHASE1_PLAN.md](PHASE1_PLAN.md). Older finding numbers (F1-F48) are
in [SIM_REVIEW_30OCT.md](SIM_REVIEW_30OCT.md) and [REPLAY_TESTS_NOV.md](REPLAY_TESTS_NOV.md).

**Words used here**
- **Idea:** a trade the strategist proposes, waiting for its trigger.
- **Armed:** the trigger held for 2 minutes, so the idea is ready to be traded.
- **Card:** the trade's stop, targets (T1, T2) and time limit.
- **Gate:** a trigger condition that is not a price level (futures OI, breadth, ADX).
- **Normal move:** the desk's figure for how far Nifty usually moves in 15 minutes.
- **Trend day / other day:** 8, 9, 15, 29 Oct had one long move through the session. 14, 26, 27, 28, 30 Oct did not.

---

## 1. The short answer

1. **The desk reads direction fine on trend days and then talks itself out of the trade.** It proposed 62 ideas on the four trend days and
   never once changed direction. It entered on only one of them.
2. **Most of that talking is based on numbers that are wrong or do not apply.** Passes lean on a comparison that means nothing, on stops and
   targets written for the wrong moment, and on a futures-OI belief the data does not support.
3. **Fixing the numbers will not by itself make money.** I re-ran every armed idea with corrected cards. Taking all of them still loses, in
   every setting I tried.
4. **The result depends on the kind of day.** On trend days nearly every version makes money. On other days nearly every version loses. No seat
   is asked "what kind of day is this?", and that is the biggest thing missing.
5. **The agents have not shown a directional edge yet.** When they pick a side, it is the side of VWAP 99% of the time. Over 125 days,
   following the side of VWAP earned about nothing.

So Phase 1 has two goals: make the desk decide on honest numbers, and then find out, on days we have not looked at, whether it has an edge
worth a rebuild. It is not "21 fixes and then it is profitable".

---

## 2. Where the trades get lost

| Stage | Count | What happens |
|---|---|---|
| Ideas proposed | 183 | A typical idea lives 5 minutes (the median) |
| Armed | 40 | 143 never arm |
| Reached the head trader as enterable | 22 | 18 die first, most killed by the strategist within minutes |
| Head trader says ENTER | 8 rounds | Nearly every pass cites the card or POP |
| Filled | 5 | 3 of 8 refused at the last step |

The same pattern holds on the big moves. Of the 15 large moves, 12 had an enterable idea in front of the head trader at some point, and only
1 was entered in the move's direction. So the desk finds the setups. It loses them at the end.

The older runs agree. On the live 30 Oct, 5 gated ideas never armed, and the one winner (+₹3,536) had a single price condition.

---

## 3. The issues

### Issue 1. The head trader decides on a comparison that means nothing

**What happens.** Almost every pass says "win rate needed X against POP Y".

**Evidence**
- This comparison appears in 31 of the 32 passes made with an enterable idea on the table.
- POP sits at about 46-48 for almost any trade.
- The risk officer's NO_GO uses it too: 57 of 71.
- The win rate needed did not predict results across the 40 armed ideas:

| Win rate needed | Ideas | Average per lot |
|---|---|---|
| 50 or less | 10 | +₹39 |
| 50 to 60 | 12 | +₹129 |
| 60 to 75 | 13 | -₹547 |
| Over 75 | 5 | -₹9 |

**Root cause**
- POP asks whether the trade is in profit at 15:15 if the market has no direction (`desk/strategies.py:312`). That is close to a coin flip for any
  near-the-money trade.
- Win rate needed asks a different question, stop or T1 first. It also ignores time-outs, T2 and the trail, and those decide many real results.
- `TARGET_MOVE_PTS` comes from an old expiry-profit rule (`desk/strategies.py:321`), yet about 80 passes cite target or expected moves that the trade is not managed to.

**Proposed fix**
- Remove POP and `TARGET_MOVE_PTS` from every agent's packet. Python can keep them for its records.
- Show three outcomes instead: hit T1, hit the stop, or time ran out, with what each pays. Measure them from real history. For example, over 125 days
  with a stop of 1 real move and T1 of 1.5, in 45 minutes: T1 first 26%, stop first 45%, neither 30%.
- Label this as a baseline with no view on direction, not a forecast.

### Issue 2. The desk's "normal move" is too big, and its expiry clock is wrong

**What happens.** Stops sit too far away, so each lot risks more and more cards fail. Targets are rarely reached in the time limit.

**Evidence** (normal 15-minute move at 11:00, as a multiple of that day's real figure)

| Day | 8 | 9 | 14 | 15 | 26 | 27 | 28 | 29 | 30 |
|---|---|---|---|---|---|---|---|---|---|
| Desk today | 1.35 | 2.21 | 1.15 | 1.59 | 1.65 | 2.79 | 1.48 | 1.85 | 1.49 |
| Proposed | 1.04 | 1.77 | 1.03 | 1.25 | 0.99 | 1.14 | 1.21 | 1.51 | 1.30 |

Vol called SELL_PREMIUM on 25 of its 41 reads on 26 Oct and 14 of 27 on 27 Oct, close to expiry, against 0 or 1 a day on 8, 9, 14, 15 and 30 Oct.
6 of the 7 armed credit-spread ideas came on 26-28 Oct, and all 7 lost when simulated (-₹3,028 in total).

**Root cause**
- `move_pts` spreads a full year's implied volatility over market minutes (`desk/card.py:84`). But 33.5% of the variance over 125 days happens overnight. That alone
  inflates the figure by about 1.23 times, and implied volatility usually sits above realised as well.
- `year_fraction` counts calendar hours including nights and weekends (`desk/features/options.py:75`), so IV looks too high in the last day or two
  before expiry.

**Proposed fix**
- Normal move = a blend of the last 10 days' real 15-minute move and today's so far. This is the "Proposed" row above. It is better but not perfect (9 Oct is still 1.77).
- Count time to expiry in trading time for IV, VRP and any theta the agents see.
- Keep the implied figure for pricing options only.

### Issue 3. The card is written for the wrong moment

**What happens.** A card is written while the idea waits, and it is out of date by the time it matters. An idea that triggers on a move has already
used up part of the distance to T1.

**Evidence**
- 197 of 257 risk-officer cards (77%) were for ideas that never armed. Only 49 were written at or after arming.
- 8 Oct i7: the card needed 49.3% when written and 95.2% when the head trader read it, minutes later. T1 was then 7.78 points away and the stop 96.44.
- On 55% of armed ideas, T1 was closer than the stop.
- The risk officer spotted this itself: "card is priced off spot, not the trigger".

**Root cause**
- Levels are fixed as prices when the card is written, and priced from spot at that time, not from where the trade would really be entered.
- The strikes move while the levels stay. Most legs are "ATM plus steps", so they follow spot each minute. 8 Oct i7 was built on the 22400 put and offered on the 22350.
- Only agents can set levels, and they do it early.

**Proposed fix**
- Python sets the stop and targets at arming, from the entry price and the corrected normal move: the nearest real level beyond one normal move, else a set
  number of normal moves.
- The strike is fixed at arming, so what the head trader sees is what gets filled.
- The risk officer is called only for armed ideas. It may adjust within limits or say NO_GO, for a reason other than POP.

**Warning.** Correcting cards is not a profit source on its own (see Issue 6). Stop and target settings will be chosen from the 125-day table and then tested on
new days, not picked from these 32 ideas.

### Issue 4. The futures-OI rule locks the desk out, and the data does not support it

**What happens.** The desk keeps saying "covering, not fresh longs" and waits for futures OI to rise.

**Evidence**
- 50 ideas had a futures-OI gate and only 2 armed (4%). Ideas with only a price trigger: 15 of 61 (25%).
- 46 of those 50 gates were set at or near the day's extreme so far. Only 11 were ever true while the idea was alive.
- 198 of 304 passes mention OI or covering.
- The belief looks backwards on these days. Next 60 minutes on the side of VWAP, leaving out the rollover days 26-28 Oct:

| When | Readings | Right | Average |
|---|---|---|---|
| Futures OI falling | 272 | 69% | +20.4 pts |
| Futures OI rising | 58 | 43% | -23.0 pts |

  This is thin: only six days are in the test, and the rising readings come from just 2 of them. It does not prove covering is better. It does remove the case for making it a veto.
- On all three up-trend days (9, 15, 29 Oct) the label read SHORT_COVERING for the entire session. It said nothing during the day.
- Ideas whose price condition came true but a gate held them back, as a plain ATM option held 90 minutes: trend days 16 ideas, +₹28,305. Other days 10 ideas,
  -₹5,441. These ideas overlap, so the rupees are not additive, but the direction is clear.

**Root cause**
- The strategist's prompt tells it to compare an on-the-day % with a number from today's range (`desk/agents/prompts.py:213-215`). Agents may only copy numbers, so they copy the day's
  extreme, and the idea can arm only if OI makes a new extreme.
- "Short covering is not a reason to skip" is in the strategist's prompt only (`prompts.py:222`). The devil and the head trader never see it.
- The belief feeds itself. On 15 Oct, a +326 day, the strategist copied -1.24 (the day's best reading) as a gate at 09:31. The head trader took it up as "my -1.24 gate" and kept citing it round
  after round, with OI at -2.59 to -2.91, even on ideas that no longer carried that gate. The desk made no trade that day.
- Near rollover the number itself is false, because it uses the front contract only (`desk/snapshot.py:115`, F34).

**Proposed fix**
- Triggers are price levels only. OI, breadth and ADX stay as things to weigh, never conditions.
- All seats get the same rule on covering. Futures OI uses all contracts, as the morning brief already does.

**Warning.** Gates did keep some losing trades out on other days. This fix must be tested together with Issue 6, or it just adds trades in chop.

### Issue 5. Armed ideas are killed within minutes, mostly by the desk's own objection loop

**What happens.** An idea arms, the devil attacks its card, the strategist replaces it with the same trade, and the new one starts waiting again.

**Evidence**
- Median life of an idea is 5 minutes. An armed idea's is 2 minutes.
- 33 of the 35 armed ideas that were not entered were killed or replaced by the strategist.
- 66 of 73 replacements kept the same direction, family and thesis.
- 107 of 167 kill or replace replies were woken by a devil objection. 100 cite the card or POP. More say the direction was right (80) than wrong (45), by keyword count.
  Typical text: "My BEAR calls were paid ... but i7 is dead".
- 61% of strategist replies produce neither an idea nor a kill.
- The devil rarely stands down (166 of 177 replies at MED or HIGH conviction), and its evidence is mostly OI, POP and target moves. 122 of its 177 calls were on ideas that never armed, and 34 on ideas already dead.

**Root cause**
- The strategist cannot fix a card except by replacing the idea, so replacing is what it does.
- A devil objection wakes it at once (`desk/agents/conductor.py:627-628`), even though it often cannot see the objection's text (274 replies dropped, F5).
- Nothing protects an armed idea until the head trader has ruled.

**Proposed fix**
- Once armed, an idea can end before the head trader rules only if its invalidation holds. Strategist replies wait until the round is over.
- The devil runs once per armed idea, and its objection goes to the head trader. It no longer wakes the strategist.
- Issues 1 and 3 remove the usual reason for killing, since levels are no longer the strategist's job.

### Issue 6. The desk cannot tell a trend day from chop (the real money)

**What happens.** The same behaviour makes money on one kind of day and loses on the other, and nothing in the desk reacts to which day it is.

**Evidence** (S3/S6 armed ideas entered 3 minutes after arming; 116 blind setups from F36)

| Test | Trend days | Other days |
|---|---|---|
| Desk's own cards and exits | +₹6,381 (15 ideas) | -₹10,485 (17) |
| Corrected card, stop 1 / T1 1 | +₹5,676 | -₹6,233 |
| Corrected card, stop 1.5 / T1 1.5, 90 min | +₹12,995 | -₹22,195 |
| Plain ATM option held 90 minutes | +₹20,185 | -₹30,813 |
| 116 blind setups, ATM option | +₹31,422 | -₹45,297 |

Direction tells the same story.
- Sampling evenly every 5 minutes, the agents earned about +6 points in 30 minutes, against about ₹160 of round-trip cost, which is about 5 points. So they roughly pay their costs.
- Price and the strategist took VWAP's side in 558 of 566 directional calls.
- Over 125 days the side of VWAP was right 51% of the time for +0.9 points in 60 minutes.

There may be a usable signal, known at the time. Trend-label flips so far, at the moment of arming (or of the trigger):

| Flips so far | Armed ideas, desk's cards | 116 blind setups |
|---|---|---|
| 0-3 | +₹3,614 (16) | +₹11,232 (50) |
| 4-6 | -₹2,394 (5) | -₹19,171 (21) |
| 7 or more | -₹5,324 (11) | -₹5,936 (45) |

By 11:00 the flips were 1, 3, 1, 5 on the trend days and 11, 7, 9, 4, 10 on the others.

**How far to trust this.** I chose these bands after seeing these same nine days, so this is a promising idea and not a result. The 125-day spot check is only mildly supportive: side of VWAP
with 0-1 VWAP crosses so far +6.9 points, with 4 or more -1.4, and not firm when counted by day.

**Root cause**
- Every seat asks "which way?". None asks "is this a day that follows through?".
- The label flips are treated as alarms (they wake people) rather than as information.

**Proposed fix**
- Python adds a plain chop reading to every packet: label flips so far, VWAP crosses so far, range against the normal move.
- First as information only. Then test a rule on replay (for example, no new breakout entries above a set count).
- It becomes a rule only if it holds on days not used to design it.

### Issue 7. The head trader is asked too often and decides too slowly, and entries fail at the last step

**Evidence**
- 276 of 318 head-trader calls (87%) had nothing to enter, and 266 of those were flat.

| Why it was asked | Calls | With something enterable |
|---|---|---|
| Spot crossed a level | 84 | 0 |
| Trend or vol label changed | 75 | 6 |
| Lead escalated | 57 | 6 |
| Heartbeat | 28 | 0 |
| Idea armed | 42 | 30 |

- From arming to a decision takes 3 minutes (median), up to 14. By the first arming, 44% of the move has usually gone (measured with hindsight).
- 3 of 8 ENTER rounds were refused at the end: over the limit by ₹49 (28 Oct), the credit moved (27 Oct), and the offer had changed (9 Oct). The 28 Oct round still logs as a plain ENTER.
  On 9 and 27 Oct the head trader's next packet did not mention the refusal.
- 53 of its replies were rejected over a number, and the decision flipped on the retry 4 times, twice from pass to ENTER.
- The lead takes 23% of agent time (691 calls, about 77 a day). It changed a plan status in 71% of updates. Its brief is named in 14% of the head trader's reasoning, by a rough text count.

**Root cause**
- Any change of label or level asks for a full round, whether or not there is anything to decide.
- Every round waits for a refresh, the lead and the devil.
- The final checks compare against a price that is minutes old, and nothing reports a refusal back.

**Proposed fix**
- Ask the head trader only for an enterable idea, an open-position event or a manager's rec. A level or label change wakes the strategist instead.
- Keep the 30-minute heartbeat, without the lead and devil calls.
- Python writes the facts for a round. Test dropping the lead's per-round brief by re-asking saved packets with and without it. The lead keeps the plan and runs on a timer.
- At fill: a small tolerance on the per-lot limit, re-offer rather than refuse if the price moved, tell the head trader, and log it plainly.
- Blank a bad number in the head trader's text and keep the decision (F29).

### Issue 8. Exits: the trail is wrong, but it is not the main lever

**Evidence**
- Two of the five real trades closed on the 40% trail, 9-10 minutes after entry, on ordinary moves.
- The five trades made +₹981. Held a plain 45 minutes they would have made about +₹2,650, though on only five trades.
- A trail measured in market points beat the 40% rule in 3 of 5 settings and lost in 2, by small amounts.

**Root cause**
- The trail is 40% of the peak in rupees (`desk/card.py:237`), with no relation to how far the market normally moves.
- Holding longer helps on trend days and hurts on others, as Issue 6's table shows. So no exit rule fixes this alone.

**Proposed fix**
- Base the trail on the corrected normal move, because it is simply more correct.
- Do not tune exits further until Issue 6 is answered.

### Issue 9. Messages and plumbing

These are wrong under any design. They are low risk and make later tests cleaner.

| Problem | Count | Cause | Fix |
|---|---|---|---|
| Told to answer messages they cannot see | 274 dropped | Inbox keeps only the last few | Send the text with the request (F5) |
| Reviews cut to 200 characters | Every seat | `desk/agents/mesh.py:76` | Show the whole review (F1) |
| Opening watches never go live | 104 stuck | They wait for an approval the head trader has no field for | Switch them on (F3) |
| Duplicate and replaced watches | 552 / 729 | Follows from the above, plus a cap of 3 | Fix F3, count trade watches separately (F27) |
| Hypotheses thrown away | 64 | Memory shown in one shape, reply needs another | One shape (F6) |
| A correct "fell by 237315" blanked | Recurring | The check rejects the size of a negative | Accept it (F23) |
| Exit level moved from 23000 to 23500 | 30 Oct | Watch reads "biggest wall" live (`desk/watches.py:66`) | Fix the level when set (F28) |
| Rounds on ideas that just died | 30 Oct, others | No re-check before asking | Cancel or re-aim (F10) |
| Prompt says long replies are rejected | All seats | The rule was removed from the code | Fix the text (F14) |

---

## 4. The order I propose

One step at a time, with your OK on each, replay-tested before the next. Paper only.

| Step | What | Why here |
|---|---|---|
| 0 | Test bench: fetch more days, set the scoreboard (section 5), re-ask saved packets with POP or the lead's brief removed | So every later step is judged the same way, including on days not used to design it |
| 1 | Plumbing (Issue 9) | Safe, and cleans up the measurements |
| 2 | Honest numbers (Issues 1, 2, OI on all contracts) | Everything else depends on them |
| 3 | Card at arming, strike fixed, risk officer on armed ideas only (Issue 3) | Removes the main reason for passing and killing |
| 4 | Price-only triggers, protected armed ideas, devil once per armed idea (Issues 4, 5) | Changes how many trades happen. Test with and without step 6's reading |
| 5 | Ask the head trader only when there is a decision; fix the last step (Issue 7) | Speed and cost |
| 6 | Chop reading, then its rule if it holds up; trail fix (Issues 6, 8) | The money question |
| Then | Decide on the mesh rebuild, using the results | The rebuild is justified only if the desk's judgment shows value |

**Honest expectation.** After steps 2-5 the desk should trade more and make more sensible decisions, and it could lose more on chop days until step 6 is proven.

---

## 5. How we judge it

Same nine days, old against new, **and at least 20 new days** covering down days and chop, since these nine lean up.

| Measure | Today | Aim |
|---|---|---|
| Armed ideas that reach the head trader | 22 of 40 | Nearly all |
| Head-trader calls with something to decide | 13% | Most |
| Arming to fill (median) | 4 minutes | 2 or less |
| ENTER refused at the last step | 3 of 8 | Rare, and always reported |
| Normal move against the real one | 1.15 to 2.79 times | About 1 to 1.5 |
| Trend days | 1 of 4 entered; about +₹900 | Entered and profitable |
| Other days | About break-even by not trading | Loss clearly smaller than trend-day gains |
| Head trader's choices | Not shown to add value | Beats "take every armed idea" on the same cards |

**Stop rule.** If the desk's choices do not beat "take every armed idea" on new days, the agents' judgment is not adding value, and that must be faced before spending on a rebuild.

---

## 6. Left out of Phase 1, and why

- **Greeks on cards (F42, F43).** Reasonable, but nothing shows they would change a decision, and theta must wait for the clock fix. Later.
- **The "stale reply kills an armed idea" fix as a headline item (F26).** Only 3 of 35 armed ideas show it clearly. The larger problem is Issue 5. The protection in Issue 5 covers this too.
- **Long options instead of spreads.** The earlier finding is not stable. With identical signals, the option did better with tight stops (-₹557 against -₹7,924) and slightly worse with wide ones (-₹15,296 against
  -₹13,805). Stop defaulting by reasoning about POP, and measure it.
- **Removing seats.** The logs raise questions, but I have not tested any seat's removal. Phase 1 cuts their calls by rule and tests before removing anything.
- **Sizing.** All 12 ENTER replies said ONE lot, and the risk officer said ONE on 251 of 255 replies. That is fine until there is an edge to size.
- **Volume profile** (parked by you), the tick engine, the menu and the whiteboard (the proposal).

---

## 7. Corrections to my earlier documents

- **"Passed ideas would net -₹8,999."** That method closed each trade at T1 and at the time limit regardless of profit, and often used a later strike than the one on offer at arming. With the desk's real exit logic and strikes as of arming, entered 3 minutes later:
  **-₹6,418 for the 35 passed**, and -₹5,221 for all 40. The conclusion stands: taking everything does not pay.
- **"The card decides" (F48) is only partly right.** The desk also passed on good cards, on 26 Oct i15 three times at 47.1, 43.0 and 38.4, citing target moves and noise.
- **"Fix the numbers first" stands**, but I implied it might be enough. It is not. The evidence above says day type matters more.
- **"Long options beat spreads" (F36)** is not stable (section 6).

---

## 8. How far to trust all this

- **Nine days, most of them up.** Treat rupee figures as direction and rough size, not as rates.
- **Ideas overlap.** Several chase the same move, so totals are not independent trades.
- **Thresholds were chosen after seeing the data** (Issue 6 especially). New days are the real test.
- **Simulated fills.** Synthetic bid/ask. My simulator uses 1-minute bars where the desk checks every 10 seconds, and it does not copy the manager's or head trader's actions. Run from the real entry times, it differs from the 5 real trades by ₹51 to ₹278 on three,
  and by ₹409 and ₹1,133 on the two where a tightened stop or a head-trader exit changed the result. So read any one trade's rupees loosely. As a total, the 5 real trades made +₹981 against +₹1,197 simulated (entered 3 minutes after arming).
- **Replays use DeepSeek in every seat**, with no memory between days. A Claude head trader might differ, and only 30 Oct used the real morning brief.
- **Keyword counts are rough**, such as "cites POP" or "says direction was right".
- **I re-asked no models for this review.** It is all from existing logs and price data, so nothing here proves what a seat is worth.

---

## 9. Decisions I need from you

1. **Triggers: price levels only?** I recommend yes (Issue 4). The alternative is keeping gates with a Python check that they are realistic, which keeps the flawed OI belief alive.
2. **More data: fetch about 20 more expiries of options?** About 130 Upstox calls per expiry, about 2,600 in all, paced under the limit. This gives roughly 100 days for Python-only tests and new days for replays. Replays cost about $1 a day.
3. **Re-ask test on saved packets?** Under $1 of model calls, to see whether decisions change with POP or the lead's brief removed.
4. **Start with step 0 and step 1?**

---

## Appendix: where the evidence is

Scripts and their saved output: `data/replay_harness/v2/phase1_review/` (gitignored, read-only against the runs). `sim.py` runs the desk's own `desk.card.manage` on real 1-minute prices.

| Script | What it covers |
|---|---|
| `a1_logs` | Log events and rejects by seat |
| `a2_ideas` | Life of all 183 ideas |
| `a4_rounds` | Every head-trader call and every decision with an enterable idea |
| `a5_seats` | Risk officer, devil, lead, packet sizes, latency |
| `a7_wakes` | Wake reasons, replacements, how armed ideas ended |
| `a9_cf` | Armed ideas on real exit logic, corrected cards, simple holds |
| `a10_yard` | Normal-move forecasts and the three-outcome table (125 days) |
| `a11_dir`, `a12_verify` | Direction sampled evenly; agents against VWAP, checked from their own packets |
| `a13_more` | Chop readings at arming; agents' stance as a filter; 125-day VWAP test |
| `a14_flow` | Gates, time from event to fill, retries, NO_GO reasons |
| `a15`, `a16` | Futures-OI test, card and devil waste, gate origins, big-move funnel, older runs |
