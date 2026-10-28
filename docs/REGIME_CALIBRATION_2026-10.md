# Market-regime research and desk changes — October 2026

## Scope and outcome

This work examined the trend, breadth, VIX expansion and cheap/fair/rich volatility inputs. It did not backtest option-strategy profitability or calibrate the OI positioning rules. The numerical settings in `config/regime.yaml` remain unchanged: trend ADX 20/30 and scores 2/4, breadth 60/40, VIX expansion 5%, and volatility percentiles 25/60.

The desk now calculates `BR.PCT_ADVANCING` and `BR.PCT_ABOVE_VWAP` using each stock's share of live free-float market cap. Live weight is the workbook's free-float shares times the current quote, divided by the total across the 50 stocks. Advance/decline counts remain stock counts. Index-point contributions use previous-close weights to match previous-close returns. The 60/40 trend vote now applies to weighted advancing breadth. Weight estimates depend on the workbook, quotes, and constituent membership; they are not verified official index weights. A running desk must be restarted to pick up code changes.

## Historical data and assumptions

Upstox V3 historical candles supply timestamp, OHLC, volume and OI. The study used five-minute NIFTY and India VIX candles, daily closes, and 50 stock candles. Expired NIFTY futures and option contracts and candles came from the Upstox Plus expired-instruments APIs. The V3 API limits requests for 1–15 minute candles to one month; the downloader pages by month. The expired-instruments expiry-list documentation describes up to six months of expiry history. Retrieval depends on account access, data availability and Upstox rate limits.

- Historical breadth assumes the current workbook's 50 constituents and free-float share counts were fixed during the study. Historical prices change their weights at each decision time. This is not an official point-in-time constituent or share history.
- Decisions are sampled every 15 minutes from 09:30 through 14:15 using completed five-minute bars. Labels and outcomes use the exact timestamps available; future returns do not enter the inputs.
- Futures are rolled to the nearest monthly expiry; historical VWAP is estimated from OHLCV candles. The one-year VIX percentile uses the previous 252 daily closes, and realized volatility uses the previous 20 daily closes.
- Option IV is reconstructed from expired-option five-minute closes, excluding zero-volume bars, using nearby-strike put–call parity and the existing Black-76 solver. These are last-trade candle prices rather than historical bid/ask mids, and the research uses a fixed 6.5% risk-free rate. It is not an executable options backtest.
- The studies use one chronological training/holdout split, not a full walk-forward optimization. Within-day observations and their one-hour outcomes overlap; they are not independent samples. Dates and contract selections in these research scripts are fixed to the period below.

API references: [historical candles V3](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/), [expired expiries](https://upstox.com/developer/api-documentation/get-expiries/), [expired candles](https://upstox.com/developer/api-documentation/get-expired-historical-candle-data/), [rate limits](https://upstox.com/developer/api-documentation/rate-limiting/).

## Findings

**Trend, 28 July–27 October 2026:** 63 sessions and 1,260 samples, with the first 44 sessions used for training. The original equal-weight-breadth test compared ADX range thresholds 15/20/25/30 and trend-score thresholds 1/2/3. The existing 20 and 2 ranked highest in training, with balanced three-class accuracy 33.8% in training and 37.3% in holdout. Strong-trend ADX 30 and score 4 were held fixed, not calibrated. Since the desk subsequently moved to weighted breadth, those results do not validate the present weighted classifier; rerun and investigate strong thresholds separately before suggesting changes.

**Weighted breadth, same dates:** A 65/35 cutoff ranked highest in training among symmetric pairs 55/45 through 75/25, at 34.4% balanced accuracy; the requested 60/40 scored 34.2% in training and 38.6% on holdout. The small differences and short sample do not establish a superior cutoff. The user chose 60/40.

**VIX expansion, 28 April–27 October 2026:** 125 sessions, 87 training and 38 holdout. High subsequent volatility meant 60-minute realized five-minute-return variance above the training 75th percentile for that time of day. The 5% threshold flagged 10.8% of training and 19.5% of holdout observations, detecting 17.3% and 25.1% of the high-volatility observations respectively. The 4% alternative flagged 14.7% and 27.2%, detecting 21.8% and 35.4%. This is a sensitivity/flag-frequency trade-off, not proof of profitability; 5% was retained.

**Cheap/fair/rich, same six months:** All 2,500 sampled decision times had a reconstructed ATM IV after the candle-quality filters. The existing cheap 25/rich 60 cutoffs were retained. On holdout, there were 107 CHEAP, 313 FAIR and 192 RICH observations, and median next-hour annualized realized volatility minus ATM IV was −9.67, −5.13 and −12.94 volatility points respectively. EXPANDING overrides these labels. Hourly intraday annualized volatility omits overnight changes and is not directly equivalent to volatility over an option's life; low VIX percentile does not guarantee a cheap option or a profitable trade. Several alternative cutoffs had limited observations.

## Reproducing the research

Run in PowerShell from the project root using the desk virtualenv. An Upstox token is read from the environment or `.env`; never commit it. These scripts make read-only historical data requests. `data/` and generated JSON reports are ignored by Git, so they are not included in the commit.

```powershell
# At the study date, retrieve roughly four months of 5-minute spot,
# current futures and constituent candles; this command uses today's date.
.\.venv\Scripts\python.exe -m scripts.backfill --days 120 --unit minutes --interval 5
.\.venv\Scripts\python.exe -m scripts.fetch_regime_futures
.\.venv\Scripts\python.exe -m scripts.calibrate_trend
.\.venv\Scripts\python.exe -m scripts.calibrate_breadth

# Six-month volatility inputs and expired near-ATM options; requests can take time.
.\.venv\Scripts\python.exe -m scripts.fetch_volatility_history
.\.venv\Scripts\python.exe -m scripts.fetch_volatility_options
.\.venv\Scripts\python.exe -m scripts.calibrate_vix_expansion --candles-dir data\vix_six_month --daily-path data\vix_six_month\INDIA_VIX_daily_long.parquet --start 2026-04-28 --end 2026-10-27 --output data\regime_vix_six_month_results.json
.\.venv\Scripts\python.exe -m scripts.calibrate_vol_regime

.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp=data\pytest_regime_research
```

The trend scripts now replay weighted breadth. `fetch_regime_futures.py` and `fetch_volatility_options.py` are study-specific; their expiry and date ranges are hardcoded. The normal backfill resolves *currently active* futures, so reproducing the old active November 2026 contract later may require a separately archived file or adaptation to the expired-futures API. Upstox's rolling expired-contract retention may also prevent a complete future re-download: preserve the ignored research data if the exact study must remain reproducible.
