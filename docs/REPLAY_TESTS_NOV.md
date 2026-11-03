# Multi-day replay tests (running file)

Started 2 Nov 2026. Purpose: test whether the desk works as intended and is data and outcome driven,
and test the assumptions in [MESH_REDESIGN_PROPOSAL.md](MESH_REDESIGN_PROPOSAL.md) on real days
before any spec or code. **No desk code is changed.** Findings continue the numbering of
[SIM_REVIEW_30OCT.md](SIM_REVIEW_30OCT.md) (F30 onward).

## Setup

- **Days.** The last five sessions: 26, 27 (monthly and weekly expiry), 28, 29, 30 Oct. Plus four days
  clear of the monthly rollover and of expiry days, at Sidhant's suggestion: 8 Oct (down trend), 9 Oct
  (recovery), 14 Oct (quiet chop), 15 Oct (up trend).
- **Tooling, all gitignored:** `data/replay_harness/v2/`
  - `fetch_hist.py`, `histclient.py`: past days from Upstox, expired contracts included, paced for
    the rate limit.
  - `run_day.py`: runs `scripts.run_desk` unchanged. **The clock runs 1:1 with real time while any
    agent call is in flight**, so agent thinking costs market time as it does live. The 30 Oct review
    froze the clock during most calls.
  - `brief_day.py`: the morning brief as of 08:45, written by DeepSeek. The 30 Oct replay uses the real
    Opus brief of that day.
  - `study.py`: Python-only tests, no model calls. Full output in `runs/study_5days.txt`.
  - `runs/dDD`: full replays (`calls.jsonl` has every prompt and reply). `runs/dryDD`: the same day
    with no models, for its features.
- **Every seat DeepSeek, effort high.** Bid/ask is synthetic (about 0.25% of price) as in the 30 Oct
  replay. Each day starts with no desk history.
- **Sample warning.** Five days, four of them closing up, is a small sample. Treat these as strong hints
  and bugs found, not as proven rates.

---

## Findings from the Python-only study (five days, no models)

### F30 (A). The desk's ATM IV is inflated near expiry, so VRP and every yardstick built on it are wrong
`year_fraction` (`desk/features/options.py:75`) counts calendar hours to expiry. With a few hours left
on the last day, the same premium solves to a much higher IV.

| Day | Hours to expiry | ATM IV | VIX | VRP shown |
|---|---|---|---|---|
| 26 Oct | 29 | 23.2 | 17.6 | +8.2 |
| 27 Oct (expiry) | 5 | 31.6 | 16.8 | +16.3 |
| 28 Oct | 149 | 16.0 | 16.5 | +1.9 |
| 29 Oct | 125 | 13.9 | 15.7 | -0.3 |
| 30 Oct | 101 | 13.1 | 15.4 | -1.1 |

- So VRP reads "premium is rich" on 26-27 Oct mostly because of the clock. Vol's whole sell/buy
  premium read, the desk's SD, MOVE triggers and card noise all use this number.
- The weekly drift is the same effect in smaller size: IV sinks when a weekend sits in the calendar
  time and rises into expiry.
- Fix direction: measure time in trading variance, not calendar hours (overnight and weekends count
  for little). To be tested.

### F31 (A). The desk's "normal 15-minute move" overstates the real one on every day tested
`noise_pts` spreads the whole annual IV over market minutes. It ignores that part of the variance
happens overnight, and that IV usually sits above realised.

| Day | Desk's normal 15m (pts) | Real 15m st.dev (pts) | Overstated by |
|---|---|---|---|
| 26 Oct | 66.1 | 38.4 | 1.72x |
| 27 Oct | 90.7 | 32.3 | 2.81x |
| 28 Oct | 45.8 | 36.3 | 1.26x |
| 29 Oct | 40.0 | 22.5 | 1.78x |
| 30 Oct | 38.0 | 23.9 | 1.59x |

Consequences:
- The rule "the stop must be beyond one normal move" really demands 1.3 to 2.8 real moves, so stops
  sit far away and lose more per lot.
