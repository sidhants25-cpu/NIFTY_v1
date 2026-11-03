# Nifty options desk

An AI-agent desk for Nifty options. **Python computes every number. The agents only interpret what Python produces.** See [docs/STRATEGY_PLAYBOOK.md](docs/STRATEGY_PLAYBOOK.md).

Paper trading is the default. Live orders require `mode: live` in the settings **and** `LIVE_TRADING_APPROVED=yes` in the environment.

## Status

| Part | State |
|---|---|
| Upstox v3 data layer (instrument master, REST, websocket feed, tick store) | done, unit-tested; not yet run against a live account |
| Feature engine (indicators, Black-76 pricing/IV/greeks, PCR, max pain, OI walls, expected move, skew, basis, OI build-up, breadth) | done, 24 tests with hand-checked values |
| Regime classifier (trend / vol / positioning + allowed strategies) | done, tested |
| Strategy candidate engine (build, price, cost, size, score S1–S7) | done, tested |
| Risk gate (worst-case-of-all-positions vs daily stop, time windows, naked-short block, stale quotes) + paper broker + mechanical exits | done, tested |
| DeepSeek analysts (direct calls to the OpenCode Go gateway) + Claude head trader (your interactive Claude Code session via file handoff and /desk-round), with validators that reject invented numbers/ids | done, tested with fake models; not yet run against the live APIs |
| Live paper desk (`scripts/run_desk.py`): feed + 15-min decision cycles 09:30-14:30 + exit checks every 10 s + kill switches | done, tested end-to-end with stand-in models; first live paper session pending |
| Market-data layer for the agent mesh: 1-minute bars from ticks, per-minute snapshot log, history sections, data ages, tick-log replay | done, unit-tested and smoke-run with a fake feed; not yet run live |
| Desk board for the agent mesh: messages, threads, notebooks in SQLite; each analyst's DESK section; short-form feature ids resolved | done, unit-tested and smoke-run with stand-in models |
| Mesh desk (the only mode): event-driven wakes, watches, desk lead, the head trader's desk view and orders, invalidation watches; re-price and 3-of-4 coverage on every entry, trend exits on the per-minute regime | done, unit-tested and smoke-run with stand-in models; not yet run live |
| Trade ideas ([design](docs/TRADE_IDEAS_DESIGN.md)): the strategist proposes conditional ideas anchored to feature ids, Python builds, prices and watches them every minute, the head trader enters armed ideas; idea exits | done, unit-tested with stand-in models; not yet run live |

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m scripts.fetch_proto           # downloads and compiles Upstox's MarketDataFeed.proto (or ./scripts/fetch_proto.sh)
cp config/settings.example.yaml config/settings.yaml
# put secrets in .env (read automatically, never committed):
#   UPSTOX_ACCESS_TOKEN=...        daily token from the Upstox OAuth login (a real env var overrides .env)
#   DESK_LLM_BACKEND=opencode      analysts via the OpenCode Go gateway (or: deepseek)
#   DESK_MODEL=deepseek-v4.1-flash  (an 'opencode-go/' prefix is stripped; list ids: curl https://opencode.ai/inference/go/v1/models)
#   DESK_REASONING_EFFORT=high
#   LLM_BASE_URL=https://opencode.ai/inference/go/openai/v1   (default if unset)
#   OPENCODE_GO_API_KEY=...
#   DESK_TRADER_BACKEND=interactive   head trader = your open Claude Code session running /desk-round
#                                     (alternatives: claude_code for headless `claude -p`, anthropic_api)
```

## Run

For the supervised paper session, use the [Windows launch guide](docs/PAPER_LAUNCH.md).
`scripts/start_paper.ps1` checks local readiness, starts the configured mesh in the
foreground and records its output. In interactive mode the Claude Code
`/loop 1m /desk-round` session supplies the head-trader decisions.

```bash
python -m scripts.backfill --days 365 --unit days --interval 1     # daily candles
python -m scripts.backfill --days 30 --unit minutes --interval 5   # intraday candles
python -m scripts.run_feed                                         # live ticks -> data/ticks/
python -m scripts.run_desk                                         # paper-trading desk for today's session
# then, in a Claude Code session opened in this folder:  /loop 1m /desk-round   (see CLAUDE.md)
python -m scripts.morning_brief                                    # day plan -> data/briefs/<date>.plan.json (~08:45 IST)
python -m scripts.replay_bars --date 2026-10-28                    # rebuild a day's 1-minute bars from data/ticks/
pytest -q
```

## Layout

```
desk/upstox/instruments.py  instrument master download + universe (spot, VIX, futures, options, constituents)
desk/upstox/client.py       REST: feed authorise, v3 historical/intraday candles, option chain
desk/upstox/decoder.py      protobuf frame -> flat tick dicts
desk/upstox/feed.py         websocket: subscribe by mode, reconnect with backoff, re-centre ATM strikes
desk/store.py               latest-state cache + Parquet tick log
desk/bars.py                1-minute bars (OHLC, volume, OI, mid) built from ticks; REST seeds missed minutes
desk/marketdata.py          option-chain cache, feed quotes/OI over the chain, candle fetching (history + today), candles from bars,
                            quotes for exits (feed, or REST while the feed is down), DATA (input ages)
