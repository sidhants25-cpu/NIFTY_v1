# Nifty Options Desk: Strategy Playbook (v0.2)

**Desk mandate:** ₹2,00,000 capital, 10% daily loss limit, **intraday only** (every position flat by 15:15, nothing carried overnight).

## 0. The one rule: Python computes, agents interpret

Every number on this desk is produced by deterministic, unit-tested Python. The LLM agents never add, multiply, estimate a greek, size a position or pick a strike price by arithmetic.

| Layer | Who | Does | Never does |
|---|---|---|---|
| Data + features | Python | Ticks, candles, greeks check, IV, OI, breadth, every indicator | — |
| Regime classifier | Python | Rule-based labels from features (trend / vol / positioning) | — |
| Strategy engine | Python | Generates fully priced candidate trades (strikes, lots, max loss, breakevens, POP, net greeks, all after costs) | — |
| Analysts | DeepSeek | Read a feature block, return a categorical view + rationale citing feature IDs | Produce new numbers |
| Head trader | Claude | Chooses one `candidate_id` or `NO_TRADE`, or picks from enumerated variants Python already priced | Invent strikes, size, prices |
| Risk gate | Python | Hard accept/reject. No override path for any agent | — |
| Exits | Python | Mechanical stops/targets/time exits. Claude may *request* an early exit, never delay one | — |

**Enforcement, not just prompting**

- Analyst and trader outputs are strict JSON schemas made of enums, `feature_id` references and `candidate_id` references. Free text is allowed only in `rationale`.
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
- **Entered from a trade idea** (docs/TRADE_IDEAS_DESIGN.md): the idea's target conditions, or without any its one-SD profit level (`today.PNL_UP_1SD` / `PNL_DOWN_1SD`), replace the max-value target, which an intraday position cannot reach. Stops are unchanged.

### S4. Directional credit spread (trend, rich vol)
- **When:** Trend `UP/DOWN` but Vol `RICH` (premium is expensive, so sell it rather than buy it).
- **Build:** bull put spread with short strike below the put OI wall (or bear call above the call wall), ~20–25Δ short.
- **Exit:** 40–50% profit, stop at 1.5× credit or wall break (spot closes 5-min candle through the wall strike); flat by 15:15.

### S5. Long strangle / straddle (volatility expansion)
- **When:** Vol `CHEAP` + intraday squeeze flag (5-min Bollinger width in its bottom 20% for the day), or a scheduled intraday event (e.g. RBI policy announcement) with IV not yet bid. Positioning `UNANCHORED`.
- **Build:** buy ATM straddle or 0.30Δ strangle in the nearest weekly (next weekly on expiry day).
- **Exit:** take profit at +30–50%; stop at −25% (intraday theta is unforgiving); exit straight after the event's first move; flat by 15:15.

### S6. Long call / long put (intraday directional, buying only)
Decided 29 Oct: "only buying options, so call on uptrend and put on downtrend". Replaces the dropped calendar/diagonal (it needed positions carried across days).
- **When:** Trend `UP/STRONG_UP` (call) or `DOWN/STRONG_DOWN` (put), Vol `CHEAP/FAIR`. Meant for a fast intraday move, where a spread's capped delta makes too little per Nifty point.
- **Build:** strategist ideas only (the grid does not build S6). One leg, BUY: BULL buys a CE, BEAR buys a PE. Strike anchored like the other families, within 2 listed strikes of `OC.ATM_STRIKE`. Nearest weekly, expiry day included (under the expiry-day entry cutoff).
- **Risk:** defined: max loss is the premium plus costs, and lots are sized on that.
- **Exit:** the idea's target conditions; without any, +50% of the premium. Stop at 35% of the premium lost, the idea's invalidation (exit review to the head trader), or the trend label turning against it for two minutes; time stop after 30 minutes without profit; flat by 15:15.

### S7. Opening-range breakout with spread (intraday)
- **When:** 09:30 OR range < 0.6× 20-day average OR range, break with volume and breadth confirmation, futures OI rising in the direction.
- **Build:** debit spread in the nearest weekly, small size (half normal risk).
- **Exit:** OR midpoint as stop (on the underlying), 2× OR range as target, flat by 15:10.

### Selection matrix (the grid's menu; context for ideas)