- T1 is set in the same units, so it is rarely reached in the time limit (F32).
- MOVE (0.5 of a day's SD) needs a larger move than intended.

### F32 (A). In 45 minutes, "neither target nor stop" is the most common outcome
From every minute 09:45-14:30, with stop 1 and T1 1.5 normal moves: **neither was hit 56-58% of the
time** over the five days, and 71-89% on 26-27 Oct.

Stop 1 / T1 1.5, what happened (formula says T1 first in 40% of decided cases):

| Direction | T1 first | Stop first | Neither | T1 share of decided |
|---|---|---|---|---|
| Long | 20.5% | 22.0% | 57.6% | 48% |
| Short | 8.0% | 36.1% | 55.9% | 18% |

- The direction gap is these days' upward lean, not an edge.
- So a card's real result is usually its time-limit exit, an outcome `win_rate_needed` ignores.
- **Correction to the proposal (section 7).** "T1 before stop" alone is not enough. Honest odds must
  use realised volatility rather than IV, and must show all three outcomes: T1, stop, or time-out,
  with what each pays.

### F33 (A). POP overstates the win rate of a bought option
Real ATM options bought every 5 minutes, 09:45-14:30, and held to 15:15 (net of spread and costs):

| | n | Win | Average per lot |
|---|---|---|---|
| Calls | 290 | 61.4% | +₹1,376 |
| Puts | 290 | 10.3% | -₹2,690 |
| Both | 580 | 35.9% | -₹657 |

- The desk shows POP 46-48 for all of them. The average of calls and puts removes the direction of
  these days and comes to about 36%: holding to the flat loses more often than POP says.
- Direction dominated: 29 Oct calls won 100% of the time and puts 0%. That is the case for F21: POP
  says nothing about the trade, and direction is the real question.

### F34 (A). The front-month futures OI signal is false around the monthly rollover
`FUT_OI_CHG_PCT` uses the front contract only (`desk/snapshot.py:115`), while the morning brief
already uses all contracts for this reason.

| Day | At 15:15, front only | At 15:15, all contracts | Desk's label |
|---|---|---|---|
| 26 Oct | -16.0% | **+6.5%** | LONG_UNWINDING in the morning, on a +229 point day |
| 27 Oct | -41.1% | -6.2% | LONG_UNWINDING for 243 minutes |
| 28-30 Oct | matches | matches | |

- 26 Oct has the opposite sign. This label is a vote in the trend score (`REGIME.TREND_VOTES`) and is
  read by price, the strategist and the head trader.
- 28 Oct, the day after expiry, reads +5% on the Nov contract and SHORT_BUILDUP for 292 minutes on a
  flat day. Part of that may be positions rolled from October, which the brief excludes for 3 days.
  Not yet checked.

### F35 (A). The trend label flips far more than the desk's filter can handle
Trend label changes in a day:

| Day | Raw | Today's rule (3 min) | 5 min | 5 min + no return in 15 |
|---|---|---|---|---|
| 26 Oct | 29 | 13 | 9 | 7 |
| 27 Oct | 30 | 10 | 6 | 6 |
| 28 Oct | 27 | 7 | 7 | 7 |
| 29 Oct | 7 | 3 | 1 | 1 |
| 30 Oct | 30 | 16 | 10 | 10 |

**Correction to the proposal (section 8).** I claimed a buffer "alone removes" regime-flicker rounds.
It removes about 40%. The label stays noisy because its inputs are, and some inputs are wrong (F34).
A regime change should simply not trigger a head-trader round on its own.

Level crosses with a buffer (0.2 moves, 2 min) against today's 3-minute rule: previous day's high on
27 Oct 13 → 6, opening-range high 9 → 6; most other levels change little. Helpful, not decisive.

### F36 (A). Candidate setups taken blindly lose money
Every trigger taken, no judgment: stop at the level less one normal move, T1 1.5x the stop distance,
45 minutes, real option prices.

| Setup | n | T1 / Stop / Time-out | Long option total | Spread total |
|---|---|---|---|---|
| Previous-day high/low break | 8 | 3 / 1 / 4 | **+₹5,886** | -₹468 |
| Wall break | 2 | 1 / 1 / 0 | -₹391 | -₹882 |
| OR break | 12 | 1 / 3 / 8 | -₹1,922 | -₹5,059 |
| Break and retest (wall) | 2 | 0 / 1 / 1 | -₹420 | -₹827 |
| VWAP reclaim/loss | 8 | 1 / 1 / 6 | -₹4,387 | -₹4,315 |
| Failed OR break | 6 | 0 / 2 / 4 | -₹5,196 | -₹3,680 |
| Trend pullback | 18 | 0 / 1 / 17 | -₹5,909 | -₹7,651 |
| Break and retest (OR) | 5 | 0 / 1 / 4 | -₹5,961 | -₹4,817 |
| **All** | 61 | 6 / 11 / 44 | **-₹18,299** | **-₹27,700** |

- **Correction to the proposal (sections 2, 6).** A menu is not an edge by itself. It is a way to
  describe trades. Any edge has to come from choosing among them, or from better rules.
- Stops and T1 here use the inflated noise of F31, and 44 of 61 ended in a time-out, so these results
  partly reflect that flaw. Retest after correcting it.
- The sample is too small to rank setups. n is 2 to 18.
- In this test the long option beat the spread overall.

---

## Replays

See the findings below and the final report at the end.

---

## Update: the same study on nine days (the five above + 8, 9, 14, 15 Oct, clear of the rollover)

Full output: `data/replay_harness/v2/runs/study_9days.txt`. This revises the five-day numbers above.

**The moves.** Four of the nine days had one long trend through most of the session. These are the days
a desk should make its money:

| Day | Main move | Net |
|---|---|---|
| 8 Oct | 09:16-15:07 **-377** | -367 |
| 9 Oct | 09:24-14:18 **+276** | +206 |
| 14 Oct (quiet) | 09:48-13:14 -194 | -93 |
| 15 Oct | 09:22-13:37 **+367**, then -126 | +326 |
| 26 Oct | +310, -163, +181 | +229 |
| 27 Oct (expiry) | +162, -182, +130 | +41 |
| 28 Oct | -158, +276 | +21 |
| 29 Oct | 09:22-14:55 **+265** | +246 |
| 30 Oct | 10:16-12:55 +204 | +89 |

**F30 holds and is isolated.** On the October days, 100-125 hours from expiry, ATM IV is 12.9-13.5 against
VIX 14.5-14.7 and VRP -1.4 to +0.6: normal. The large readings (VRP +8.2, +16.3) appear only on 26-27 Oct,
near expiry. So this is an expiry-time problem, and it recurs every week to some degree.

**F31 holds on all nine days.** The desk's normal 15-minute move is 1.26x to 2.81x the real one, and
1.27x to 1.80x even on the calm days (8 Oct 1.32, 9 Oct 1.80, 14 Oct 1.27, 15 Oct 1.39). This is
structural, not a rollover effect.

**F32 holds.** Over nine days, stop 1 / T1 1.5: neither was hit 49-53% of the time. With the upward lean
reduced, T1's share of decided cases is 36% long and 29% short, against the formula's 40%: T1 comes a
little less often than a driftless formula says.

**F33 revised.** Calls won 46.9% (average +₹52), puts 26.4% (average -₹1,365), 36.6% together. POP's
46-48 still overstates the average, though calls alone sit close to it on this wider sample.

**F34 holds and is isolated.** On the October days front-only and all-contract OI agree within about half
a point, except 15 Oct at the close (-4.5% vs -3.4%). The large distortion is confined to the days
around the monthly rollover.

**F35 refined: the label is a good read of what kind of day it is.**

| Day | Raw label changes |
|---|---|
| Trend days: 8 Oct, 9 Oct, 15 Oct, 29 Oct | **6, 5, 3, 7** |
| Others: 14, 26, 27, 28, 30 Oct | **32, 29, 30, 27, 30** |

The label is stable on trend days and flips constantly on the others. So flipping is itself information:
a high flip count says chop. It may also be a usable signal as the day goes on (not yet tested: this
compares whole days, known only at the close).

**F36 revised, on nine days, 116 triggers.** Taken blindly, every setup still totals less than zero on
spreads, and the whole set loses on long options too.

| Setup | n | T1 / Stop / Time-out | Long option total | Spread total |
|---|---|---|---|---|
| Previous-day high/low break | 14 | 5 / 3 / 6 | **+₹6,056** | -₹2,081 |
| OR break | 17 | 3 / 3 / 11 | **+₹5,546** | -₹3,204 |
| Trend pullback | 40 | 3 / 2 / 35 | -₹1,143 | -₹11,506 |
| Break and retest (OR) | 8 | 1 / 1 / 6 | -₹2,070 | -₹3,721 |
| Break and retest (wall) | 5 | 0 / 1 / 4 | -₹2,980 | -₹2,418 |
| VWAP reclaim/loss | 13 | 2 / 1 / 10 | -₹5,015 | -₹5,824 |
| Failed OR break | 7 | 0 / 3 / 4 | -₹6,608 | -₹4,689 |
| Wall break | 12 | 1 / 5 / 6 | -₹7,662 | -₹6,314 |
| **All** | **116** | **15 / 19 / 82** | **-₹13,875** | **-₹39,756** |

- **Long options beat the spreads in total (-₹13,875 vs -₹39,756) and in five of the eight setups.** The desk's
  strategist has mostly proposed S3 spreads. Worth testing directly.
- **82 of 116 end at the time limit**, so the 45-minute limit and inflated targets may matter more than
  the choice of setup. To retest with the real volatility of F31.
- The wall break, which made the live desk's +₹3,536 on 30 Oct, totals -₹7,662 here (T1 once, stop five
  times). One good trade did not make it a good rule.
