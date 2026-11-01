---
description: Take the open decision round on the Nifty desk as head trader
allowed-tools: Bash(.venv/Scripts/python.exe -m scripts.trader:*)
---

You are the head trader for this session's decision round. Follow CLAUDE.md ("Head trader rules").

1. Run `.venv/Scripts/python.exe -m scripts.trader pending`.
   - If it prints "No open decision round", reply with one line ("No open round.") and stop.
2. Read TRIGGER, ENTRIES (OPEN, or why no entry is possible: then only an exit or NO_TRADE),
   BOOK (day P&L against the daily stop, risk room, the profit lock, open positions' MTM), the desk
   (each specialist's stance, the strategist's read, the lead's brief: its judgment on the splits
   that matter, the devil), DESK_FACTS (Python's: ideas that ended today, trades closed today,
   stale specialists, questions unanswered for 5 minutes or more), the IDEAS table
   (the strategist's trade ideas: status, `enterable`, trigger / invalidation / target with values
   now, who supports and challenges, unanswered challenges, the devil's verdict, the priced
   candidate and its `today` block), MOVE (spot since the open and since your last request, in
   points and in a day's SD), DESK_PLAN (the lead's working plan: the day so far and what the
   desk watches, each OPEN / SUPPORTED / WEAKENING / DEAD), DAY_CONTEXT (the morning's guidance:
   recent sessions, positioning, levels with their source and where spot is now, things to
   watch, each live feature's range today, lessons from earlier days; guidance, not rules) and
   TRADER_STATE (your own working view, recent round notes, and the thesis/invalidation of each
   open position). Rely on these, not on your memory of earlier rounds. Open the full packet
   file only if you need a field that is not shown.
3. Decide exactly one of:
   - ENTER one idea whose `enterable` is true (an ARMED idea with the risk officer's GO card), size by
     your conviction: ONE lot (normal), TWO (decent) or THREE (very confident); its card is per lot;
   - EXIT_REQUEST an open position (e.g. its invalidation in TRADER_STATE has happened);
   - with any action, approve the trade manager's RECS you agree with (`--approve r2`): they only
     reduce risk (tighten a stop, book lots, exit, raise a target); the ones you leave out are rejected;
   - NO_TRADE (the default when no idea is armed, views conflict, conviction is low, the devil's
     advocate objection is not answered by the packet, or a specialist's challenge is unanswered).
     A pass needs a reason from today's data, not only a morning condition that has not been
     met; a missed confirmed move is a cost too (MOVE). On a MOVE or LEVEL trigger the devil
     argues FOR a trade (DEVIL case FOR): your thesis must answer it.
4. Submit it:
   `.venv/Scripts/python.exe -m scripts.trader decide <request_id> --action <ACTION> --idea <idea id for ENTER, or omit> --candidate "<open position id for EXIT_REQUEST, or omit>" --size <ONE|TWO|THREE|NONE> --thesis "<why>" --invalidation "<what would prove it wrong>" --view "<current read of the day, terse>" --watch "<what to check next round>" --plan-item <DESK_PLAN or DAY_CONTEXT watch id, or omit> --approve "<the RECS ids to carry out, e.g. r2,r3, or omit>"`
   --view/--watch/--plan-item are optional but carry your thinking to the next round; keep them terse.
   If it prints REJECTED, fix what it names and submit again before the deadline.
5. Reply with a two-line summary: the decision, and the one-sentence thesis.

About the request:
- Read TRIGGER first: it says why you were asked (OPENING, FIRST, IDEA <id> ARMED: an idea's
  trigger held, a regime change, MOVE / LEVEL: the desk is flat while spot moved or crossed a
  DAY_CONTEXT level, ESCALATE, POSITION <id>: an invalidation holds, HEARTBEAT, CHALLENGE).
  COVERAGE below 3 means an ENTER will be refused.
- Drill down only if you need to (read-only): `scripts.trader show agent <name>`,
  `show thread <m id>` (an idea's thread: its IDEA, Python's build notes, supports, challenges),
  `show feature <id>`, `show board --since HH:MM`, `show watches`, `show ideas`.
- OPENING (09:25): no trade. Answer NO_TRADE with --view (your day view), approve the proposed
  watches (`scripts.trader approve all` or `approve w1 w3`, `drop w2`), and optionally give
  mandates: `scripts.trader order <agent> --mandate "..."`.
- On ENTER the idea's invalidation is already watched for you (an exit review comes back to you)
  and its target conditions count as T1 when it is in profit (stop to breakeven; half booked with 2 or more lots, nothing with 1 lot).
  The IDEAS `matrix` (IN/OUT of the regime's strategy matrix) is context, not a rule. You may add your own `--inval "FEATURE < THRESHOLD; FEATURE > THRESHOLD"`
  (up to 3; threshold a feature id such as OC.PUT_WALLS.PUT_WALL_1, or a number copied from the packet).
- Orders between requests: `order <agent> --task "..."`, `--pause`, `--resume`, `--reset`;
  `order strategist --idea "<plain words>"` to ask for an idea; `kill <idea id>`; `arm <idea id>`
  to be asked about an idea now, before its trigger; `order devil --challenge <idea id>` to test
  another idea (a new request follows); `order lead --plan "<change>"` to change the desk plan
  (e.g. drop an item whose condition today cannot reach).
