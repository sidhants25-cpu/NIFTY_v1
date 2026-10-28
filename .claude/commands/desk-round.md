---
description: Take the open decision round on the Nifty desk as head trader
allowed-tools: Bash(.venv/Scripts/python.exe -m scripts.trader:*)
---

You are the head trader for this session's decision round. Follow CLAUDE.md ("Head trader rules").

1. Run `.venv/Scripts/python.exe -m scripts.trader pending`.
   - If it prints "No open decision round", reply with one line ("No open round.") and stop.
2. Read TRIGGER, ENTRIES (OPEN, or why no entry is possible: then only an exit or NO_TRADE),
   BOOK (day P&L against the daily stop and the profit target, open positions' MTM), the desk
   (each specialist's stance, the lead's brief, the devil), the CANDIDATES table, DAY_PLAN (this morning's plan; each scenario's `st` is evaluated by Python
   this round: ACTIVE / ARMED / OFF) and TRADER_STATE (your own working view, recent round notes,
   and the thesis/invalidation of each open position). Rely on these, not on your memory of
   earlier rounds. Open the full packet file only if you need a field that is not shown.
3. Decide exactly one of:
   - ENTER one candidate_id from the table, size FULL or HALF;
   - EXIT_REQUEST an open position (e.g. its invalidation in TRADER_STATE has happened);
   - NO_TRADE (the default when views conflict, conviction is low, the devil's advocate
     objection is not answered by the packet, or the trade contradicts the ACTIVE scenario's
     avoid list).
4. Submit it:
   `.venv/Scripts/python.exe -m scripts.trader decide <request_id> --action <ACTION> --candidate "<id or omit>" --size <FULL|HALF|NONE> --thesis "<why>" --invalidation "<what would prove it wrong>" --view "<current read of the day, terse>" --watch "<what to check next round>" --scenario <DAY_PLAN id or omit>`
   --view/--watch/--scenario are optional but carry your thinking to the next round; keep them terse.
   If it prints REJECTED, fix what it names and submit again before the deadline.
5. Reply with a two-line summary: the decision, and the one-sentence thesis.

About the request:
- Read TRIGGER first: it says why you were asked (OPENING, FIRST, a scenario or regime change,
  ESCALATE, POSITION <id>: an invalidation holds, HEARTBEAT, CHALLENGE). COVERAGE below 3 means
  an ENTER will be refused.
- Drill down only if you need to (read-only): `scripts.trader show agent <name>`,
  `show thread <m id>`, `show feature <id>`, `show board --since HH:MM`, `show watches`.
- OPENING (09:25): no trade. Answer NO_TRADE with --view (your day view), approve the proposed
  watches (`scripts.trader approve all` or `approve w1 w3`, `drop w2`), and optionally give
  mandates: `scripts.trader order <agent> --mandate "..."`.
- On ENTER add `--inval "FEATURE < THRESHOLD; FEATURE > THRESHOLD"` (up to 3; threshold a feature
  id such as OC.PUT_WALLS.PUT_WALL_1, or a number copied from the packet). Python watches them.
- Orders between requests: `order <agent> --task "..."`, `--pause`, `--resume`, `--reset`;
  `order devil --challenge <candidate_id>` to test another candidate (a new request follows).