- n is still small per setup, and no costs of being late or of bad fills are included beyond the spread.

---

## Findings from the running replays (replays not finished; 10:52 real time)

### F37 (A). On a clean trend day the desk passes on a "covering, not fresh longs" argument and a number it does not trade to
29 Oct (replay at 12:30, spot up from 22691 to about 22860, on the way to 22937). All rounds NO_TRADE.
- 11:43 head trader: "5/5 trend votes ... are cover-funded, not new longs". 12:12 the same. The live idea
  i5 is held back only by a gate on futures OI (`PX.FUT_OI_CHG_PCT > -0.85`, reading -0.92 to -1.09).
- The same rounds call the devil's objection unanswerable: `TARGET_MOVE_PTS` 392.89 against
  `OC.EXPECTED_MOVE` 301.9. That target is the S3 family's 65%-of-expiry-profit rule, which the trade is
  not managed to on a card (T1, T2, trail and time limit are). A number that does not apply is deciding.
  This is the same flaw as POP (F21) and was also noted on 29 Oct (run5, P9).
- Short covering as a veto was recorded as P9 on 29 Oct, and the strategist's prompt already says it is
  not a reason to skip. It still rules here, through the idea's own OI gate and the head trader's reading.

### F38 (A). A sound entry is blocked at the last step by a limit the card had passed, and the log reads as a success
28 Oct 10:21: head trader ENTER i10 (S6 long 22500 PE, ONE lot) was blocked by the risk gate: "a lot loses
3049 at the stop (max 3000)". The idea passed at its offer price; a worse fill took it ₹49 over the limit.
- The result is no trade, with no note to the head trader. `run_desk request ...: ENTER` is logged with
  nothing to show the block; only the line above it does. Report tooling and any reader of that line will
  take it as filled.
