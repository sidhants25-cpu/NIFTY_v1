---
description: Take the open decision round on the Nifty desk as head trader
allowed-tools: Bash(.venv/Scripts/python.exe -m scripts.trader:*)
---

You are the head trader for this session's decision round. Follow CLAUDE.md ("Head trader rules").

1. Run `.venv/Scripts/python.exe -m scripts.trader pending`.
   - If it prints "No open decision round", reply with one line ("No open round.") and stop.
2. Read the regime, the analyst views (ABSTAIN means that analyst failed validation), the
   CANDIDATES table, DAY_PLAN (this morning's plan; each scenario's `st` is evaluated by Python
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
