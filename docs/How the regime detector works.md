# How the regime detector works

Oct 28, 2026 · @Sidhant Singhal

## Summary

The regime detector is a set of fixed if/then rules in Python (`desk/regime.py`, thresholds in `config/regime.yaml`). It runs at the start of every decision round. Nothing in it is learned, and no agent touches it: it reads numbers Python has already computed and turns them into four labels.

| Output | Possible values | What it answers |
| --- | --- | --- |
| Trend | STRONG\_UP, UP, RANGE, DOWN, STRONG\_DOWN | Is Nifty going somewhere today, and how hard? |
| Volatility | CHEAP, FAIR, RICH, EXPANDING | Are options cheap or expensive to own right now? |
| Positioning | PUT\_SUPPORTED, CALL\_CAPPED, PINNED, UNANCHORED | Where is option open interest likely to hold price? |
| Event risk | yes / no | Is a scheduled event due before the close? |

**The regime is context, not a gate** (decided 30 Oct 2026). Trend and volatility pick a cell in the selection matrix; each trade idea shows whether its family is IN or OUT of that cell, but OUT never blocks an entry. Only event risk is a hard rule: with EVENT\_RISK no short-premium idea (S1, S2, S4) can be entered. The matrix still drives the grid, whose top candidate goes into the shadow book as the baseline the ideas must beat, so the desk keeps measuring whether the matrix adds anything. Why: the October calibration (docs/REGIME\_CALIBRATION\_2026-10.md) found the trend labels' balanced accuracy at 34-38% over three classes, close to chance, and RICH vol did not mean options were cheap to sell. Regime label changes (held 3 minutes) still wake the specialists and the trade manager and trigger a head-trader round. Positioning does not change the menu; it is evidence the analysts use.

Every label carries the evidence that produced it (each vote and the key feature values), so the analysts can cite feature ids instead of doing any math.

## Inputs

The detector reads 19 numbers, all computed in `desk/snapshot.py` from Upstox data. The ones that matter most:

| Feature id | What it is | How Python gets it |
| --- | --- | --- |
| PX.EMA9\_5M, EMA21\_5M, EMA50\_5M | Fast, medium and slow moving averages | 5-minute Nifty closes |
| PX.VWAP | Volume-weighted average price | Futures VWAP for the session, shifted by the live futures–spot basis (the index itself has no volume) |
| PX.OR\_HIGH, OR\_LOW | Opening range | High and low of the first 15 minutes (09:15–09:30) |
| PX.ADX\_15M | Trend strength, no direction | ADX on 15-minute bars |
| PX.FUT\_BUILDUP | Futures price change vs OI change | Price up + OI up = LONG\_BUILDUP, price down + OI up = SHORT\_BUILDUP, price up + OI down = SHORT\_COVERING, price down + OI down = LONG\_UNWINDING; NEUTRAL if price moved < 0.05% or OI < 0.5% since yesterday |
| BR.PCT\_ADVANCING | Breadth | % of live free-float market cap in constituents trading above yesterday's close |
| VOL.VIX\_CHG\_PCT | Intraday VIX move | India VIX now vs yesterday's close |
| VOL.IV\_PCTL\_1Y | How high vol is vs the past year | Where today's VIX sits among the last 252 daily VIX closes (0 = lowest, 100 = highest) |
| VOL.VRP | Volatility risk premium | ATM implied vol minus 20-day realized vol, in vol points |
| OC.PCR\_OI | Put/call ratio | Total put OI ÷ total call OI, nearest weekly expiry |
| OC.MAX\_PAIN | Max pain strike | The strike where option buyers in aggregate lose the most at expiry |
| OC.CALL\_WALLS, PUT\_WALLS | OI walls | Strikes with the largest call and put open interest |
| OC.EXPECTED\_MOVE | Market-implied move to expiry | Price of the ATM straddle |
| EV.EVENT\_BEFORE\_CLOSE | Scheduled event | Any event in `config/events.yaml` between now and the close |

## Trend: five votes, gated by ADX