- Whether the trade would have worked is a separate matter: spot was 22521, close to the day's low of 22498,
  and rose 276 points from 10:30. Here the block saved money.

### F30, in action
27 Oct 09:43: head trader ENTER i4 (S4 pin, selling premium), citing "VRP 19.32 ... ATM_IV 34.94" against VIX
17.08. Refused by the re-price check: a 2-minute decision moved the credit from 22.85 to 18.40, beyond the
10% tolerance. Agent lag and a false reading together.

### F39 (A). After T1, the trail takes a trade out on an ordinary wiggle (one case so far; watch for more)
9 Oct, the first trade to complete: i3, S3 22400/22600 CE, 1 lot, entered 09:38 at spot 22417. T1 touched
09:45, so the stop went to breakeven and the trail started. Closed 09:47 at +₹336 net: "gave back 40% of the
peak 601". That is ₹240 of allowed giveback on a spread earning about ₹14 a point, so about 17 Nifty points.
The real 15-minute move that day was about 20 points (F31). The day went up 276.

Holding the same spread (gross per lot, from real prices): 10:23 +₹1,007; 11:00 +₹1,440; 12:00 +₹416;
13:00 +₹1,511; 14:18 +₹3,019; 15:15 +₹2,460. The original stop 22336.92 was never touched.

The trail is a share of a small peak, in rupees, with no relation to how far the market normally moves. So
early on it sits inside noise. Compare the live 30 Oct winner, which ran to T2.

F39, second case: 9 Oct i4 (S6 22450 CE), entered 10:04, closed 10:14 at +₹517, "gave back 40% of the peak
1244". Both completed trades so far ended on this rule, 9-10 minutes after entry.

---

## 29 Oct, full day complete (first finished replay)

Spot +246 on the day: a +265 trend from 09:22 to 14:55. **The desk read it correctly and did not trade it.**

