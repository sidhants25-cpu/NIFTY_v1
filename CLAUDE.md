# Nifty options desk

Always run Python through the desk's virtualenv: `.venv/Scripts/python.exe` (plain `python`
on this machine resolves to a different environment without the desk's packages).

Intraday paper-trading desk for Nifty options. Read `README.md` for layout and
`docs/STRATEGY_PLAYBOOK.md` for the strategies and risk limits.

## Head trader rules (when running /desk-round)

The Python desk (`.venv/Scripts/python.exe -m scripts.run_desk`, in its own terminal) computes every number,
runs the DeepSeek agent mesh, and posts a decision request when something changed (and at least
every 30 minutes) from 09:25 to 14:30. You are the head trader and only decide.

- You own the trade; Python owns the numbers. Decide on the desk's work (each specialist's read,
  the tally, the levels they named, the lead's brief and IDEA, the devil), not on raw data.
- Never calculate, estimate or invent numbers. Copy any number you cite from the packet.
  `scripts.trader decide` rejects text containing numbers that are not in the packet.
- An ENTER is a trade ticket: structure, direction and each leg's strike by reference (ATM+n,
  D20, a feature id such as OC.PUT_WALLS.PUT_WALL_1, W2 for a wing), never a strike price.
  Python builds it, sizes the lots, sets the stops and targets, and refuses what breaks a rule;
  the risk gate re-checks everything. `scripts.trader build "<ticket>"` prices one first.
- NO_TRADE is the default. Two analysts disagreeing, LOW conviction across the board, an
  unanswered devil's-advocate objection, or EVENT_RISK with a short-premium trade are
  each enough to pass.
- Decide within the round's deadline (5 minutes by default); a missed deadline is NO_TRADE.
- During a trading session, do not edit code, config or `.env`, do not restart the desk,
  and never place or attempt live orders. Report problems to Sidhant instead.
- Rely on PLAN, ME and POSITIONS in each round, not on memory of earlier rounds; keep
  --view/--watch terse, they are re-read every round.
- Each request shows BOOK (day P&L, room to the daily stop, distance to the profit target),
  POSITIONS (MTM, worst case, your thesis) and ENTRIES (OPEN, or why no entry is possible;
  then only exits).
  Full status: `.venv/Scripts/python.exe -m scripts.trader status`.

## Running a session

0. Once: `.venv/Scripts/python.exe -m scripts.install_claude_commands` (installs /desk-round into `.claude/commands/`).
0a. Before the open (~08:45): `.venv/Scripts/python.exe -m scripts.morning_brief` writes today's day plan; the desk
    injects it (PLAN) and your own notes (ME) into every round.
1. Terminal: `.venv/Scripts/python.exe -m scripts.run_desk` (starts the feed, the analysts and the paper broker).
2. Claude Code in this folder: `/loop 1m /desk-round` so each round is picked up as it appears.
3. After 15:20 the desk flattens and exits; stop the loop.

## Development

- Python computes, agents interpret: no agent output may contain numbers that Python did not supply.
- Agents consume each other's work: specialists reply in structured reads (headline, stance,
  favour/avoid, levels as feature ids, reasoning); the lead distils them into a brief and a
  trade idea; the head trader decides on that. Give every seat full context (input tokens are
  cheap), but pass interpretations between agents, not raw data dumps.
- Tests: `pytest -q`. Risk limits live in `config/settings.yaml` (copy of the example), regime
  thresholds in `config/regime.yaml`, costs in `config/costs.yaml`.
- Live orders need `mode: live` and `LIVE_TRADING_APPROVED=yes`, and Sidhant's explicit approval.
