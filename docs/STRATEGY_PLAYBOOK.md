# Nifty Options Desk: Strategy Playbook (v0.2)

**Desk mandate:** ₹2,00,000 capital, 10% daily loss limit, **intraday only** (every position flat by 15:15, nothing carried overnight).

## 0. The one rule: Python computes, agents interpret

Every number on this desk is produced by deterministic, unit-tested Python. The LLM agents never add, multiply, estimate a greek, size a position or pick a strike price by arithmetic.

| Layer | Who | Does | Never does |
|---|---|---|---|
| Data + features | Python | Ticks, candles, greeks check, IV, OI, breadth, every indicator | — |
| Regime classifier | Python | Rule-based labels from features (trend / vol / positioning) | — |
| Trade builder + pricing engine | Python | Builds the head trader's ticket into legs at listed strikes, prices at executable quotes, sizes, costs, scores and checks it (max loss, breakevens, POP, EV after costs) | — |
| Analysts | DeepSeek | Read a feature block, return a structured read (stance, headline, reasoning citing feature IDs, structures favoured/avoided, levels as feature IDs) | Produce new numbers |
| Desk lead | DeepSeek | Distils the reads into a brief (agreement, splits, open questions) and a trade idea as a ticket | Produce new numbers |
| Head trader | Claude | Owns the trade: chooses structure, direction and strikes by reference (ATM+n, delta, a feature id such as a wall), FULL/HALF, or `NO_TRADE`; requests exits | Type strike prices, lots, stops or targets |
| Risk gate | Python | Hard accept/reject. No override path for any agent | — |
| Exits | Python | Mechanical stops/targets/time exits. Claude may *request* an early exit, never delay one | — |

**Enforcement, not just prompting**

- Analyst, lead and trader outputs are strict JSON schemas made of enums, `feature_id` references, structure codes and strike references. Free text is allowed only in the reasoning fields (`headline`, `rationale`, `thesis`, ...), and is number-checked.
- A validator rejects any output whose `rationale` contains a number that does not appear verbatim in the input packet (so agents can quote numbers, never create them). On rejection: one retry, then that analyst is marked `ABSTAIN`.
- Every packet sent to an agent and every reply is logged with a hash, so any decision can be replayed.

## 1. Feature set (all Python, recomputed every 1 min; tick-level where noted)

Each feature has a stable ID the agents cite (e.g. `VOL.IV_PCTL_1Y`).

**Spot / futures (`PX.*`)**
- VWAP and distance from VWAP in ATR units; EMA 9/21/50 on 5-min; slope sign; ADX(14) 15-min
- Opening range (09:15–09:30) high/low, breakout state
- Previous day high/low/close, CPR (central pivot range) width
- Futures basis (fut − spot), annualised basis vs cost of carry, basis z-score
- Futures OI change × price change → `LONG_BUILDUP / SHORT_BUILDUP / SHORT_COVERING / LONG_UNWINDING`
- Rollover % and roll cost near monthly expiry

**Options chain (`OC.*`)**
- PCR (OI) and PCR (change in OI), intraday PCR trend
- Call/put OI walls (top-3 strikes by OI and by OI change), wall shift since open
- Max pain and distance of spot from max pain
- Per-strike IV, IV recomputed by our own Black-76 solver and checked against Upstox greeks (mismatch flag if >0.5 vol pts)
- Expected move to expiry = ATM straddle price; implied 1-SD range

**Volatility (`VOL.*`)**
- India VIX level, change, VIX vs ATM IV spread
- ATM IV percentile and rank (1y), realized vol (10/20d close-to-close and intraday Parkinson)
- Variance risk premium = ATM IV − realized vol
- 25-delta skew (put IV − call IV) and its percentile
- Term structure: weekly ATM IV vs monthly ATM IV
- Squeeze flag: Bollinger width percentile < 20 and ATR falling