Five independent checks each vote +1 (bullish), −1 (bearish) or 0 (no opinion). The trend score is their sum, so it runs from −5 to +5.

| Vote | +1 when | −1 when | 0 otherwise |
| --- | --- | --- | --- |
| EMA stack | EMA9 > EMA21 > EMA50 | EMA9 < EMA21 < EMA50 | Averages tangled |
| VWAP side | Spot above VWAP | Spot below VWAP | — |
| Opening-range break | Spot above OR high | Spot below OR low | Inside the opening range |
| Futures build-up | LONG\_BUILDUP or SHORT\_COVERING | SHORT\_BUILDUP or LONG\_UNWINDING | NEUTRAL |
| Breadth | ≥ 60% of heavyweights up | ≤ 40% up | 40–60% |

ADX has no direction, so it does not vote. It decides how much to believe the score. The rules run in this order:

1. **RANGE** if |score| < 2, or if ADX < 20 and |score| < 4. A weak score is a range day; a middling score with no trend strength is too.
2. **STRONG\_UP / STRONG\_DOWN** if |score| ≥ 4 and ADX ≥ 30. Nearly every check agrees and the move has force.
3. **UP / DOWN** for everything else, with the sign of the score.

So a score of +3 with ADX 25 is UP; +3 with ADX 15 is RANGE; +4 with ADX 15 is UP (four agreeing votes override weak ADX, but not enough for STRONG); +5 with ADX 32 is STRONG\_UP.

## Volatility: four labels, first match wins

1. **EXPANDING** if VIX is up 5% or more since yesterday's close. Vol is moving now, so neither selling nor buying premium is safe at normal size. This check runs first and overrides the others.
2. **CHEAP** if today's VIX is in the bottom 25% of the past year (IV percentile ≤ 25). Owning options is cheap.
3. **RICH** if IV percentile is ≥ 60 *and* VRP > 0, meaning implied vol is high for the year and also above what Nifty has actually been moving (20-day realized vol). Both are needed: high VIX alone is not enough if the market really is that volatile.
4. **FAIR** otherwise.

The VRP condition is why the same VIX level can be FAIR one week and RICH the next: it depends on how much Nifty has actually moved recently.

## Positioning and event risk

Positioning reads the option chain for where large open interest is likely to hold price. First match wins:

1. **PINNED** if spot is within 0.3% of max pain *and* the biggest call wall and biggest put wall are both within 2 strikes (100 points) of spot. Writers are concentrated right around the price, which tends to keep it there into expiry.
2. **PUT\_SUPPORTED** if PCR ≥ 1.2 *and* one of the top-3 put walls sits between spot and spot minus the expected move. Heavy put writing just below acts as a floor.
3. **CALL\_CAPPED** if PCR ≤ 0.8 *and* one of the top-3 call walls sits between spot and spot plus the expected move. Heavy call writing just above acts as a ceiling.
4. **UNANCHORED** otherwise. No nearby wall to lean on.

Positioning does not change which strategies are allowed. It feeds the chain analyst and me: for example, a PUT\_SUPPORTED reading favours a bull put spread over a bear call spread, and tells us where to put short strikes.

**Event risk** is yes when any event listed in `config/events.yaml` (RBI policy, Fed, CPI, budget and so on) falls between now and the close. You maintain that file; the desk does not look events up.

## Selection matrix: from regime to strategies

