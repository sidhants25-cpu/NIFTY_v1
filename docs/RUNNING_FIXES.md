# Running fix list (desk review, 29 Oct 2026 replay)

Kept up to date during the review. Evidence comes from replaying 29 Oct 2026 through the real
`scripts.run_desk` (Upstox 1-minute data, no look-ahead), with every seat on DeepSeek at `medium`
effort. Status: **DONE** (built and tested, not yet committed), **PROPOSED** (agreed in
principle, not built) or **OPEN** (found, fix not yet designed).

## Done (branch `claude/desk-review-pacing`, PR #15, 264 tests passing)

| # | Issue | Evidence | Fix |
|---|---|---|---|
| D1 | **Degrade, don't reject.** A fault in one optional part threw away the whole agent reply and paid for a retry | Live 29 Oct: 37 of 122 calls rejected. Replay on the old code: 10 rejected and 5 abstentions in 23 calls by 09:25. Main causes: post to `python` (14), threshold sent as a number (~16), unknown ref or message id (~15), "15-minute" or "21 EMA" read as invented numbers (~12) | `validator.py`: drop only the faulty post, watch, hypothesis, ref or thread; coerce number-to-string; cut over-long lists; redact a stray number in core text with `?`; allow clock times and digits from feature names. Head trader stays strict. The strategist's idea still bounces once (it's its product). Drops are logged as "kept; dropped …". Replay after: 0 rejected in the first 15 calls |
| D2 | **The mesh became a chat loop.** The lead ran after every review and chased questions seconds old; each chase woke an agent, which woke the strategist, which asked more | Replay on the old code: 09:20–09:23 took 9 real minutes; the lead ran 7 times in 27 minutes | `conductor.py`: conversation wakes (ASK, CHALLENGE, STANCE, IDEA_) wait for a 3-minute reply gap and are answered together; the lead runs at most every 5 min (at once for a watch; before a request if anything is new); it chases only questions unanswered 5+ minutes. Settings: `mesh.reply_gap_min`, `lead_every_min`, `chase_after_min`. Replay after: 09:21–09:22 in seconds, 09:26–09:30 in 37 s |
| D3 | **Strategist timed out** (09:23, 90 s). Its replies are the desk's longest (up to ~9k completion tokens) | run5 log | The strategist gets its own timeout, 180 s (`DESK_STRATEGIST_TIMEOUT_S`); others keep 90 s |
| D4 | **Strategist and lead ran one after the other**, so each cycle cost both | run5: one cycle ≈ strategist 60–90 s + lead 25–60 s | They run in parallel; the lead re-briefs before a request if it missed a new idea |
| B1 | **A reply to a challenge was dropped when the challenge had left the inbox.** The validator accepted replies only to message ids in the agent's 6-message inbox, while the strategist's IDEAS row still listed the challenge as unanswered | run5: vol's m264 on i6 (10:49). The strategist answered at 10:50, 12:10, 12:40 and 12:43, all dropped as "unknown message id"; the lead chased m264 five times (m283, m307, m320, m389, m427); the head trader passed at 10:54 partly on it. The devil's replies to i6's thread m254 were dropped the same way | `mesh.visible_ids` also accepts the `re` of inbox messages and the thread and unanswered ids of idea rows in the packet (the strategist's IDEAS.LIVE, the devil's TOP_CANDIDATE); the lead uses the same `Mesh.idea_ids`. Test `test_the_strategist_can_answer_a_challenge_that_left_its_inbox`. Probably explains much of P7 and N4: re-check both on the next replay |
| B2 | **A feature cited without its middle level was unknown** (`OC.CALL_WALL_2` for `OC.CALL_WALLS.CALL_WALL_2`) | run5 10:19: a whole strategist reply rejected for `OC.CALL_WALL_2`; refs dropped for `OC.PUT_WALL_1`, `OC.CALL_WALL_1` (chain, strategist) | `validator.resolve` also matches the last part within the same section, shallowest first; never into another section (`VOL.SKEW_25D` still misses, as the feature is under `OC`). Test `test_a_feature_cited_without_its_middle_level_resolves_within_its_section_only` |
| P5 | **Half size rounded a 1-lot trade to zero lots** (your rule: minimum is 1 lot) | run5: i4 (S7, 1-lot worst case ₹6,806) rejected "1 lot is more than half the max loss per trade" though it fits the ₹10,000 limit; i3 (₹5,525) too, but i3 also failed reward:risk 1.353 < 1.5 | Halving never goes below 1 lot in `strategies.evaluate` (S7, half-size cells), the head trader's HALF (`runner`; HALF of 1 lot = 1 lot), and the consecutive-loss halving (`runner`, `risk.check`). 1 lot must still fit the full per-trade limit, daily stop and margin. Every agent that talks about size is told: strategist, head trader, vol ("for a 1-lot trade HALF is FULL: say NONE if 1 lot is too much"), `/desk-round`, README. Tests rewritten: `test_half_of_one_lot_is_one_lot`, `test_half_size_never_goes_below_one_lot`; the consecutive-loss test checks the 1-lot floor |
| C1 | **The morning plan acted as a rulebook; the desk had no memory of its own record or of earlier days.** Covers P8 (threshold from the wrong timeframe), P9 (short covering as a veto), P10 (nobody questions the plan; one-way bias to NO_TRADE) and N7 (conviction never rises: agents never saw their record) | run5: every pass from 10:19 cited the plan's `PX.FUT_OI_CHG_PCT > 3.07` (28 Oct's rollover-inflated full-day value; live −1.53 to −0.84) or short covering; spot +150 untraded; price BULL and right 9 times, always LOW | Design agreed with Sidhant (see "Desk context and memory" below). **Brief:** a day context of guidance, not rules: recap, positioning, levels with source, 2–4 things to watch (why, supporting and opposing features, no thresholds), risks; Python adds FII/DII flows, `LIVE_SCALE` (rollover days excluded) and the last 3 DESK_LOGs. Levels must be Nifty prices near the close. The last of 3 attempts keeps what can stand (trim, drop, redact). **No code authority:** ON/OFF scenarios, the `fits_off` entry block and FITS/AVOID removed; level crosses (confirmed 3 min) are facts that wake price, chain and strategist. **DESK_PLAN:** the lead's working plan (story + up to 5 items OPEN/SUPPORTED/WEAKENING/DEAD) replaces desk_so_far; head trader changes it with `order lead --plan`. **MY_RECORD:** each agent's calls with spot (VIX for vol) then and now; no scores. **DESK_LOG** at the close (day ranges, levels crossed, trades, ideas, calls, plan, the lead's lessons), read by the next 3 briefs as context. **Bias:** MOVE in the head trader's packet; when flat through ½ a day's SD (`mesh.move_sd`) or a level cross, the head trader is asked and the devil argues FOR; prompts: a pass needs a reason from today's data, a missed move is a cost; short covering into a heavy FII short can fuel a breakout. CLAUDE.md, `/desk-round`, README updated. Tests: `test_daycontext.py` (rewritten), conductor MOVE/LEVEL/plan-order tests, brief tests |
| P2 | **Wall anchors (ranks) changed strike when OI reshuffled** | run5: an inverted spread; i2's target "spot > CALL_WALL_3" fired 3 min after arming on a reshuffle (shadow +152; held, +2,515 at the flat); CALL_WALL_3 flipped 6 times in 25 min live | On an idea's first build Python fixes each wall anchor at its strike (`ideas.freeze`, `Idea.frozen`), for legs, trigger, invalidation and target, the shadow book and the position watches (`frozen_conditions`); IDEAS rows show `walls`; a note on the thread. Test `test_wall_anchors_are_fixed_at_their_strikes_from_the_first_build` |
| P4 | **The lead's brief described ended ideas as live** | 09:30: the brief talked about i1 and i2 while IDEAS was empty | The lead's packet gets `IDEAS_ENDED` (rejected, killed or dead since its last run, with why), once; prompt says to report them as ended. Test `test_the_lead_is_told_which_ideas_ended_since_it_last_ran` |
| P7 | **A challenge to an idea went unanswered by the strategist** | run5: vol's m264 on i6 at both head-trader rounds (mostly the B1 bug) | A CHALLENGE on the strategist's idea thread, or the devil's attack on it, wakes the strategist at once (OBJECTION), not after the reply gap. Test `test_an_objection_to_the_strategists_idea_wakes_it_at_once`. Check on the next replay with N4 |

D2–D4 are not in run5 (it started before them). They'll be measured on the next replay.

## Desk context and memory (agreed 29 Oct)

One owner, a size limit and a lifetime per layer; no new stores during the day.

| Layer | What | Owner | Lifetime |
|---|---|---|---|
| Facts | snapshots, each live feature's [open, low, high] today, level crosses, `LIVE_SCALE` | Python | day |
| Own memory | NOTEBOOK (current read, hypotheses) + MY_RECORD (its calls with spot/VIX then and now; the agent judges itself) | Python, from the agent's replies | day |
| Shared memory | DESK_PLAN (lead; replaces desk_so_far and the scenarios), BRIEF (request-only), TRADER_STATE (head trader), threads | lead, head trader | day |
| Across days | DESK_LOG in the trader-state file (facts, ideas, calls, plan, lessons); the brief reads the last 3 as context, never rules | Python + lead | kept |

Unchanged: board messages and threads, ideas and shadow book (results go to DESK_LOG), watches,
bookkeeping, risk state, journal.

## Proposed (waiting for your OK)

| # | Issue | Evidence | Proposed fix |
|---|---|---|---|
| P1 | **The plan and strategist propose trades Python can never accept.** Away from expiry, an intraday condor or fly cannot make money after costs, so they always fail the POP floor. S7 (always half size) must risk ≤ ₹5,000 for 1 lot, which the strategist doesn't know | i1 (S1) rejected at `POP_PCT 0.0` in every run; i2 S2 at 0.0; the plan's RANGE_PIN favours S1/S2. run5: i3 and i4 (S7 breakout call spreads, 10:31 and 10:34) both rejected "1 lot is more than half the max loss per trade". 4 of the first 4 ideas were unbuildable or died at once | Python publishes `VIABLE_TODAY` each minute: for each family, the best intraday POP and profit any structure can reach now, and whether it clears the filters. The strategist and morning plan see it and propose only what can pass |
| P3 | **Regime flicker costs head-trader rounds.** TREND flipped RANGE→UP→RANGE→UP at 09:40, 09:45 and 09:53; each flip is a full head-trader request with refreshes | run5 log | Hysteresis on the trend score (separate enter and exit levels), and/or a label must hold 10 minutes before it can trigger a request, plus no request for a label that returns to the value at the last request |
| P6 | **The lead re-escalates a split the head trader has already ruled on** | run5: 10:49 head trader passed on i6 citing vol's unanswered challenge (m264); 10:54 the lead escalated the same split again → another full request, same NO_TRADE. Live 29 Oct: 3 rounds on one price-vs-breadth split | The lead's packet shows the head trader's last ruling and the escalations since; Python drops an escalation whose message ids were all in front of the head trader at its last request, unless a referenced feature moved past a watch since |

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
| N8 | **Watch wakes are not paced** | run5: 30 watch-fire events, 99 watches set, 45 replaced, about 23 dropped as duplicates. D2 paces conversation wakes, but a fired watch still wakes one agent at once | Batch watch fires into the next heartbeat unless the watch concerns an armed idea or an open position; cap each seat at about 3 live watches, with a minimum lifetime |

## Built: new strategy family S6

| # | What | Detail |
|---|---|---|
| S6 | **Single long option, buying only.** Sidhant, 29 Oct: "only buying options, so call on uptrend and put on downtrend" | **Why:** spreads are slow for an intraday move. i2's 2-lot spread made ₹11.8 per Nifty point; a near-the-money call bought ~10:20 would have caught most of the ~150-point move. **Shape:** one leg, BUY; BULL → CE, BEAR → PE. No selling, no straddle (that's S5) |