**Breadth (`BR.*`)**
- All 50 workbook constituents: advance/decline stock counts; % advancing and % above VWAP weighted by live free-float market cap
- Estimated point contribution to Nifty using previous-close free-float weights; live weights appear in `BR.WEIGHTS`
- Bank/financials vs rest divergence (HDFCBK + ICICIBK + KOTAK + AXIS + SBI vs others)

**Calendar (`EV.*`)**
- Days/hours to weekly & monthly expiry, RBI policy, Union Budget, US CPI/FOMC, heavyweight results, holidays. Loaded from a maintained YAML calendar.

## 2. Regime classifier (Python, rule-based, logged every minute)

Three independent axes, each a discrete label:

| Axis | Labels | Primary inputs |
|---|---|---|
| Trend | `STRONG_UP`, `UP`, `RANGE`, `DOWN`, `STRONG_DOWN` | ADX, EMA stack, VWAP side, OR breakout, futures OI build-up, breadth |
| Volatility | `CHEAP`, `FAIR`, `RICH`, `EXPANDING` | IV percentile, VRP, VIX change, squeeze flag |
| Positioning | `PUT_SUPPORTED`, `CALL_CAPPED`, `PINNED`, `UNANCHORED` | OI walls, PCR, max-pain distance, wall shifts |