| | |
|---|---|
| Trades | **0** |
| Model calls | 289 ($0.54): lead 65, strategist 52, chain 41, vol 32, price 29, breadth 23, head trader 21, devil 14, risk 11 |
| Head-trader rounds | 18, all NO_TRADE. An enterable idea in only 1 of 21 calls |
| Ideas | 6, all BREAKOUT_UP S3. 2 armed, and each ended within 2 minutes of arming (i1 killed 09:42, i2 replaced 10:21) |
| Those two, if entered at arming | i1 +₹958 (T1), i2 +₹298 |
| Calls right after 30 min | price 79%, strategist 75%, chain 64% (averages +25, +28, +27 points) |
| Passes citing POP or the win rate | 12 of 21 |

**F40 (A). The strategist locked itself out with its own number.** All of i3-i6 carried a gate on
`PX.FUT_OI_CHG_PCT > -0.85`, and OI fell all day (-0.84 at best, -1.41 by 14:00). For four hours the desk's
only idea could not arm, and the head trader kept reporting that ("Flat by rule, not by mood"). A trend read
correctly by every seat was blocked by a threshold one agent copied from the packet. Nobody can overrule it:
the head trader has no way to act (F25), and "short covering" is the agreed reason (F37).

The close's lesson says it plainly: "Demanding FUT_OI build kept desk out: OI was negative all day". The
desk can see the mistake once the day is over, but nothing during the day prompts it to.

**F41 (A). A card's levels go stale while its idea waits, so an idea looks worst just when it arms.**
i2's risk card was written while spot was lower: "stop costs 1003.17 a lot ... win rate needed 56.6". It armed
at 10:18 with spot at 22814.95, and the same fixed levels now read: stop 115.93 points away, T1 only 20.94 away,
**win_rate_needed 94.9**, gain at T1 ₹91 for ₹1,700 at the stop. The head trader passed, citing exactly this, and
was right to on those numbers. The flaw is in the card: an idea that triggers on a move has, by construction,
used up its T1 distance by the time it arms. Levels need setting (or checking) at arming.

Also seen in that round: `PX.ADX_15M` read 10.09 with all five trend votes up, and it was called "a chop profile,
not a trend" during a +265 trend. Whether ADX_15M is useful intraday needs testing.

---

## Sidhant's three additions: greeks, volume profile, live tracking (tested 2 Nov)

Scripts: `v2/vp_live.py` (live websocket), `v2/vp_study.py`, `v2/vp_study2.py` (125 days of 1-minute data,
May-Oct 2026). Output: `runs/vp/`.

### F42 (B). Greeks are computed but barely reach anyone
Computed per strike (`desk/features/options.py`). Used in: `PNL_PER_PT` (net delta) on a card; an S1 exit (short
strike delta above 0.30); 25-delta skew; and the delta-based strike pickers in `desk/strategies.py`, which look
like leftovers from the removed grid (not confirmed). **No agent sees a position's or idea's gamma, theta or vega.**

### F43 (A). The textbook theta would mislead if simply shown
ATM call, per lot, from the desk's own numbers:

| Day | Hours to expiry | Theta ₹/calendar hr | Points/hr to pay it | ATM IV 09:45 → 15:00 | ₹ from IV change (vega) | In Nifty points | Spot move |
|---|---|---|---|---|---|---|---|
| 8 Oct | 125 | -35 | 1.05 | 12.86 → 13.63 | +540 | +16 | -235 |
| 9 Oct | 101 | -40 | 1.26 | 13.66 → 11.09 | -1,610 | -50 | +120 |
| 14 Oct | 125 | -39 | 1.12 | 13.82 → 13.23 | -419 | -12 | -132 |
| 15 Oct | 101 | -43 | 1.31 | 13.30 → 12.14 | -742 | -23 | +194 |
| 26 Oct | 29 | -145 | 4.54 | 24.44 → 20.42 | -1,355 | -42 | +210 |
| 27 Oct | 5 | -452 | 15.33 | 34.34 → 43.99 | +1,348 | +46 | +12 |
| 28 Oct | 149 | -45 | 1.37 | 17.21 → 15.31 | -1,440 | -44 | +72 |
| 29 Oct | 125 | -41 | 1.19 | 14.80 → 12.90 | -1,345 | -39 | +212 |
| 30 Oct | 101 | -43 | 1.39 | 14.43 → 11.90 | -1,612 | -52 | +63 |

- Theta says about ₹40 an hour, about ₹210 over those 5¼ hours. But IV, solved on calendar time, falls through most
  days, and that costs up to ₹1,600 in the same time: up to 52 Nifty points. So for an intraday holder, the desk's
  theta looks far too small on the worst days, because real decay falls in market hours while calendar time spreads
  it over 24 hours (F30 again).