Sidhant's decisions (built): stop at 35% of the premium lost, plus the idea's invalidation and the
S3/S7 trend exit; target = the idea's target conditions, else +50% of the premium (partial
booking waits for O2); time stop 30 minutes without profit; on the menu in UP/DOWN and
STRONG_UP/STRONG_DOWN in CHEAP and FAIR vol, full size; strike within 2 listed strikes of
`OC.ATM_STRIKE`; allowed on expiry day under the normal expiry-day cutoff; strategist ideas only
(the grid and its shadow baseline do not build S6).

**Next:** in the next replay, compare S6 with the spreads the desk proposed on the same
directional ideas (shadow book).

## Strategist: pace and mesh integration (29 Oct, from run6)

run6: the strategist took ~83 s and ~8k completion tokens per call (max 15.8k); the desk waited on it
108-277 s at a time; 4 rejected replies in run5/run6 each cost a full second call; 5 of 8 ideas
were unbuildable. Root causes: it waited the whole mesh, had no memory (no hypotheses field, stance
only IDEA/NO_NEW_IDEA, not on the tape), could not set watches, guessed Python's filters, and its
prompt contradicted the shared rules.

| # | Fix | Status |
|---|---|---|
| ST1 | Own lane: `work` starts its call in the background and never waits for it | built |
| ST2 | Mesh member: analyst reply + `bias` (stance on the tape for specialists, lead, head trader), hypotheses in its notebook, watches that wake it, 3 posts | built |
| ST3 | Mistake causes: show which ideas were revised (IDEAS.DONE `revisable`); plain scale rule; drop a bad condition (a trigger or invalidation keeps at least one) or a stale revises/replaces instead of rejecting the reply; every agent sees what was dropped (DESK.DROPPED) | built |
| ST4 | MENU: the standard shapes at the money (S6, S3, S4 each way; S5) priced every minute exactly as an idea is built (`desk.ideas.menu`), with the numbers or the reason it would be rejected | built |
| ST5 | Packet ordered slowest-changing first (plan levels, the day's plan with its live parts last, head trader, market, ideas, desk); prompt rewritten around its one job (read the desk, then: an idea, a setup to wait for with a watch, or nothing), MENU-first | built |

## Risk and position management (29 Oct, docs/RISK_DESIGN.md)

Supersedes R1-R7 and O1-O8 below with Sidhant's agreed design: a Trade Card per trade (thesis
stop, T1, T2, time limit), 1/2/3 lots by conviction, Rs 3,000 a lot at the stop, Rs 20,000
daily stop on stop-losses, Rs 36,000 expiry cap, Rs 1,20,000 capital in use, losing streak and
profit lock, and two agents (Risk Officer, Trade Manager).

