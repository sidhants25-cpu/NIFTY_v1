# Nifty options desk

An AI-agent desk for Nifty options. **Python computes every number. The agents only interpret what Python produces.** See [docs/STRATEGY_PLAYBOOK.md](docs/STRATEGY_PLAYBOOK.md).

Paper trading is the default. Live orders require `mode: live` in the settings **and** `LIVE_TRADING_APPROVED=yes` in the environment.

## Status

| Part | State |
|---|---|
| Upstox v3 data layer (instrument master, REST, websocket feed, tick store) | done, unit-tested; not yet run against a live account |
| Feature engine (indicators, Black-76 pricing/IV/greeks, PCR, max pain, OI walls, expected move, skew, basis, OI build-up, breadth) | done, 24 tests with hand-checked values |
| Regime classifier (trend / vol / positioning + allowed strategies) | done, tested |
| Strategy candidate engine (build, price, cost, size, score S1–S5, S7) | done, tested |
| Risk gate (worst-case-of-all-positions vs daily stop, time windows, naked-short block, stale quotes) + paper broker + mechanical exits | done, tested |
| DeepSeek analysts (direct calls to the OpenCode Go gateway) + Claude head trader (your interactive Claude Code session via file handoff and /desk-round), with validators that reject invented numbers/ids | done, tested with fake models; not yet run against the live APIs |
| Live paper desk (`scripts/run_desk.py`): feed + 15-min decision cycles 09:30-14:30 + exit checks every 10 s + kill switches | done, tested end-to-end with stand-in models; first live paper session pending |

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m scripts.fetch_proto           # downloads and compiles Upstox's MarketDataFeed.proto (or ./scripts/fetch_proto.sh)
cp config/settings.example.yaml config/settings.yaml
# put secrets in .env (read automatically, never committed):
#   UPSTOX_ACCESS_TOKEN=...        daily token from the Upstox OAuth login (a real env var overrides .env)
#   DESK_LLM_BACKEND=opencode      analysts via the OpenCode Go gateway (or: deepseek)
#   DESK_MODEL=deepseek-v4.1-flash  (an 'opencode-go/' prefix is stripped; list ids: curl https://opencode.ai/zen/go/v1/models)
#   DESK_REASONING_EFFORT=high
#   LLM_BASE_URL=https://opencode.ai/zen/go/v1   (default if unset)
#   OPENCODE_GO_API_KEY=...
#   DESK_TRADER_BACKEND=interactive   head trader = your open Claude Code session running /desk-round
#                                     (alternatives: claude_code for headless `claude -p`, anthropic_api)
```

## Run

```bash
python -m scripts.backfill --days 365 --unit days --interval 1     # daily candles
python -m scripts.backfill --days 30 --unit minutes --interval 5   # intraday candles
python -m scripts.run_feed                                         # live ticks -> data/ticks/
python -m scripts.run_desk                                         # paper-trading desk for today's session
# then, in a Claude Code session opened in this folder:  /loop 1m /desk-round   (see CLAUDE.md)
python -m scripts.morning_brief                                    # pre-market brief -> data/briefs/<date>.md (~08:45 IST)
pytest -q
```

## Layout

```
desk/upstox/instruments.py  instrument master download + universe (spot, VIX, futures, options, constituents)
desk/upstox/client.py       REST: feed authorise, v3 historical/intraday candles, option chain
desk/upstox/decoder.py      protobuf frame -> flat tick dicts
desk/upstox/feed.py         websocket: subscribe by mode, reconnect with backoff, re-centre ATM strikes
desk/store.py               latest-state cache + Parquet tick log
desk/features/              indicators, options analytics (local Black-76 IV + greeks), futures, breadth (pure functions)
desk/regime.py              rule-based regime labels with evidence (config/regime.yaml)
desk/costs.py               Dhan charges per order (brokerage, STT, exchange, SEBI, stamp, GST) from config/costs.yaml
desk/strategies.py          candidate trades: payoff, POP, EV, breakevens and sizing, all net of charges
desk/risk.py                hard risk gate and kill switches
desk/paper.py               paper fills (cross the spread + slippage) and playbook exit rules
desk/persist.py             data/desk/state.json: today's P&L, loss streak, halts and positions survive a restart
desk/agents/                analyst + head-trader prompts, schemas, validator, LLM transports, decision cycle + journal
desk/snapshot.py            builds the regime snapshot and the agents' market packet from fetched data
desk/runner.py              Desk: decision_cycle() and manage_exits()
config/events.yaml          scheduled intraday events (RBI policy etc.) -> EVENT_RISK
desk/brief/                 morning brief: collect (Upstox + FII/DII), features (packet), writer (Opus), render (Markdown)
```

## Morning brief

`python -m scripts.morning_brief` looks back over the last 4 sessions (`--days N`) and writes
`data/briefs/<brief date>.md`, plus the data packet (`.json`) and Opus's structured reply (`.brief.json`).

- **Upstox:** Nifty spot and India VIX (about a year of daily data for SMA, 52-week, RV and VIX percentile), and a 5-minute shape of the last session. Futures: front-month price against the total OI of every Nifty future, including the contract that expired inside the window, so build-up reads correctly across a rollover. Options: the nearest weekly chain (PCR, walls, max pain, local Black-76 ATM IV, straddle move, 25-delta skew), plus daily OI and ATM IV for ±10 strikes. Constituents: the 50 stocks in `NIFTY_FF.xlsx`, with free-float weighted breadth and point contributions.
- **FII/DII:** the JSON API behind scanx.trade's FII/DII page, covering cash (FII/DII buy, sell and net, plus week, month and year to date) and all four F&O tabs. Those tabs are NSE participant-wise open interest (FII, DII, PRO and CLIENT long and short contracts). When scanx doesn't have a session yet, NSE's `fao_participant_oi` CSV fills it. That file is published in the evening, so a brief run before then is one session behind for F&O, and the brief says so.
- **Opus** (`BRIEF_BACKEND=claude_code` by default, which is headless `claude -p` on the Claude subscription; `anthropic_api` is also available; `BRIEF_MODEL`, `BRIEF_EFFORT`) writes the commentary under the desk's rule. Any number it writes must appear in the packet, and levels are cited by feature id with values printed by Python. A rejected reply is retried twice. If Opus fails, the Markdown still contains the full data appendix.
- `--no-llm` writes only the data. `--packet <file>.json` re-runs the writer on a saved packet.

## Constituent data and breadth

`NIFTY_FF.xlsx` is the source of the constituent universe and free-float share counts. On startup, the desk reads `Sheet1`, starting at row 4: column B contains the `NSEI:` ticker and column D contains the free-float share count. It requires exactly 50 unique symbols with positive share counts. `NSEI:BAJAJ.AUTO` is mapped to the Upstox symbol `BAJAJ-AUTO`; all other ticker suffixes must match the Upstox instrument master. The workbook determines the universe even if a settings file contains a `universe.constituents` list. The older `config/constituent_weights.yaml` and `universe.constituent_weights` do not drive the live desk weights.

For each decision cycle, the desk multiplies each stock's latest websocket price by its free-float shares and divides by the total across all 50 stocks. The resulting percentages sum to 100 and appear in the market packet as `BR.WEIGHTS`, with `BR.WEIGHTS_SOURCE` set to `LIVE_FREE_FLOAT`. The percentages advancing and above VWAP sum those live weights for matching stocks; the trend classifier uses the weighted advancing percentage with 60/40 thresholds. Advance and decline counts remain stock counts. Estimated index-point contributions use free-float weights calculated from previous closing prices, because the stock returns are also measured from those closes. These are estimates based on the supplied shares, not necessarily official index weights.

Each stock must have a positive last price and previous close, and its last-price update must be no older than `feed.constituent_max_age_s` (300 seconds by default). If data is missing or stale, the decision cycle fails and the desk retains its current positions; it does not normalize an incomplete set of stocks. Exit checks continue.

After an index rebalance or relevant corporate action, update the workbook with the current 50 tickers and share counts, preserve the layout above, and check that the updated symbols resolve in the Upstox instrument master. Restart the desk and feed after updating the file so their subscribed universe matches it. The input data and the live websocket integration still need verification against authoritative current data and a live feed.

## Known gaps before going live

- Market-regime calibration findings and reproduction notes: [October 2026 regime research](docs/REGIME_CALIBRATION_2026-10.md).
- IV percentile uses India VIX history as a proxy until ATM IV history is collected from the tick log.
- Margin check uses each structure's worst-case loss as a proxy; wire the Upstox margin API before live orders.
- Trades use the nearest weekly expiry; the playbook's "next weekly on expiry day" rule for debit spreads/straddles is not yet applied.
- Dhan F&O statutory rates in `config/costs.yaml` (STT, exchange, stamp) come from third-party calculators; check them against your first Dhan contract note.