Trend picks the row, volatility picks the column, and the cell is the list of strategies the grid builds candidates for (the shadow book's baseline). For the strategist's ideas, which are what the head trader enters, the cell is shown as `matrix` IN or OUT: context, not a rule.

| Trend \\ Vol | CHEAP | FAIR | RICH | EXPANDING |
| --- | --- | --- | --- | --- |
| STRONG\_UP / STRONG\_DOWN | Debit spread, long call/put, ORB | Debit spread, long call/put, ORB | Credit spread | Debit spread (half size) |
| UP / DOWN | Debit spread, long call/put | Debit spread, credit spread, long call/put | Credit spread | none |
| RANGE | Long straddle/strangle | Iron condor | Iron condor, iron fly | none |

Strategy codes: S1 iron condor, S2 iron fly, S3 debit spread, S4 credit spread, S5 long straddle/strangle, S6 long call/put (strategist ideas only), S7 opening-range breakout. Directional strategies take their side from the trend: UP rows build bull spreads, DOWN rows build bear spreads.

The logic is to buy options when they are cheap and sell them when they are rich, and to sell premium only when the market is not trending hard. EXPANDING vol only allows a trade in a strong trend, and then at half size.

**Event risk** removes the premium-selling strategies (iron condor, iron fly, credit spread) from whatever the cell allows. On a RANGE day with an event, a long straddle/strangle is added instead, to own the event rather than be short it.

An idea is enterable when it is armed, builds, and carries the risk officer's GO card that passes Python's checks (docs/RISK\_DESIGN.md); every entry then passes the risk gate before a paper fill.

## Worked example

This historical 14:35 paper round used the former 15-stock universe and its then equal-weighted breadth, with Nifty at 22,695.85. Every number is what the desk computed and the analysts quoted at the time.

**Trend votes:**

| Vote | Reading | Vote |
| --- | --- | --- |
| EMA stack | 22,699.24 > 22,697.83 > 22,679.45, stacked up | +1 |
| VWAP side | 22,695.85 above VWAP 22,605.5 | +1 |
| Opening-range break | Above OR high 22,691.5 | +1 |
| Futures build-up | SHORT\_BUILDUP (price −0.09%, OI +4.9%) | −1 |
| Breadth | 46.67% of heavyweights up (7 of 15), between 40 and 60 | 0 |
| **Score** |  | **+2** |

Price action leaned up (three bullish votes), but futures traders were adding shorts, and breadth was split. A score of +2 would be UP on a trending day. Here ADX was 12.27, well below 20, and the score was below 4, so the label is **RANGE**. In plain words: Nifty had drifted just above its opening range, but with no force behind it.

**Volatility:** VIX 16.28 was down 0.73% on the day, so not EXPANDING. IV percentile was 76.19, high for the year, which on its own looks RICH. But ATM IV of 15.54 was almost exactly 20-day realized vol of 15.55 (VRP −0.02), so options were priced at what Nifty has actually been delivering, not above it. The label is **FAIR**.

**Positioning:** spot was 0.02% from max pain (22,700), close enough to pin. But the top call wall was 23,000, about 300 points (6 strikes) away, more than the 2-strike limit, so not PINNED. PCR of 1.11 is neither ≥ 1.2 nor ≤ 0.8, so **UNANCHORED**.

**Event risk:** no events scheduled, so no.

**Result:** RANGE × FAIR → iron condor only, full size. The desk built condors, and the one traded was 22050/22200 – 23050/23200 for the 3 Nov expiry. All of them had negative EV after costs, which is why the positive net-EV rule you approved now filters them out.

Note how close vol was to flipping. With VRP at +0.01 instead of −0.02, the label would have been RICH, and the menu would have added the iron fly. Cases like this are why each label carries its evidence.

## Limitations and what to tune

- **Thresholds are first guesses.** ADX 20/30, the 60/40 breadth cut-offs, IV percentile 25/60 and PCR 1.2/0.8 are common rules of thumb, not fitted to Nifty. The plan is to tune them by walk-forward backtest, never by an agent. They all live in `config/regime.yaml`.
- **IV percentile uses India VIX as a proxy.** Once the tick log has a few months of ATM IV for the weekly expiry, it should switch to that.
- **Breadth percentages use live free-float weights** from workbook shares and live prices. Advance/decline counts remain counts of stocks. Point contributions use previous-close free-float weights. These weights depend on the workbook being current.
- **Labels are hard cut-offs.** ADX 19.9 and 20.1 give different answers. If the label flips between rounds, the evidence block shows how close each input was, and I treat a borderline regime with more caution.
- **Positioning only informs.** It does not change the menu today. If backtests show PINNED days are reliably good for iron flies, it could become a menu rule.