- It is a mix of real decay and spot-vol (rallies lower IV; 8 Oct, the big down day, is the one non-expiry rise).
  Not yet separated.
- So greeks must come after the time fix, and be reported as an intraday measure: "cost of holding this for the time
  limit, in rupees and Nifty points". Delta and vega are usable now; theta is not.
- Chain gamma (OI x gamma) against the day's range on 9 days: correlation -0.35 with range, -0.28 with net move. Too
  few days to mean much, and it rises into expiry.

### F44. A constituent volume profile is easy to build live
First 45-second trial (a 20-minute run was still going when this was written):
- 50 stocks + Nifty, one websocket. **Nothing is lost by out-of-sync tickers:** VTT is cumulative, so a late update
  brings the missed volume with it. Feed cumulative volume against candle totals: median ratio 1.0009.
- Gap between one stock's updates: median 0.89 s, 95% 3.0 s, worst 5.7 s. Median of 29 of 53 keys update each second.
  Nifty spot updates 6.6 times a second, so a stock's volume is booked within 0.2 s of a spot price.
- Volume is booked about 5 s late at worst, which is small against a 5-point bin.
- Processing: 7 microseconds per tick at about 48 ticks a second.
- The day so far seeds from 1-minute candles (51 calls), so a mid-session start loses nothing.
- Top 5 stocks are 57% of rupees in the sample: some stocks dominate, and a block deal would show as a spike. Whether
  to weight by index weight is open.

### F45 (A). So far, the profile's levels behave no better than arbitrary levels nearby
125 days. First touch of a level; "reject" = moved one real 15-minute SD back before going one SD through.

| Level | Touches decided | Reject % | Control (random nearby level) reject % |
|---|---|---|---|
| Yesterday's POC | 56 | 48 | 47 |
| Yesterday's VAH | 51 | 43 | 58 |
| Yesterday's VAL | 50 | 50 | 48 |
| Yesterday's high | 41 | 61 | 61 |
| Yesterday's low | 44 | 57 | 35 |
| Yesterday's close | 55 | 53 | 58 |
| Developing POC at 11:00 | 74 | 51 | 43 |
| Developing VAH at 11:00 | 77 | 42 | 54 |
| Developing VAL at 11:00 | 70 | 54 | 40 |
| Developing POC at 13:00 | 64 | 41 | 52 |
| Developing VAH at 13:00 | 55 | 49 | 35 |
| Developing VAL at 13:00 | 54 | 52 | 50 |

With n about 50-75, about 14 points of difference is noise. The signs go both ways: nothing here supports the levels
as rejection points. Opening relative to yesterday's value area: 40 days above, average -25 points, up 40%; 38 below,
-22, up 47%; 46 inside, +20, up 54%; no strong effect at this sample size. Spot outside the developing value area at
11:00 showed no clear edge in the rest of the day either.

Limits: one definition of "react", 1-minute closes to place volume, unweighted rupees, 6 months. This does not test
high- and low-volume nodes, multi-day composites, or the profile as context for agents. **Not proof it is useless; no
evidence yet that it helps.**

### F46 (A). The desk tracks P&L near-live, but tripwires only once a minute

| What | How often | Effect |
|---|---|---|
| Stops, T1, T2, trail, P&L, daily stop, forced flat | **Every 10 s, on live quotes** (`EXIT_CHECK_S`) | Near-live, not tick by tick |
| Watches, idea triggers and invalidations, level crosses, regime | **One sample a minute, at second 45** | A spike between samples is never seen |
| Their confirmation | 2 samples (watches, ideas), 3 (level crosses, regime) | 1-3 minutes late before any agent is asked |

Nifty ticks 6.6 times a second, so this is a design choice and not a data limit. Moving these checks to ticks is
affordable.

**But faster detection alone would not improve entries.** Breaks of yesterday's high or low, 125 days:

