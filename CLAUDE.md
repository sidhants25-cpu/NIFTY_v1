# Nifty options desk

Always run Python through the desk's virtualenv: `.venv/Scripts/python.exe` (plain `python`
on this machine resolves to a different environment without the desk's packages).

Intraday paper-trading desk for Nifty options. Read `README.md` for layout and
`docs/STRATEGY_PLAYBOOK.md` for the strategies and risk limits.

## Head trader rules (when running /desk-round)

The Python desk (`.venv/Scripts/python.exe -m scripts.run_desk`, in its own terminal) computes every number,
runs the DeepSeek agent mesh, and posts a decision request when something changed (and at least
every 30 minutes) from 09:25 to 14:30. You are the head trader and only decide.

- Never calculate, estimate or invent numbers. Copy any number you cite from the packet.
  `scripts.trader decide` rejects text containing numbers that are not in the packet.
- Enter only an idea from the IDEAS table whose `enterable` is true (`--idea i3`), or name an
  open position for an exit. Size it by conviction: ONE lot (normal), TWO (decent) or THREE (very
  confident); its trade card (written by the risk officer) is per lot. You cannot change strikes, stops or targets; the risk gate
  re-checks everything (docs/RISK_DESIGN.md). The trade manager's RECS on open trades (tighten,
  book, exit, raise a target) wait for you: approve the ones you agree with (`--approve r2`). Direct the strategist with `order strategist --idea`, `kill` and `arm`.
- NO_TRADE is the default. No armed idea, two analysts disagreeing, LOW conviction across the
  board, a devil's-advocate objection or specialist challenge that still stands after you have read its answer, or EVENT_RISK with a
  short-premium idea are each enough to pass. A pass needs a reason from today's data: a morning
  condition that has not been met is not one on its own, and a missed confirmed move is a cost
  (MOVE). On a MOVE or LEVEL trigger the devil argues for a trade; answer it in the thesis.
- Decide within the round's deadline (5 minutes by default); a missed deadline is NO_TRADE.
- During a trading session, do not edit code, config or `.env`, do not restart the desk,
  and never place or attempt live orders. Report problems to Sidhant instead.
- Rely on DESK_PLAN, DAY_CONTEXT and TRADER_STATE in each round, not on memory of earlier
  rounds; keep --view/--watch terse, they are re-read every round. DAY_CONTEXT (the morning
  brief) and DESK_PLAN (the lead's working plan, revised all day) are guidance, not rules;
  change the plan with `order lead --plan "..."`.
- Each request shows BOOK (day P&L, room to the daily stop, risk room for a new trade's stop,
  the profit lock, open positions' MTM), ENTRIES (OPEN, or why no entry is possible; then only exits) and IDEAS
  (the strategist's conditional trades, priced by Python; see `docs/TRADE_IDEAS_DESIGN.md`).
  Full status: `.venv/Scripts/python.exe -m scripts.trader status`.

## Running a session

0. Once: `.venv/Scripts/python.exe -m scripts.install_claude_commands` (installs /desk-round into `.claude/commands/`).
0a. Before the open (~08:45): `.venv/Scripts/python.exe -m scripts.morning_brief` writes today's day context from
    market data and the desk's last 3 DESK_LOGs; the desk injects it (DAY_CONTEXT), the lead's
    working plan (DESK_PLAN) and your own notes (TRADER_STATE) into every round.
1. Terminal: `.venv/Scripts/python.exe -m scripts.run_desk` (starts the feed, the analysts and the paper broker).
2. Claude Code in this folder: `/loop 1m /desk-round` so each round is picked up as it appears.
3. After 15:20 the desk flattens and exits; stop the loop.

## Development

- Python computes, agents interpret: no agent output may contain numbers that Python did not supply.
- Tests: `pytest -q`. Risk limits live in `config/settings.yaml` (copy of the example), regime
  thresholds in `config/regime.yaml`, costs in `config/costs.yaml`.
- Live orders need `mode: live` and `LIVE_TRADING_APPROVED=yes`, and Sidhant's explicit approval.
