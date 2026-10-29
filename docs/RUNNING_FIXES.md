# Running fix list (desk review, 29 Oct 2026 replay)

Kept up to date during the review. Evidence comes from replaying 29 Oct 2026 through the real
`scripts.run_desk` (Upstox 1-minute data, no look-ahead), with every seat on DeepSeek at `medium`
effort. Status: **DONE** (built and tested, not yet committed), **PROPOSED** (agreed in
principle, not built) or **OPEN** (found, fix not yet designed).

## Done (branch `claude/desk-review-pacing`, PR #15, 254 tests passing)

| # | Issue | Evidence | Fix |
|---|---|---|---|
| D1 | **Degrade, don't reject.** A fault in one optional part threw away the whole agent reply and paid for a retry | Live 29 Oct: 37 of 122 calls rejected. Replay on the old code: 10 rejected and 5 abstentions in 23 calls by 09:25. Main causes: post to `python` (14), threshold sent as a number (~16), unknown ref or message id (~15), "15-minute" or "21 EMA" read as invented numbers (~12) | `validator.py`: drop only the faulty post, watch, hypothesis, ref or thread; coerce number-to-string; cut over-long lists; redact a stray number in core text with `?`; allow clock times and digits from feature names. Head trader stays strict. The strategist's idea still bounces once (it's its product). Drops are logged as "kept; dropped …". Replay after: 0 rejected in the first 15 calls |
| D2 | **The mesh became a chat loop.** The lead ran after every review and chased questions seconds old; each chase woke an agent, which woke the strategist, which asked more | Replay on the old code: 09:20–09:23 took 9 real minutes; the lead ran 7 times in 27 minutes | `conductor.py`: conversation wakes (ASK, CHALLENGE, STANCE, IDEA_) wait for a 3-minute reply gap and are answered together; the lead runs at most every 5 min (at once for a watch; before a request if anything is new); it chases only questions unanswered 5+ minutes. Settings: `mesh.reply_gap_min`, `lead_every_min`, `chase_after_min`. Replay after: 09:21–09:22 in seconds, 09:26–09:30 in 37 s |
| D3 | **Strategist timed out** (09:23, 90 s). Its replies are the desk's longest (up to ~9k completion tokens) | run5 log | The strategist gets its own timeout, 180 s (`DESK_STRATEGIST_TIMEOUT_S`); others keep 90 s |
| D4 | **Strategist and lead ran one after the other**, so each cycle cost both | run5: one cycle ≈ strategist 60–90 s + lead 25–60 s | They run in parallel; the lead re-briefs before a request if it missed a new idea |
| B1 | **A reply to a challenge was dropped when the challenge had left the inbox.** The validator accepted replies only to message ids in the agent's 6-message inbox, while the strategist's IDEAS row still listed the challenge as unanswered | run5: vol's m264 on i6 (10:49). The strategist answered at 10:50, 12:10, 12:40 and 12:43, all dropped as "unknown message id"; the lead chased m264 five times (m283, m307, m320, m389, m427); the head trader passed at 10:54 partly on it. The devil's replies to i6's thread m254 were dropped the same way | `mesh.visible_ids` also accepts the `re` of inbox messages and the thread and unanswered ids of idea rows in the packet (the strategist's IDEAS.LIVE, the devil's TOP_CANDIDATE); the lead uses the same `Mesh.idea_ids`. Test `test_the_strategist_can_answer_a_challenge_that_left_its_inbox`. Probably explains much of P7 and N4: re-check both on the next replay |
| B2 | **A feature cited without its middle level was unknown** (`OC.CALL_WALL_2` for `OC.CALL_WALLS.CALL_WALL_2`) | run5 10:19: a whole strategist reply rejected for `OC.CALL_WALL_2`; refs dropped for `OC.PUT_WALL_1`, `OC.CALL_WALL_1` (chain, strategist) | `validator.resolve` also matches the last part within the same section, shallowest first; never into another section (`VOL.SKEW_25D` still misses, as the feature is under `OC`). Test `test_a_feature_cited_without_its_middle_level_resolves_within_its_section_only` |

D2–D4 are not in run5 (it started before them). They'll be measured on the next replay.

## Proposed (waiting for your OK)

| # | Issue | Evidence | Proposed fix |
|---|---|---|---|
| P1 | **The plan and strategist propose trades Python can never accept.** Away from expiry, an intraday condor or fly cannot make money after costs, so they always fail the POP floor. S7 (always half size) must risk ≤ ₹5,000 for 1 lot, which the strategist doesn't know | i1 (S1) rejected at `POP_PCT 0.0` in every run; i2 S2 at 0.0; the plan's RANGE_PIN favours S1/S2. run5: i3 and i4 (S7 breakout call spreads, 10:31 and 10:34) both rejected "1 lot is more than half the max loss per trade". 4 of the first 4 ideas were unbuildable or died at once | Python publishes `VIABLE_TODAY` each minute: for each family, the best intraday POP and profit any structure can reach now, and whether it clears the filters. The strategist and morning plan see it and propose only what can pass |
| P2 | **Rank-based anchors** (`CALL_WALL_1/2/3`, `PUT_WALL_1/2/3`) change strike when the OI ranking reshuffles | (a) a spread inverted: "SELL 22800 BUY 22700"; (b) i2's target "spot > CALL_WALL_3" fired 3 minutes after arming (shadow +₹152), on a reshuffle, not on price; (c) live 29 Oct: CALL_WALL_3 flipped 6 times in 25 minutes | When Python first builds an idea, freeze each wall anchor to its strike (22800 stays 22800) for legs, triggers, invalidations and targets. Show the frozen value to the agents |
| P3 | **Regime flicker costs head-trader rounds.** TREND flipped RANGE→UP→RANGE→UP at 09:40, 09:45 and 09:53; each flip is a full head-trader request with refreshes | run5 log | Hysteresis on the trend score (separate enter and exit levels), and/or a label must hold 10 minutes before it can trigger a request, plus no request for a label that returns to the value at the last request |
| P5 | **Half size rounds a 1-lot trade to zero lots and loses the trade.** Your rule: minimum is 1 lot | run5: i3 (1-lot worst case ₹5,525) and i4 (₹6,806), S7 breakout spreads, both rejected "1 lot is more than half the max loss per trade", though each fits the full ₹10,000 limit. Note: i3 also failed reward:risk 1.353 < 1.5, so P5 alone rescues i4 only | Halving never goes below 1 lot, in all four places: the size engine (`strategies.evaluate`, S7 and the regime's half-size cells), the head trader's HALF (`runner.execute`, which today refuses HALF of 1 lot), and the consecutive-loss halving (`runner._execute`, `risk.check`). The hard limits stay: 1 lot must still fit the full per-trade limit, the daily stop and margin. Update the strategist and head-trader prompts and the README. Two tests encode the old rule (`test_half_of_one_lot_is_refused`, `test_half_size_names_itself_when_one_lot_fits_the_full_limit`). Tried once and reverted; ready to build |
| P6 | **The lead re-escalates a split the head trader has already ruled on** | run5: 10:49 head trader passed on i6 citing vol's unanswered challenge (m264); 10:54 the lead escalated the same split again → another full request, same NO_TRADE. Live 29 Oct: 3 rounds on one price-vs-breadth split | The lead's packet shows the head trader's last ruling and the escalations since; Python drops an escalation whose message ids were all in front of the head trader at its last request, unless a referenced feature moved past a watch since |
| P7 | **A challenge to an idea goes unanswered by the strategist** | run5: vol's m264 on i6 was still unanswered at both head-trader rounds; the head trader passed on that ground (correctly, per the playbook) | With the reply gap (D2), a CHALLENGE on its idea's thread wakes the strategist within 3 minutes; check on the next replay whether that's enough, else make an idea's challenge a priority wake |
| P8 | **The morning plan uses a threshold from the wrong timeframe.** UP_BREAK and DOWN_BREAK need `PX.FUT_OI_CHG_PCT > 3.07`, which is 28 Oct's full-day OI change of the Nov future (inflated by the 27 Oct rollover). Intraday, the same feature is the day-so-far change | run5: FUT_OI_CHG_PCT ranged −1.53% to −0.84% all morning, so UP_BREAK could never go ACTIVE while spot ran 22719 → ~22866. The head trader, strategist (i7's trigger) and lead all adopted 3.07 as "the breakout test" | Give the brief writer each live feature's intraday scale (typical range of the day-so-far value over recent sessions, computed by Python) and reject a plan condition whose threshold sits outside it; mark day-cumulative features as such. Exclude rollover-window days from OI baselines |
| P9 | **Short covering is treated as an automatic veto on a breakout** | run5: every NO_TRADE from 10:19 on cites SHORT_COVERING. Yet the brief showed FIIs net short −235,042 index futures (adding 16,205 shorts on 28 Oct), so covering was squeeze fuel; spot gained ~150 points | Prompt and plan guidance: short covering into heavy FII shorts is a valid breakout driver (with breadth confirming), not a disqualifier. Let the strategist propose S3 on a covering breakout with a tighter stop. Put the FII positioning (from the brief) into the live packet so the desk can weigh it |
| P10 | **No agent questions the plan; the desk sat out a clean ~150-point trend day.** Main causes: 3.07 OI threshold (P8), half size (P5), short-covering veto (P9) | run5: from 10:19 every pass cited OI < 3.07 / short covering; i7's trigger copied 3.07; nobody asked where 3.07 came from or whether it was reachable, though the day's history showed OI −1.5 to −0.8. **Why:** (1) Python's ACTIVE/ARMED/OFF labels make plan conditions look like market facts; (2) no seat's job is to challenge the plan or the decision to stay flat (the devil attacks ideas only; the lead "does not change the plan"); (3) agents can't see a threshold's source or intraday scale; (4) the prompts only push one way ("NO_TRADE is the default", any objection passes); no cost for a missed move; (5) no missed-move feedback; (6) herding on the lead's early framing | (a) Plan conditions as guides: show each threshold's source and reachability (today's range so far, how often reached intraday in recent sessions), alongside P8. (b) A **case for trading**: when spot moves ≥ 1 SD or through a plan level while the desk is flat, the devil argues *for* a trade and the head trader must answer. (c) A **missed-move tracker** in the head trader's packet: move since the last pass, and the shadow P&L of the plan's favoured structure. (d) The head trader can **amend a scenario condition** by order (e.g. drop the OI leg). (e) Prompts: a missed confirmed move is a cost; a pass needs a reason from today's data, not only an unmet plan condition |
| P4 | **The lead's brief goes stale on rejected ideas** | 09:30: the head trader saw the brief talk about i1 and i2 while IDEAS was empty | The lead's packet marks ideas that died or were rejected since its last brief; the brief must say "i1 rejected" instead of describing it as live |

## Proposed: second review of run5 (independent read of the raw logs)

From `run5/sim.log`, `desk.db` (board, ideas, shadow book, notebooks), the journal, and the
full-day Upstox candles for 29 Oct. Context the numbers below rest on: spot closed about +245
(22690 → 22937) in two legs, 10:00–10:20 and 13:30–14:30; run5 stopped at 12:40, before the
second leg. Every idea after i1 was BULL. Held to the 15:15 flat (candle closes, no costs or
stops, so hindsight): i2 +2,515 (+1,274 at 12:40), i6 +1,222, i7 +1,765.

| # | Issue | Evidence | Proposed fix |
|---|---|---|---|
| N1 | **Lockstep replay hides lag.** The sim clock waits for the mesh, so a slow cycle costs nothing in the replay | run5: busy sim minutes took 2–3.3 real minutes (10:19 cycle 3.3 min, 11:43 strategist 2.5 min). Live, in the 10:00–10:20 leg, that is 30–60 points of slippage on a decision. D2–D4 not yet measured | A **free-running mode** in the harness: the sim clock keeps real time; the desk reads whatever snapshot is current when each stage starts. Run it through to 15:20 so the afternoon, the 14:30 cutoff and the 15:15 flat are covered |
| N2 | **Entry → management → exit has never run in a replay** | run5: no trade entered; nothing after 12:40 | A **forced-entry replay**: a stub head trader takes the first enterable idea, with `SIM_DRY=1` for speed, to test entry, exits, the cutoff and the flat mechanically before relying on them |
| N3 | **Build order, and P2 costs more than recorded** | i2's shadow closed at +152 after 3 minutes on a wall-rank reshuffle ("idea target holds"); held, the same spread was +1,274 at 12:40 and +2,515 at the flat. The shadow book, which the desk learns from, recorded the wrong result | Keep the order **P5 → P2 → P8 → P1**; treat P2 as also fixing the shadow book's record |
| N4 | **"Unanswered objection" works as an automatic veto** | Every pass on an armed idea (i2 10:05, i6 10:49 and 10:54, i7 11:54 and 12:24) rested on an unanswered devil or specialist objection. The devil always attacks and the strategist is rarely woken in time to answer, so "unanswered" was guaranteed | When an idea arms, Python runs **devil → strategist rebuttal → head trader** in sequence, so the idea's owner always gets one reply before the decision; "unanswered" then means the owner had the chance and didn't answer. Needs a change to the head-trader rules in CLAUDE.md (Sidhant's call). Extends P7 |
| N5 | **Objections are not weighed by the trade's actual exposure** | 10:49: vol challenged i6 as "short vol at a discount" (VRP −0.3); i6 was a 100-wide put spread, mostly delta. The head trader passed partly on that ground | Show each candidate's **greeks in IDEAS**: delta, vega, theta, and P&L per 1 IV point, so a vol objection is weighed by how much vol exposure the trade has. Per-candidate counterpart of R7 |
| N6 | **ADX is the desk's only trend gauge and it lags** | ADX_15M read 10–14 all morning, including a +110-point 30 minutes from 10:00. Every pass from 09:40 cites "drift, not trend" from ADX | Python publishes **intraday trend measures** next to ADX: move since the open in SD units, trend efficiency (net move ÷ path length), distance from VWAP in ATR units. Prompts note that ADX is slow early in the session |
| N7 | **Conviction never rises when a seat is right; agents can't see their own record** | Price was BULL in 9 of 12 views, every one LOW, including 10:00 before +110 in 30 min. Vol and breadth stayed NEUTRAL or MIXED all morning. "LOW conviction across the board" is a pass rule, so correct reads can't trade. **Cause:** the notebook is one row per agent, overwritten each review (`mesh.record_view`); the packet shows only the last stance, conviction and hypotheses (`mesh.lens`); calls are stateless; hypotheses name a kill feature but no level, so nothing marks them held or broken | **Problem agreed; fix to be redesigned** (Sidhant not happy with the first proposal). First proposal, for reference: Python scores each stance against the next 30 min of spot and shows each seat its stance log and hit rate; conviction levels defined by evidence; testable hypotheses (feature, direction, level) marked HELD or KILLED; the head trader weighs seats by their record. Related: M3 (rolling conversation) |
| N8 | **Watch wakes are not paced** | run5: 30 watch-fire events, 99 watches set, 45 replaced, about 23 dropped as duplicates. D2 paces conversation wakes, but a fired watch still wakes one agent at once | Batch watch fires into the next heartbeat unless the watch concerns an armed idea or an open position; cap each seat at about 3 live watches, with a minimum lifetime |

## Decided: new strategy family S6 (to build)

| # | What | Detail |
|---|---|---|
| S6 | **Single long option, buying only.** Sidhant, 29 Oct: "only buying options, so call on uptrend and put on downtrend" | **Why:** the family list wasn't the constraint on 29 Oct (every view was expressible), but spreads are slow for an intraday move. i2's 2-lot spread made ₹11.8 per Nifty point; a near-the-money call bought ~10:20 would have caught most of the ~150-point move. Defined risk (max loss = premium + costs), so the risk gate already accepts it. **Shape:** one leg, BUY; BULL → CE, BEAR → PE. No selling, no straddle (that's S5). Strike anchored like the other families (`OC.ATM_STRIKE`, a level, `steps`) |

**Code it touches:** `schemas.Family` (+S6); `strategies.STRATEGY_NAMES` and `evaluate`
(unbounded max profit is already handled for S5); `ideas.spec_error`, `_order`, `_strike_error`,
`direction_for` (S6: BULL or BEAR, one leg, the side fixed by direction); `paper.EXIT_RULES`;
`config/regime.yaml` selection matrix; the strategist and head-trader prompts (family list);
`docs/STRATEGY_PLAYBOOK.md` (a new S6 section); tests. Whether the grid generator should also build
S6 candidates for the shadow-book baseline is to be decided.

**Decisions needed from Sidhant before building:**
1. **Stop:** premium-based (e.g. exit at −30% to −40% of the premium paid?) and/or a spot level
   (the idea's invalidation)?
2. **Target:** the idea's target conditions, else a premium multiple (e.g. +50%?) or the one-SD
   level like S3/S7? **Partial booking** once the position manager (O2) exists?
3. **Time stop:** e.g. exit after N minutes without progress (S3 uses 60), given theta?
4. **Regime cells:** which (trend, vol) cells allow S6? Suggested: UP and DOWN, STRONG_UP and
   STRONG_DOWN, in CHEAP and FAIR vol (buying is costly in RICH or EXPANDING). Full or half size?
5. **Strike:** ATM only, or allow 1–2 strikes in or out of the money (via `steps`)?
6. **Expiry day:** allow it (fast decay and gamma), or push to the next weekly as the playbook
   suggests?

**Then:** in the next replay, compare S6 with the spreads the desk proposed on the same
directional ideas (shadow book).

## Proposed: model calls, caching and speed

run5, 171 calls: average input 5,371 tokens (**38% already cache hits**: DeepSeek's automatic
prefix caching works through the OpenCode gateway), average output 3,674 tokens. Total 919k
input, 628k output. Output (mostly hidden reasoning) is what costs time.

| Role | Calls | Avg input | Cached | Avg output |
|---|---|---|---|---|
| Lead | 41 | 3,093 | 35% | 4,350 |
| Chain | 24 | 5,765 | 37% | 4,363 |
| Strategist | 23 | 8,164 | 45% | 5,373 |
| Price / Vol / Breadth | 64 | ~5,200 | 38–50% | ~2,900 |
| Head trader | 14 | 7,067 | 22% | 1,376 |

| # | Proposal | Why |
|---|---|---|
| M1 | **Reasoning effort per role** (e.g. lead `low`, specialists `medium`, strategist `medium`/`high`), and a reasoning or `max_tokens` cap per role | Biggest time win for the least work. The lead mostly summarises yet averages 4,350 output tokens over 41 calls |
| M2 | **Order each packet from static to fast-changing**: rules, role and schema; then the day plan, levels, notebook and mandates; then live market values and the inbox | Caching covers only an identical prefix; today the first changed byte comes early. Expect about 55–65% cache hits from 38% |
| M3 | **Pilot a rolling conversation per specialist** (30–60 min, then reset or summarised from its notebook): each wake sends only what changed | About 80–90% cache hits, far less input, and real agent memory. Needs the validator to accept numbers from earlier turns, and watching for drift |
| M4 | **A/B test DeepSeek direct** (`DESK_LLM_BACKEND=deepseek`) against the OpenCode gateway | Same automatic caching; possibly lower latency |

| M5 | **Spend tokens where they improve decisions** (Sidhant, 29 Oct: DeepSeek tokens are cheap; a full day is ~0.5–1M output). Candidates: run all four specialists at every heartbeat (not only the woken ones); a devil's attack on every armed idea (today only the one most likely to be taken); a dedicated position-keeper agent (see O1–O3); more effort where quality matters (e.g. the strategist on `high`) | Cost is not the constraint; time and gateway quotas are. Each addition must still fit the pacing (D2) so the desk keeps up with the market. Check the OpenCode Go plan's limits and peak hours (11:30–15:30 IST) before going live |

Not recommended: moving to an agent framework (LangGraph, CrewAI, AutoGen; same API calls, no
caching gain), self-hosting DeepSeek (needs data-centre GPUs), batch APIs (hours of latency).

## Proposed: risk engine v2 (the numbers computed around a trade)

**Today** (`desk/strategies.py` `evaluate` and `intraday`):
- **At expiry (3 Nov):** `max_loss`, `max_profit`, `reward_risk`, breakevens and `pop_pct`. These
  drive sizing, the per-trade limit, the daily-stop budget (`risk.py` sums open max losses), the
  R:R ≥ 1.5 and condor-credit filters, and the score.
- **At the 15:15 flat:** the `today` block (`POP_PCT`, P&L with spot unchanged and ±1 SD,
  `TARGET`/`STOP` and the move each needs). It assumes zero drift and a lognormal at ATM IV,
  repriced sticky-strike. It drives the 30% POP floor.
- **Both frames are shown to the agents.**

**Problems seen in run5:**
1. **Two frames mixed.** i1 condor: reward:risk 2.32 (expiry) vs today POP 0%. The devil and
   head trader cited expiry "reward_risk 0.47" next to intraday numbers for i2.
2. **POP ignores how the trade is managed.** At-the-flat POP isn't the chance of hitting the
   target before the stop or time stop.
3. **Sizing on expiry max loss.** Debit spreads are stopped at 50% of the debit, so the managed
   risk is about half. It halved directional size, and with the S7 half-size rule killed i3 and
   i4. The daily-stop budget counts expiry max loss, so effectively one or two trades a day.
4. **Zero drift.** Every debit spread has negative EV, which is why the EV filter was removed.
   The desk's directional edge is invisible to the numbers.
5. **One fixed vol (ATM IV) for spot moves.** No realised-vol view and no sensitivity.
6. **No book-level greeks or scenario P&L** (= O7).

| # | Proposal |
|---|---|
| R1 | **One frame for agents:** every number shown describes the trade as it will be managed (stop, target, time stop, flat at 15:15). Expiry numbers stay only as the risk gate's hard backstop and are hidden from the agents' IDEAS rows |
| R2 | **Path simulation:** Monte Carlo, about 2,000 minute-step spot paths to the flat, applying the family's real exit rules (and the idea's target and invalidation where price-based). Outputs: P(target first), P(stop first), P(flat), expected net P&L, P&L percentiles, expected time in the trade. `POP_PCT` becomes P(net > 0 at exit) |
| R3 | **Vol inputs:** simulate at ATM IV and at the day's realised intraday vol (and/or a blend); show both |
| R4 | **The win rate a trade needs:** gain at target X, loss at stop Y → needs > Y/(X+Y). Agents compare it with their own conviction; that's how the desk's directional edge enters, despite zero drift |
| R5 | **Size on managed risk:** lots so that loss at the stop + slippage/gap buffer ≤ the per-trade limit; the daily-stop budget uses the same figure. Keep expiry max loss as a hard cap. **Sidhant to decide:** how big a cap (e.g. ≤ 1.5× the per-trade limit?) and the buffer |
| R6 | **Intraday filters:** replace at-expiry R:R ≥ 1.5 and the condor credit rule with target-to-stop payoff ratio and a ceiling on the win rate needed (and keep the POP floor on the path-simulated POP) |
| R7 | **Book view:** net delta and vega and scenario P&L (±1/±2 SD, IV ±2) of all open positions, in BOOK, with a direction cap (merges O7) |

Ties to the position manager (O1–O3): once partial booking and trailing exist, R2 must simulate
them too. Affects the strategist's and head trader's prompts (which numbers to judge by), the
devil's prompt, `ideas.build`/`_floor`, `strategies.evaluate`/`intraday`, `risk.py`, and the
playbook §6.

## Open: position management and risk (your point 5)

Found by reading `desk/paper.py`, `desk/risk.py` and `desk/runner.py`; not yet exercised, since no trade has been entered in a replay.

| # | Gap | Detail |
|---|---|---|
| O1 | **No one manages a position as a whole** | Exits are Python rules checked every 10 s, plus the idea's invalidation (which asks the head trader) and its target conditions. No agent watches open trades. After 14:30 the head trader is asked only when an invalidation fires, so 14:30–15:15 is mechanical only |
| O2 | **All or nothing: no partial booking** | The broker can only close whole positions. There's no "book half at target 1, run the rest" |
| O3 | **No trailing stop or profit lock** | A position can go +₹8,000 and come all the way back to its stop. Nothing protects open profit |
| O4 | **Who sets the profit target** | S1/S2/S4/S5: a fixed % of credit or debit. S3/S7: the idea's target conditions, else Python's one-SD level. Nobody chooses a target for the day's conditions, and target conditions fire on rank-anchor reshuffles (P2) |
| O5 | **The day's profit target ignores open profit** | `daily_profit_target_pct` only blocks new entries once *realised* P&L reaches it; unrealised gains aren't protected |
| O6 | **Playbook exits not implemented** | S2 "flat by 14:45", S4 "stop on a wall break", S7 "OR midpoint stop, 2× OR target" all fall back to the generic rules / 15:15 |
| O7 | **No book-level exposure limit** | Two bull spreads can be open at once; there's no net delta or direction cap, only a count (2) and the worst-case sum |
| O8 | **No cool-down after a stop** | A stopped idea's twin can be proposed and entered again at once |

Direction I'll propose: a **position manager seat in the head trader's office**. Python runs fixed rules every 10 s: first target books half (when lots ≥ 2), the stop moves to breakeven, and the remainder trails by giving back at most a set share of peak profit. A DeepSeek position keeper wakes only on position events (target 1, a giveback, invalidation, 30 minutes to the flat, a regime flip) and can only *tighten*: hold, trim half, or exit early, never widen a stop.

## Observations (working as intended)

- The full idea pipeline works end to end: strategist proposes, Python builds, prices and arms, the head trader is asked at once, the devil attacks, the head trader decides with copied numbers. i2 at 10:05 was a well-argued pass, and i2's thesis then failed at 10:18.
- The DeepSeek head trader handles the opening round, catches stale briefs, and keeps its numbers clean.
- Replay harness (scratchpad, not in the repo): `fetch_day.py`, `simlib.py`, `run_sim.py`, `brief_asof.py`. It could become `scripts/replay_day.py` if you want one in the repo.