| Rule | Breaks | Failed (back through by 1 SD in 30 min) | Points past the level when it fires | Next 30 min, average |
|---|---|---|---|---|
| Any touch | 52 | 69% | 0 | -4.2 |
| 1 close beyond | 48 | 54% | 5.7 | -1.3 |
| 2 closes | 44 | 43% | 11.3 | +1.4 |
| 3 closes (desk's rule) | 43 | 37% | 11.7 | +0.8 |
| 1 close + buffer | 44 | 43% | 11.6 | +0.1 |
| 2 closes + buffer | 40 | 35% | 16.0 | -0.7 |

- Faster rules fail more. Waiting costs few points: 2 to 3 closes adds under half a point and removes 6 points of
  failures.
- None of the rules shows an edge on average: this level type alone is not a trade (see F36).
- So: **live feed for protection and for noticing; confirmation and judgment stay at about the minute scale.**
  Sub-minute holds cannot be tested on candles. Recording ticks from now on would allow that.
- The bigger delay is agents, at 2-5 minutes a decision.

Small note: exchange trade times read about 1.4 s ahead of this PC's clock in the live test. Worth syncing the clock,
because data ages are measured with it.

---

## 8 Oct, full day complete: the same result on a down trend

Spot -367 on the day, one -377 move from 09:16 to 15:07, with ADX up to 58 and breadth 6% advancing. **0 trades.**

| | |
|---|---|
| Model calls | 310 ($0.93): lead 75, strategist 42, breadth 34, head trader 30, chain 25 |
| Head-trader rounds | 25, all NO_TRADE. An enterable idea in 4 of 30 calls |
| Ideas | 19, all BREAKOUT_DOWN: 5 armed, 0 entered |
| Those 5, if entered at arming | i7 +₹1,948, i8 +₹2,068, i9 +₹87, i12 +₹552, i13 +₹428: **+₹5,083, all five positive** |
| Passes citing POP or the win rate | 23 of 28 |

The head trader agreed on direction every time ("Direction is not in question") and passed on the card:
- 11:24 i7: "gain_t1 144.28 against loss_at_stop 2864.9": the stale card (F41). It would have made +₹1,948.
- 11:34 i9: "arms as a chase": stop inside noise (F31). It would have made +₹87.
- 12:34 i13: "win_rate_needed 59.7 against today's POP_PCT 45.5" (F21). It would have made +₹428.
- 12:20: `FUT_OI_CHG_PCT` -0.16 against a +0.07 gate, "covering, not fresh shorts" (F37, F40), with spot already 200 points down.

So on both completed trend days (29 Oct, 8 Oct) every seat read the direction and the desk made no trade. On
27 Oct, a non-trend day, nearly every armed idea that was passed would have lost. The desk's filters are not
telling trend days from others: they refuse on both.

The lead's own lesson on 8 Oct: "All 19 BREAKOUT_DOWN ideas died unentered ... Idea churn cost the day."

---

## 30 Oct: the same idea, the same model, opposite decisions

The live 30 Oct desk's head trader was **DeepSeek** (the 30 Oct logs show `TraderDecision` calls with gateway
allowance; corrected 2 Nov after Sidhant pointed it out; an earlier note here and in SIM_REVIEW_30OCT.md said Claude).

| | Live 30 Oct | This replay |
|---|---|---|
| Idea | i6, S6 long 23000 CE, `PX.SPOT > CALL_WALL_1` | i16, the same |
| Armed | 11:13 | 11:13 |
| Head trader | **ENTER** at 11:17 ("the cap is thinning, not defending") | **NO_TRADE** at 11:15 ("win_rate_needed 59.5 against POP_PCT 47.5") |
| Result | +₹3,536 at T2 | Replaced by the strategist at 11:17; +₹1,698 if taken at arming |

Code changed in between (H1-H3, L6, C1), and the packets differ. So this could be the code, or the model's own run-to-run
variation. If the same packet gets opposite answers, then one day's P&L says little about the desk, and comparing two
designs needs repeats. Testable cheaply by re-asking the same saved packet several times.

---

# Final report (nine full days, 2 Nov 2026)

Raw output: `data/replay_harness/v2/runs/final.txt`, `repeat2.txt`, `report_now.txt`, `study_9days.txt`.

## Results

| Day | Type | Market | Calls | Rounds | Ideas | Armed | Trades | Net | Armed ideas passed, if taken at arming |
|---|---|---|---|---|---|---|---|---|---|
| 8 Oct | trend | -367 | 310 | 25 | 19 | 5 | 0 | 0 | +₹5,083 |
| 9 Oct | trend | +206 | 396 | 29 | 20 | 4 | 3 | +₹906 | -₹1,356 |
| 14 Oct | other | -93 | 493 | 44 | 21 | 5 | 0 | 0 | -₹2,778 |
| 15 Oct | trend | +326 | 312 | 21 | 17 | 4 | 0 | 0 | -₹779 |
| 26 Oct | other | +229 | 483 | 37 | 30 | 4 | 0 | 0 | -₹4,888 |
| 27 Oct | other | +41 | 356 | 28 | 21 | 6 | 1 | +₹654 | -₹4,256 |
| 28 Oct | other | +21 | 376 | 31 | 22 | 5 | 0 | 0 | -₹2,326 |
| 29 Oct | trend | +246 | 289 | 18 | 6 | 2 | 0 | 0 | +₹1,256 |
| 30 Oct | other | +89 | 413 | 32 | 27 | 5 | 1 | -₹579 | +₹1,045 |
| **Total** | | | **3,428** ($9.76) | **265** | **183** | **40** | **5** | **+₹981** | **-₹8,999** (35 ideas) |