| # | Step | Status |
|---|---|---|
| RK1a | Trade Card and pricer (`desk/card.py`): P&L at any spot level, loss at the stop, gains at T1/T2, win rate needed, checks; Python drafts a card from the idea | built |
| RK1b | 1/2/3-lot sizing replaces FULL/HALF; new gate limits; the arbitrary filters (R:R >= 1.5 at expiry, condor credit, POP floor, reachable target) removed | built |
| RK1c | Exits by the card every 10 s: thesis stop, backstop (1.5x the planned loss), T1 books half and moves the stop to breakeven, trail (40% giveback), T2, time limit; partial booking in the paper broker and the shadow book | built |
| RK2 | Risk Officer agent: writes each idea's card from its priced LEVELS (GO / NO_GO, stop, T1, T2, time limit, lots), in its own lane; entry needs its GO; asked before a request if an armed idea has no card | built |
| RK3 | Trade Manager agent: wakes on position events from POSITIONS (entered, T1, giveback, near the stop, time running out, trend change, 30 min to the flat, 15-min heartbeat, questions); recommends TIGHTEN / BOOK / EXIT / RAISE_TARGET, each put to the head trader at once; the head trader approves (`approve`, `--approve`); Python applies only risk-reducing changes | built |
| RK4 | Book view (RISK.EXPOSURE, BOOK.EXPOSURE): the open trades together: LONG / SHORT / FLAT, rupees per Nifty point, decay per hour, P&L if spot moves a normal 30 minutes or to the flat either way; seen by the risk officer, the trade manager and the head trader; no new limit (the stops' total is capped by the daily stop) | built |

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

## Built: pace and the OpenCode gateway (30 Oct, branch `claude/mesh-pace-opencode`)

From a search of open-source agent desks (TradingAgents, Letta) and the OpenCode Go docs.

| # | Change | Why |
|---|---|---|
| P8 | **The lead runs in its own lane** (like the strategist): `work` no longer waits for it; its escalation counts at the next `work` | 29 Oct 13:41: the lead wrote 9,529 tokens and no specialist could wake for 79 s |
| P9 | **Before a request the devil runs while the lead writes** | The devil does not read the lead's new brief; the request now waits for the slower of the two, not both |
| P10 | **Empty sections say so** (NOTEBOOK, TAPE, DESK_PLAN, INBOX; the lead's IDEAS; the head trader's DEVIL: "NOT RUN: ...") | The prompts point to them; a missing one invites the model to supply the other side (TradingAgents #1176). `/desk-round` printed `DEVIL none` on MOVE rounds |
| P11 | **One OpenCode session per seat** (run id + hash of the seat's system prompt) | Go routes each session to its prompt cache; all nine seats shared one id |
| P12 | **Log reasoning tokens and the Go allowance ($) per call**; default URL `https://opencode.ai/inference/go/openai/v1` | Cost and reasoning share per seat; the docs' current endpoint (the old `zen/go/v1` still answers). OpenCode v2 is the app and its API, not the inference URL |

## Pre-live coherence audit (30 Oct, branch `claude/friendly-galileo-2v787b`)

Traced regime → ideas → risk officer → head trader → gate → fill → card exits → trade manager →
restart. Found and built (Sidhant's calls):

| # | Change | Why |
|---|---|---|
| A1 | **An idea's target conditions count as T1** on a position with a card (book half with 2+ lots, else stop to breakeven; the trail and T2 run the rest). Not in profit or T1 done: nothing closes, the trade manager is woken (POSITIONS `TARGET_HELD`). The shadow book does the same | They closed **all lots at once**, skipping T1, the trail and T2, and never checked P&L: reproduced, a 3-lot trade fully closed before T1 at a loss |
| A2 | **Approved TIGHTEN / RAISE_TARGET and the trail's peak are saved** to state.json | Lost on a restart: the stop went back to the wider one and the trail restarted from an old peak |
| A3 | RISK, EXPOSURE and POSITIONS are built **after** the minute's idea events | A target taken as T1 reached the trade manager a minute late |
| A4 | **Regime is context, not a gate** (prompts, `/desk-round`, docs). EVENT_RISK stays a hard block on short premium; the matrix keeps driving the grid (shadow baseline); label changes keep triggering head-trader rounds | Already true in code for ideas (`matrix` IN/OUT never blocked); the docs and playbook still said the matrix decides. Calibration: trend labels 34–38% balanced accuracy over 3 classes |

Checked and coherent: entry needs ARMED + built + the risk officer's GO card passing Python's
checks + 3 of 4 fresh specialist reads + re-price within 10% + fresh data + the gate (per-lot
loss at the stop, daily stop over realised losses and every open stop, expiry cap, capital,
streak sizing); card exits every 10 s; trade-manager recs only reduce risk and need the head
trader's approval; kill switches and the profit lock flatten; locks are taken desk → ideas
everywhere.

Open, not built:
- A TIGHTEN leaves the trade's `at_stop` (and so RISK_ROOM) at the old, wider stop: conservative
  (it can only block a second trade, never allow too much risk).
- The shadow book closes an idea's virtual trade when its invalidation holds; a real position
  instead puts an exit review to the head trader. Intended as a proxy; note when reading
  ideas-vs-grid results.
- STRATEGY_PLAYBOOK's per-family "Exit" lines describe the grid's family rules; entered ideas
  exit by their card. A note was added above the matrix; the family sections were not rewritten.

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