Since 30 Oct 2026 the matrix gates only the grid (the shadow book's baseline). The strategist's ideas show it as `matrix` IN or OUT, which never blocks an entry; EVENT_RISK still blocks short premium. Entered ideas exit by their Trade Card (docs/RISK_DESIGN.md), not by the family exit rules below, which now apply only to the grid's shadow trades; an idea's target conditions count as T1 when the trade is in profit.

| Trend ↓ / Vol → | CHEAP | FAIR | RICH | EXPANDING |
|---|---|---|---|---|
| STRONG_UP / STRONG_DOWN | S3, S6, S7 | S3, S6, S7 | S4 | S3 (half size) |
| UP / DOWN | S3, S6 | S3, S4, S6 | S4 | none |
| RANGE | S5 (if squeeze) | S1 | S1, S2 | none |

`EVENT_RISK` disables S1/S2/S4 for the affected expiry and enables S5. If no cell fits, the answer is `NO_TRADE`, which is the default.

## 4. Candidate generation and scoring (Python)

For every allowed strategy, Python enumerates strike combinations and keeps the best 3–5 per strategy. Each candidate carries:

- Legs (instrument keys, side, lots), net premium, max profit, max loss, breakevens
- Probability of profit (from IV-implied lognormal), net of costs
- Net delta/gamma/theta/vega, margin required (Upstox margin API)
- Liquidity score: bid-ask spread % and depth of each leg; candidates with any leg spread > 2% of premium or OI below a floor are dropped
- Cost model (Dhan, `config/costs.yaml`, `desk/costs.py`): per executed order ₹20 brokerage, STT 0.15% of sell-side premium, NSE exchange 0.03553%, SEBI 0.0001%, stamp 0.003% on buys, GST 18% on brokerage + exchange + SEBI; plus slippage = half spread + 1 tick per leg. F&O statutory rates are from third-party Dhan calculators; verify against the first contract note.
- **Everything is net of these charges**: breakevens, POP, max loss/profit and sizing for candidates; paper fills, mark-to-market, realized P&L, the daily stop and kill switches; and the trade journal (gross, charges breakdown, net).
- **No expected-value filter** (removed 2026-10-29): with no directional model, every debit spread priced on a zero-drift distribution shows a loss, so the rule vetoed every directional trade. Candidates are filtered on risk instead: liquidity, max loss per trade, reward:risk and credit floors; the edge comes from the desk's read.

Score = POP × reward:risk (reward:risk capped at 3 for unbounded payoffs), penalised for wide spreads and extra legs.

## 5. Agent workflow per decision cycle

Cycles run at 09:30, then every 15 minutes until 14:30, plus on triggers (OR breakout, VIX move > 5% intraday, wall shift, stop hit).

1. Python builds a **market packet** (features + regime labels + top candidates).
2. Five DeepSeek analysts run in parallel, each given only its section:
   - **Price & futures** → `{bias: BULL|BEAR|NEUTRAL, conviction: LOW|MED|HIGH, evidence: [feature_ids], rationale}`
   - **Options chain & OI** → `{support_strike_ref, resistance_strike_ref, positioning_view, ...}` (strike refs must exist in the packet)
   - **Volatility** → `{vol_view: SELL_PREMIUM|BUY_PREMIUM|NEUTRAL, ...}`
   - **Breadth** → `{confirms_trend: YES|NO|MIXED, leaders: [symbols from packet], ...}`
   - **Event & risk** → `{event_flags: [...], recommend_size: FULL|HALF|NONE}`
   - Plus a **devil's advocate** analyst that must argue against the leading candidate.
3. Claude (head trader) receives the analyst JSONs + candidate table and returns `{action: ENTER|NO_TRADE|EXIT_REQUEST, candidate_id, size_choice: FULL|HALF, thesis, invalidation}`. `thesis` and `invalidation` are logged to the journal.
4. Python risk gate decides. Paper engine fills. Python exit manager owns the position from here.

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
4. **Paper trading** with agents for at least 4 expiry weeks; report per-strategy win rate, average win/loss, max drawdown, slippage vs model, and how often Claude's choice beat the top-scored candidate.
5. Live trading only after Sidhant explicitly approves, starting at 1 lot.

## 8. Decisions log

- 2026-10-28: Capital ₹2L, 10% daily loss limit, intraday only (Sidhant). S6 calendars dropped as a result.
- 2026-10-28: Max loss per trade 5% (₹10,000), sized on the structure's worst case (Sidhant).
- 2026-10-28: Code lives in C:\Trading\NIFTY_v1 on Sidhant's machine.
- 2026-10-28: Trades evaluated net of Dhan charges (Sidhant).
- 2026-10-28: Reject any candidate with expected value ≤ 0 after costs, every strategy (Sidhant). Removed 2026-10-29 (Sidhant): it blocked every directional trade.
- 2026-10-28: IV and greeks computed locally (Black-76 on the put-call-parity forward, from the latest bid/ask mid or LTP); Upstox's values kept only for comparison (Sidhant).