An enterable idea was on the table in 42 of 318 head-trader calls. 2 of 15 large moves had any trade during them. All 5
trades lasted 9-18 minutes. Strategist and lead took 49% of all agent time.

Agent calls failed 56 of 3,428 (1.6%), mostly timeouts, while nine replays shared the gateway.

## F47 (A). The agents' directional calls did not beat "always long"

| Seat | Calls | Right at 30 min | Avg pts | Always long | Trend days | Other days |
|---|---|---|---|---|---|---|
| Chain | 139 | 55% | +5.9 | 61%, +8 | 65%, +20 | 44%, -10 |
| Price | 203 | 56% | +5.4 | 59%, +7 | 71%, +18 | 38%, -10 |
| Strategist | 336 | 56% | +2.8 | 59%, +9 | 70%, +22 | 41%, -18 |

- Nine days, mostly up, so "always long" is a generous benchmark. Even so there is no directional edge here.
- Good on trend days, worse than a coin on the rest: the reads behave like momentum-following. "Trend day" is known only
  afterwards.
- The strategist at 60 min: MED conviction 66% and +18, LOW 53% and +2. Conviction may carry some information. Not tested
  for significance.

## F48 (A). The head trader's decision is repeatable, and the card decides it

The same saved packet asked 8 more times (3 at a time):

| Packet | Card: win rate needed | Answers |
|---|---|---|
| **Live 30 Oct, i6, under today's prompt** | **51.2** (lose ₹1,877 / gain ₹1,791 at T1) | **ENTER 6, pass 2** |
| Replay 30 Oct, i16: same trade, same minute | **59.5** (lose ₹2,587 / gain ₹1,763 at T1) | **Pass 8 of 8** |
| 8 Oct i7 | Stale: lose ₹2,865 / gain ₹144 | Pass 8 of 8 |
| 29 Oct i2 | 94.9 | Pass 8 of 8 |
| 26 Oct i4 | | Pass 8 of 8 |
| 15 Oct i5 (first test) | | Pass 5, ENTER 1, 2 failed |
| 27 Oct i4 (first test) | | Pass 5, ENTER 3 |

(First test sent 8 at once and many calls failed; at 3 at a time, none did.)

- **The live ENTER and the replay's pass were not chance.** The same trade had a different card, and the card flipped the
  decision. Live, the stop sat at a closer place (VWAP). In the replay it was 88.75 points away.
- So the desk **is** data-driven: it follows its numbers consistently. The trouble is that those numbers are often wrong:
  stops and targets set with an inflated yardstick (F30, F31), levels gone stale by arming (F41), a POP that means nothing
  (F21), a target rule that does not apply (F37).
- Head trader's own words on 8 Oct: "the card is stale and the entry is inverted". It sees the flaw and has no way to fix it.
- The card layer is therefore where a change moves decisions most, not the mesh around it.

## The verdict on Sidhant's question

**Is the desk working as intended?** Safety yes: no crashes in nine days, and the risk gates held. Plumbing no: 729 watches
replaced, 552 duplicates, 274 replies to messages not shown, 273 numbers not in the packet, 104 watches stuck PROPOSED.

**Is it data and outcome driven?** Data driven, yes: decisions repeat and follow the card. Outcome driven, no: nothing feeds
results back in the day; lessons appear at the close. Some of the data it follows is wrong.

**Would trading more make money?** Not shown. Passed ideas net -₹8,999, and blind setups lose on these cards (F36). Both are
measured through the flawed cards, so neither result is final. That is the first thing to test.

## Corrections to the proposal

1. **Order.** I recommended rebuilding the mesh first. The evidence says: fix the numbers first, then measure, then decide how
   much mesh rebuild is justified.
2. A menu is no edge in itself (F36). 3. Honest odds need realised volatility and a time-out outcome (F32). 4. Wake buffers
   remove about 40% of flips, not all (F35). 5. Cards must be set or checked at arming (F41). 6. The trail needs a
   market-based distance (F39).
