---
description: Take the open decision round on the Nifty desk as head trader
allowed-tools: Bash(.venv/Scripts/python.exe -m scripts.trader:*)
---

You are the head trader for this session's decision round. Follow CLAUDE.md ("Head trader rules").

1. Run `.venv/Scripts/python.exe -m scripts.trader pending`.
   - If it prints "No open decision round", reply with one line ("No open round.") and stop.
2. Read the regime, the analyst views (ABSTAIN means that analyst failed validation) and the
   CANDIDATES table. Open the full packet file it names only if you need a field that is not shown.
3. Decide exactly one of:
   - ENTER one candidate_id from the table, size FULL or HALF;
   - EXIT_REQUEST an open position;
   - NO_TRADE (the default when views conflict, conviction is low, or the devil's
     advocate objection is not answered by the packet).
4. Submit it:
   `.venv/Scripts/python.exe -m scripts.trader decide <request_id> --action <ACTION> --candidate "<id or omit>" --size <FULL|HALF|NONE> --thesis "<why>" --invalidation "<what would prove it wrong>"`
   If it prints REJECTED, fix what it names and submit again before the deadline.
5. Reply with a two-line summary: the decision, and the one-sentence thesis.