desk/clock.py               India time and HH:MM helpers used everywhere
desk/files.py               atomic file writes (state.json, trader state, head-trader requests)
desk/db.py                  the one connection to data/desk/desk.db shared by the board and the watches
desk/history.py             per-minute snapshot log (data/desk/snapshots/) and the analysts' HIST_* sections
desk/replay.py              replays a day's tick log through the same bar builder
desk/features/              indicators, options analytics (local Black-76 IV + greeks; chain_summary shared with the
                            morning brief), futures, breadth, baseline (the session's fixed numbers, computed once)
desk/features/moves.py      the normal 15-minute move, measured from the last sessions and today (implied vol only prices options)
desk/regime.py              rule-based regime labels with evidence (config/regime.yaml)
desk/costs.py               Dhan charges per order (brokerage, STT, exchange, SEBI, stamp, GST) from config/costs.yaml
desk/strategies.py          candidate trades: payoff, POP, breakevens and sizing, all net of charges; agents see
                            only `agent_today` of the numbers about holding to the flat
desk/ideas.py               trade ideas: legs anchored to feature ids built into priced candidates, conditions and
                            lifecycle (PROPOSED, TRACKED, ARMED, ENTERED, CLOSED; REJECTED, DEAD), caps
desk/risk.py                hard risk gate and kill switches
desk/paper.py               paper fills (cross the spread + slippage) and playbook exit rules
desk/persist.py             data/desk/state.json: today's P&L, loss streak, halts and positions survive a restart
desk/agents/                analyst + head-trader prompts, schemas, validator, LLM transports, journal;
                            roles.py lists every seat, the sections it reads and what it owns
desk/snapshot.py            builds the regime snapshot and the agents' market packet from fetched data
desk/runner.py              Desk: prepare() and track_ideas() every minute, request() per head-trader request, manage_exits()
config/events.yaml          scheduled intraday events (RBI policy etc.) -> EVENT_RISK
config/sectors.yaml         constituent groups for breadth (BR.BANKS vs BR.REST)
desk/brief/                 morning brief: collect (Upstox + FII/DII), features (packet), writer (Opus day plan)
desk/agents/daycontext.py   day plan + head-trader notes carried across rounds (data/desk/trader_state/)
desk/board.py               desk board in data/desk/desk.db: messages, threads, notebooks, the lead's summary, rejects
desk/agents/mesh.py         each analyst's DESK section (notebook, changes since its last review, tape, inbox) and what is kept from its reply
desk/agents/conductor.py    mesh desk: who wakes each minute and why, the desk lead, when and what the head trader is asked
desk/watches.py             tripwires on live features, checked every minute (agents' watches and trades' invalidations)
```

## Morning brief and the trader's day context

The brief is for the agents, not for people: it orients them at the open, since they carry
nothing over from earlier sessions. It is guidance, never rules: nothing in it gates a trade.
`python -m scripts.morning_brief` (around 08:45 IST) looks back over the last 4 sessions
(`--days N`) and writes:

- `data/briefs/<date>.json`: the full Python packet, compact JSON, for drill-down.
- `data/briefs/<date>.plan.json`: the **day context**. It holds lean, conviction, a terse thesis, a recap of the last sessions, positioning, levels as `[kind, value, why, source ref]` (Nifty prices within 10% of the last close), 2 to 4 things to watch (what to look for, why, the live features that would support it or count against it, the families that would express it: no thresholds), risks and caveats. Python adds `flows` (FII index-futures position, FII/DII cash), `scale` (`LIVE_SCALE`) and `recent` (the desk's last 3 DESK_LOGs). Opus cites levels by packet feature id, and Python fills in the values. Any number in its text must appear in the packet. A rejected reply is retried twice.

Data in the packet:

- **Upstox:** Nifty spot and India VIX (about a year of daily data for SMA, 52-week, RV and VIX percentile), and a 5-minute shape of the last session.
- **Futures:** the front-month price against the total OI of every Nifty future, including the contract that expired in the window, so build-up reads correctly across a rollover.
- **Options:** the nearest weekly chain (PCR, walls, max pain, local Black-76 ATM IV, straddle move, 25-delta skew), plus daily OI and ATM IV for ±10 strikes.
- **Constituents:** free-float weighted breadth and point contributions.
- **FII/DII:** from scanx.trade's API, covering cash and NSE participant-wise F&O OI (FII, DII, PRO and CLIENT long and short). NSE's CSV fills in a session scanx doesn't have yet.
- **`LIVE_SCALE`:** how large the day-cumulative live features (future price and OI % change, VIX % change) get by the close over the last 10 sessions; OI leaves out each monthly expiry day and the 2 sessions after (rollover). Intraday they start near zero.
- **`DESK_HISTORY`:** the desk's DESK_LOG of its last 3 sessions: the day's ranges, levels crossed, trades, ideas and how each ended, each agent's calls with spot at the time, the lead's last working plan and its lessons. Context, not rules.

Opus is reached through `BRIEF_BACKEND` (`claude_code` by default, or `anthropic_api`), with `BRIEF_MODEL` and `BRIEF_EFFORT`. `--no-llm` writes the packet only. `--packet <file>` re-runs Opus on a saved packet.

**During the session** `desk.agents.daycontext.DayContext` carries the context, so it doesn't depend on the model's memory, survives `/loop` compaction and stateless `claude -p`, and is restored after a restart from `data/desk/trader_state/<date>.json`:

- The head trader, strategist and lead get `DAY_CONTEXT`: the day context, plus where spot is against each level (and when it crossed, confirmed over 3 minutes) and each live feature's `[open, low, high]` so far today. The specialists get it without the lean, thesis and things to watch, so their reads stay their own, plus the recent days' lessons; price and chain also get the levels as `PLAN_LEVELS` (idea anchors).
- A level cross wakes price, chain and the strategist. It never gates an entry.
- The desk lead keeps `DESK_PLAN`, the working plan everyone reads: the day so far and up to 5 things the desk watches, each OPEN, SUPPORTED, WEAKENING or DEAD with today's evidence, starting from the context's things to watch. The head trader changes it with `scripts.trader order lead --plan "..."`.
- Each agent sees `MY_RECORD`: its calls today with spot (and VIX for vol) then and now, and judges its own record.
- The trader packet also gets `TRADER_STATE` (its current `view`, its last 4 round notes, the entry thesis and invalidation of each open position) and `MOVE` (spot since the open and since its last request, in points and in a day's SD). When the desk is flat while spot moves half a day's SD from the last request (`mesh.move_sd`) or crosses a level, the head trader is asked (MOVE / LEVEL) and the devil argues for a trade.
- The head trader's decision can carry `working_view`, `watch` and `plan_item` (via `scripts.trader decide --view/--watch/--plan-item`). These are number-checked like the thesis.
- At the close, Python writes the DESK_LOG into the trader state and the lead adds up to 3 lessons; the next 3 mornings' briefs read it.

## Market data during the session

`scripts.run_desk` keeps one websocket open and turns its ticks into 1-minute bars (`desk/bars.py`).
Nothing in a decision round waits on the network any more:

- At start, in worker threads: about 400 days of daily spot and VIX, the previous sessions' 5-minute
  candles, today's 1-minute candles so far (REST seeds any minute the feed missed), and the first
  option chain.
- In the background: the full REST option chain every `feed.chain_refresh_s` (180 s) and a REST
  re-seed of missed minutes every `feed.reconcile_every_s` (300 s).
- Today's 5-minute candles are resampled from the feed's 1-minute bars. The feed's bid/ask/ltp and
  OI (sent in a batch about once a minute) replace the REST chain's values for the strikes it streams.
- Every minute from 09:16 to 15:30 (at second 45, after the OI batch) the desk builds a snapshot and
  appends it to `data/desk/snapshots/<date>.jsonl`; a restart reloads it.
- Each packet carries `DATA`: the age of every input and `STATUS` per section (`OK` or `STALE`,
  thresholds in `feed.stale_after_s`). `PX.OR_COMPLETE` is false until the 15-minute opening range is in.
- The analysts also get `HIST_PX`, `HIST_OC`, `HIST_VOL` and `HIST_BR`: the last hour of their key
  features at 5-minute steps, OI change at each wall over 15 and 30 minutes and since the open, wall
  migrations, futures OI change, intraday realised vol, and banks vs the rest of the index.

## Desk board and agent memory

Agents talk through a board that Python owns (`desk/board.py`, one SQLite file at
`data/desk/desk.db`, also exported to `data/desk/board/<date>.jsonl`). A message carries who, to
whom, its kind (OBS, CLAIM, SUPPORT, CHALLENGE, ASK, ANSWER; ORDER and DECISION from the head
trader), the message it replies to, and feature ids instead of numbers: each ref is stored with
its value in the snapshot the author saw, and shown to readers as `[value then, value now]`.

- Each analyst review is posted as a CLAIM and updates the analyst's notebook: stance, conviction,
  up to 3 hypotheses each with the feature that would kill it, and the snapshot it reviewed.
- Every analyst call gets a `DESK` section: why it was called, its notebook (with its own last review),
  its features that changed since its last review, the other seats' stances and whole latest
  reviews (the tape), the lead's summary, and
  its inbox. Anything its wake asks it to respond to is always in the inbox in full. The rest is the
  open threads it is in, up to 6 messages: unread ones addressed to it first, and nothing from ideas
  that have ended. A message counts as read only once a packet has shown it in an accepted reply.
- An analyst may add up to 2 posts to its reply (ask another agent, answer, support or challenge a
  message by id). Posts are validated like the view: only messages it can read, no invented numbers. A
  thread takes at most 3 questions an hour. A reply that fails twice is dropped and logged.
- Short feature ids are resolved instead of rejected (`BR.PCT_ADVANCING` → `BR_SUMMARY.PCT_ADVANCING`).

## Mesh desk

The desk runs as a mesh (`desk/agents/conductor.py`); there is no fixed 15-minute round. Every
minute, after the snapshot, Python applies orders, checks watches and queues wakes without
waiting on any model; the model calls then run whenever the previous ones have finished:

- Specialists (price, chain, vol+event merged, breadth) wake only for a reason: their 09:20
  opening read, a 15-minute heartbeat until 10:15 and 30 after, a watch of theirs firing, a
  question, challenge or task addressed to them, or a scenario or regime change in their domain.
  Woken specialists run in parallel; then the strategist if it has a reason (see **Trade
  ideas**); then the desk lead (DeepSeek) rewrites the desk summary, settles or marks threads
  unresolved, briefs the head trader and may escalate.
- Watches (`desk/watches.py`): a specialist proposes up to 2 per reply (feature, op, another
  feature as threshold; no numbers), at most 3 live each; they must hold 2 snapshots to fire.
  Watches proposed before 09:25 go live once the head trader approves them.
- The head trader is asked at 09:25 (day view, mandates, watch approvals; no trade), at 09:30,
  when an idea arms, on a scenario or trend/vol regime change, a lead escalation, a position's
  invalidation, and at least every 30 minutes; at most every 5 minutes except for positions.
  Before each decision request, reads older than 10 minutes are refreshed. A failed read is
  excluded from coverage, while its prior view and failure remain visible; a later request retries
  it once 10 minutes have passed since the failed attempt. The devil attacks the idea
  most likely to be taken (one the head trader challenged, else the latest armed one, else the
  tracked one closest to arming).
- `scripts.trader pending` shows the desk view: trigger, data health, what changed since the last
  request, the book (day P&L, room to the daily stop, the risk room for a new trade's stop, the
  profit lock, each open position's MTM, loss at its stop and worst case), one line per specialist (changed or not), coverage, the lead's
  brief, the devil, watches, and the IDEAS table with the scenario each fits. An idea can be
  entered only when it is armed, its Trade Card passes and an entry is possible: not when halted
  (daily stop or profit lock), at the open-structure limit, or when a decision taking the full deadline would land after the
  entry cutoff.
  With nothing open and no entry possible for the rest of the day, the agents stand down. `show`, `order`, `approve`/`drop` and
  `decide --inval` are listed in `scripts/trader.py`.
- Every ENTER needs 3 of the 4 specialists with a non-abstained read under 30
  minutes old, is re-priced from live quotes (refused if the net premium moved more than
  `risk.reprice_tolerance_pct`). The head trader sizes it ONE, TWO or THREE lots by conviction (one
  lot after 2 losses in a row); each lot may lose at most `risk.loss_per_lot_at_stop` at its Trade
  Card's stop, the open trades' losses at their stops must fit the daily stop, and a structure that
  is already open is never offered again ([docs/RISK_DESIGN.md](docs/RISK_DESIGN.md)).
  Once entered, Python manages the trade by its card every 10 seconds: the thesis stop, a
  backstop, half booked at T1 with the stop to breakeven, a trail, T2 and the time limit. A
  position without a card keeps the playbook exits; trend exits read the per-minute regime and
  need two minutes in a row against them.

## Trade ideas

What the head trader can enter comes from the desk's own reasoning, not a delta grid
([docs/TRADE_IDEAS_DESIGN.md](docs/TRADE_IDEAS_DESIGN.md)):

- The **strategist** (DeepSeek, in the head trader's office with the desk lead) proposes at most
  one idea per call: a thesis, a family (S1–S7), legs anchored to price-level feature ids
  (`OC.CALL_WALLS.CALL_WALL_1`, `OC.ATM_STRIKE`, `PX.OR_HIGH`, `PLAN_LEVELS.LEVELS[0]`, …) plus a
  few listed strikes up or down, and trigger, invalidation and target conditions. It wakes at
  09:20, on a stance or scenario change, when its idea is rejected or dies, and on an order
  (`order strategist --idea "..."`). At most 3 ideas are live at once (`ideas` in the settings).
- **Python** builds each idea the next minute (listed strikes with two-sided quotes on the feed,
  the family's strike order, price per lot, liquidity, and its Trade Card: stop, targets, the loss
  at the stop and the win rate it needs). The **risk officer** (DeepSeek, head trader's office)
  writes each idea's card from the price levels around spot that Python prices for it (GO or
  NO_GO, stop, T1, T2, time limit, lots); an idea is enterable only with its GO. Once a trade is
  on, the **trade manager** watches it and recommends to the head trader (tighten, book, exit,
  raise a target), who approves ([docs/RISK_DESIGN.md](docs/RISK_DESIGN.md)),
  re-prices it every minute, and arms it once its trigger has held for 2 snapshots; its
  invalidation kills it the same way. A rejection is posted on the idea's thread with the
  numbers, and the strategist may revise once. Specialists SUPPORT or CHALLENGE ideas on their
  threads; the lead's brief has an IDEAS line.
- Before the head trader rules on an enterable idea, the strategist answers what is open on it: the
  devil's attack and any unanswered challenge. That call can only answer, not kill or change the idea.
  The head trader reads each seat's latest support or challenge in full, with its answer.
- **When an idea arms,** Python fixes its strikes and its card's levels from that minute (until then the card is a
  preview that moves with spot). The risk officer is called only now, to check them. If the idea lapses, both go.
- An **armed idea** goes to the front of the head trader's queue (with any unanswered challenge
  from the specialist who owns its trigger). ENTER takes its id (`decide --idea i3`). Once
  entered, it is managed by its Trade Card (docs/RISK_DESIGN.md); its invalidation puts exit
  reviews to the head trader and its target conditions count as T1 when it is in profit. `kill i3` and `arm i3` act on ideas between requests.
- `data/desk/ideas/<date>.json` keeps the day's ideas and their history, with one summary line
  per idea (when it armed, whether it was entered, how it ended) that reaches the next morning's
  brief. `scripts.trader show ideas` lists them. (The shadow book of virtual trades and the grid
  baseline were removed on 2 Nov 2026: see docs/TRADE_IDEAS_DESIGN.md.)

## Constituent data and breadth

`NIFTY_FF.xlsx` is the source of the constituent universe and free-float share counts. On startup, the desk reads `Sheet1`, starting at row 4: column B contains the `NSEI:` ticker and column D contains the free-float share count. It requires exactly 50 unique symbols with positive share counts. `NSEI:BAJAJ.AUTO` is mapped to the Upstox symbol `BAJAJ-AUTO`; all other ticker suffixes must match the Upstox instrument master. The workbook determines the universe even if a settings file contains a `universe.constituents` list.

For each decision cycle, the desk multiplies each stock's latest websocket price by its free-float shares and divides by the total across all 50 stocks. The resulting percentages sum to 100 and appear in the market packet as `BR.WEIGHTS`, with `BR.WEIGHTS_SOURCE` set to `LIVE_FREE_FLOAT`. The percentages advancing and above VWAP sum those live weights for matching stocks; the trend classifier uses the weighted advancing percentage with 60/40 thresholds. Advance and decline counts remain stock counts. Estimated index-point contributions use free-float weights calculated from previous closing prices, because the stock returns are also measured from those closes. These are estimates based on the supplied shares, not necessarily official index weights.

Each stock must have a positive last price and previous close, and its last-price update must be no older than `feed.constituent_max_age_s` (300 seconds by default). If data is missing or stale, the decision cycle fails and the desk retains its current positions; it does not normalize an incomplete set of stocks. Exit checks continue.

After an index rebalance or relevant corporate action, update the workbook with the current 50 tickers and share counts, preserve the layout above, and check that the updated symbols resolve in the Upstox instrument master. Restart the desk and feed after updating the file so their subscribed universe matches it. The input data and the live websocket integration still need verification against authoritative current data and a live feed.

## Known gaps before going live

- Market-regime calibration findings and reproduction notes: [October 2026 regime research](docs/REGIME_CALIBRATION_2026-10.md).
- IV percentile uses India VIX history as a proxy until ATM IV history is collected from the tick log.
- Margin check uses each structure's worst-case loss as a proxy; wire the Upstox margin API before live orders.
- Paper fills assume complete execution at quoted prices plus slippage; available depth and partial fills are not simulated.
- Trades use the nearest weekly expiry; the playbook's "next weekly on expiry day" rule for debit spreads/straddles is not yet applied.
- Dhan F&O statutory rates in `config/costs.yaml` (STT, exchange, stamp) come from third-party calculators; check them against your first Dhan contract note.