Plus an `EVENT_RISK` boolean (event before the candidate's expiry).

Thresholds live in `config/regime.yaml` and are tuned in backtest, never by an agent.

## 3. Strategy menu

All strategies are **defined-risk**. No naked short options, ever. Strikes are chosen by Python by **delta and OI**, not by eyeballing.

### S1. Iron condor (range, rich vol)
- **When:** Trend `RANGE`, Vol `RICH` or `FAIR` with VRP > 0, no `EVENT_RISK`. Nearest weekly expiry, best on expiry day and the day before when intraday theta is largest. Entry window 09:45–13:00.
- **Build:** short strikes at ~15–20Δ, adjusted outward to sit beyond the nearest OI wall; long wings 100–200 pts further out.
- **Filter:** credit ≥ 1/4 of wing width (1/3 is the positional rule of thumb; intraday near-expiry credits are thinner); both short strikes outside the expected move.
- **Exit:** take profit at 30–40% of credit (less decay is available inside one session); stop when position loss = 1.5× credit OR a short strike's delta > 0.30 OR spot touches a short strike; flat by 15:15.

### S2. Iron butterfly (pinned, expiry week)
- **When:** Positioning `PINNED` (spot within 0.3% of max pain and of a heavy straddle OI strike), Vol `RICH`, Trend `RANGE`, expiry day or day before.
- **Build:** short ATM straddle + wings at ± expected move.
- **Exit:** 25–35% of credit profit target (fly profits decay fast and reverse fast); hard stop at 1× credit; flat by 14:45.

### S3. Directional debit spread (trend, cheap/fair vol)
- **When:** Trend `UP/STRONG_UP` (bull call) or `DOWN/STRONG_DOWN` (bear put), Vol `CHEAP/FAIR`, confirmed by futures build-up + weighted breadth (≥ 60% advancing for bullish, ≤ 40% for bearish) + OR breakout.
- **Build:** buy ~ATM/0.55Δ, sell next wall strike or ~0.25Δ. Use the next weekly expiry rather than the expiring one on expiry day, so gamma doesn't swing the spread.
- **Filter:** reward:risk ≥ 1.5 to the short strike.
- **Exit:** target 60–75% of max value; stop on 50% of debit lost OR trend label flips to opposite / `RANGE` for 15 consecutive minutes; time stop after 60 minutes without progress; flat by 15:15.

### S4. Directional credit spread (trend, rich vol)
- **When:** Trend `UP/DOWN` but Vol `RICH` (premium is expensive, so sell it rather than buy it).
- **Build:** bull put spread with short strike below the put OI wall (or bear call above the call wall), ~20–25Δ short.
- **Exit:** 40–50% profit, stop at 1.5× credit or wall break (spot closes 5-min candle through the wall strike); flat by 15:15.

### S5. Long strangle / straddle (volatility expansion)
- **When:** Vol `CHEAP` + intraday squeeze flag (5-min Bollinger width in its bottom 20% for the day), or a scheduled intraday event (e.g. RBI policy announcement) with IV not yet bid. Positioning `UNANCHORED`.
- **Build:** buy ATM straddle or 0.30Δ strangle in the nearest weekly (next weekly on expiry day).
- **Exit:** take profit at +30–50%; stop at −25% (intraday theta is unforgiving); exit straight after the event's first move; flat by 15:15.

### S6. Calendar / diagonal: dropped
Needs positions carried across days, which the intraday-only mandate rules out.

### S7. Opening-range breakout with spread (intraday)
- **When:** 09:30 OR range < 0.6× 20-day average OR range, break with volume and breadth confirmation, futures OI rising in the direction.
- **Build:** debit spread in the nearest weekly, small size (half normal risk).
- **Exit:** OR midpoint as stop (on the underlying), 2× OR range as target, flat by 15:10.

### Selection matrix (what is allowed in each regime)

| Trend ↓ / Vol → | CHEAP | FAIR | RICH | EXPANDING |
|---|---|---|---|---|
| STRONG_UP / STRONG_DOWN | S3, S7 | S3, S7 | S4 | S3 (half size) |
| UP / DOWN | S3 | S3, S4 | S4 | none |
| RANGE | S5 (if squeeze) | S1 | S1, S2 | none |

`EVENT_RISK` disables S1/S2/S4 for the affected expiry and enables S5. If no cell fits, the answer is `NO_TRADE`, which is the default.

Since 2026-10-28 (head-trader ownership) the matrix is a **hint, not a gate**: it is shown as `REGIME.PLAYBOOK`, and a ticket outside it is built with a note. What stays hard: no short premium (S1/S2/S4) with an event before the close, the half-size cells, S7 at half risk, and every filter in section 4.

## 4. Candidate generation and scoring (Python)

The head trader (or the desk lead's idea) names the structure, direction and where each strike goes, by reference (`desk/ticket.py`); with no legs, Python enumerates the playbook's strike combinations for that structure and takes the best-scored one. Every built trade carries:

- Legs (instrument keys, side, lots), net premium, max profit, max loss, breakevens
- Probability of profit (from IV-implied lognormal), and expected value after costs
- Net delta/gamma/theta/vega, margin required (Upstox margin API)
- Liquidity score: bid-ask spread % and depth of each leg; candidates with any leg spread > 2% of premium or OI below a floor are dropped
- Cost model (Dhan, `config/costs.yaml`, `desk/costs.py`): per executed order ₹20 brokerage, STT 0.15% of sell-side premium, NSE exchange 0.03553%, SEBI 0.0001%, stamp 0.003% on buys, GST 18% on brokerage + exchange + SEBI; plus slippage = half spread + 1 tick per leg. F&O statutory rates are from third-party Dhan calculators; verify against the first contract note.
- **Everything is net of these charges**: breakevens, POP, EV, max loss/profit and sizing for candidates; paper fills, mark-to-market, realized P&L, the daily stop and kill switches; and the trade journal (gross, charges breakdown, net).
- **Positive net EV rule (all strategies):** a trade whose expected value after costs is ≤ 0 is refused (the head trader sees why). EV uses the forecast-vol distribution while POP uses implied vol, so a high-POP condor can still be rejected when realized vol is forecast above implied.

Score = EV per rupee of max loss, penalised for liquidity and for net vega that fights the vol regime. Ties broken towards fewer legs.

## 5. Agent workflow per decision cycle

The mesh desk (README, "Mesh desk") replaced the fixed 15-minute cycle: specialists wake for a
reason, and the head trader is asked when something changed and at least every 30 minutes.

1. Python builds the snapshot every minute (features, regime labels, thresholds, history).
2. Four DeepSeek specialists (price & futures, options chain, volatility & events, breadth) each
   read their sections and return a structured read: stance, conviction, headline, reasoning,
   evidence ids, structures favoured/avoided, hypotheses, and (price, chain) support/resistance
   as feature ids. They talk on the desk board (ask, answer, support, challenge).
3. The desk lead (DeepSeek) distils the reads: what the desk agrees on, splits with both sides,
   open questions, and a trade idea as a ticket built from the specialists' levels.
4. Python prices the idea; the devil's advocate attacks it (or the trade the head trader
   challenged, or the desk's lean).
5. Claude (head trader) decides on that work and returns `{action: ENTER|NO_TRADE|EXIT_REQUEST,
   trade: {structure, direction, legs: [{action, side, at}]}, size_choice: FULL|HALF, thesis,
   invalidation, inval}`.
6. Python builds the ticket, re-prices it, checks coverage and the risk gate, fills on paper,
   and the exit manager owns the position from there.

## 6. Hard risk limits (Python, config, no agent override)

Capital, daily stop and per-trade limit set by Sidhant; the rest derived from them (marked *).

| Limit | Value |
|---|---|
| Capital | ₹2,00,000 |
| Max daily loss (kill-switch, flat + no new trades) | 10% = ₹20,000 |
| Max loss per trade | 5% = ₹10,000 (worst case at expiry incl. costs; two full losses = daily stop) |
| Max weekly loss* (desk paused until manual reset) | 20% = ₹40,000 |
| Max open structures* | 2 |
| Max lots per structure* | sized so max loss ≤ ₹10,000; hard cap 4 (lot size read from the instrument master, never hardcoded) |
| Portfolio net vega / delta caps | config, in ₹ per 1 vol pt / per 1% move |
| Margin utilisation* | ≤ 60% |
| No new entries | before 09:30, after 14:30 (13:30 on expiry day) |
| Forced flat (all positions) | 15:15 |
| Overnight positions | never |
| Data staleness | no new trades if any leg's tick is > 5 s old or the feed reconnected < 60 s ago |
| Consecutive losses | after 3, size halves for the rest of the day |

## 7. Validation before anything goes live

1. **Unit tests** for every feature and pricer against hand-checked values.
2. **Backtest** using Upstox historical candles (index, futures) and the expired-instruments API for past option contracts (to confirm on Sidhant's plan). Backtests run the same Python engine with agents stubbed by a rule-based selector, so we measure the strategies, not the LLMs.
3. **Walk-forward** tuning of `regime.yaml` thresholds; no parameter fitted on the period it is tested on.
4. **Paper trading** with agents for at least 4 expiry weeks; report per-strategy win rate, average win/loss, max drawdown, slippage vs model, and how the head trader's tickets compare with the lead's ideas and the playbook's default constructions.
5. Live trading only after Sidhant explicitly approves, starting at 1 lot.

## 8. Decisions log

- 2026-10-28: Capital ₹2L, 10% daily loss limit, intraday only (Sidhant). S6 calendars dropped as a result.
- 2026-10-28: Max loss per trade 5% (₹10,000), sized on the structure's worst case (Sidhant).
- 2026-10-28: Code lives in C:\Trading\NIFTY_v1 on Sidhant's machine.
- 2026-10-28: Trades evaluated net of Dhan charges (Sidhant).
- 2026-10-28: Reject any candidate with expected value ≤ 0 after costs, every strategy (Sidhant).
- 2026-10-28: The head trader owns the trade (structure, direction, strikes by reference); Python builds, prices, sizes and checks it. The regime matrix becomes a hint. The trader reads the desk's distilled work, not the raw market.
- 2026-10-28: IV and greeks computed locally (Black-76 on the put-call-parity forward, from the latest bid/ask mid or LTP); Upstox's values kept only for comparison (Sidhant).
