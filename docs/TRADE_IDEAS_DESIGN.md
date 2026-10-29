# Trade ideas: connecting the mesh to the trades

Proposed design, 29 Oct 2026. Not built yet. Follows the second live paper session (PR #11).

The desk's mesh debates well, but none of its reasoning reaches the trades. Candidates come from a mechanical grid that picks strikes by delta bands and ranks them by an expiry score, whatever the desk is saying. This design makes **trade ideas** a first-class object. The mesh proposes, debates and tracks ideas. Python builds, prices and watches them. The head trader is asked when an idea's trigger fires, and decides on that idea with its full history in front of it. Python still computes every number, and no agent ever types a strike or a price.

## The Head Trader's Office

The Head Trader's Office is the working team around Opus. The existing desk lead and the new strategist are extensions of the head trader's work, handled by two separate agents. Both report directly to Opus, have direct access to it, and can work with each other.

```text
                    OPUS — HEAD TRADER
                 Sets direction and decides
                           │
             ┌─────────────┴─────────────┐
             │                           │
    CHIEF OF STAFF                  STRATEGIST
    Existing desk lead              New agent
    Coordinates the desk            Develops trade ideas
             │                           │
             └────── specialist desk ────┘
```

- **Opus, head trader:** owns the day view, trading priorities and final entry decisions. It can direct and question either agent and inspect the specialists' underlying reads and debate.
- **Chief of staff, the existing desk lead:** coordinates the specialists, follows up on Opus's priorities and unanswered questions, and briefs Opus on the desk's work, including disagreements. It can coordinate feedback on ideas, but is not a gatekeeper between the strategist and Opus.
- **Strategist, a new agent:** develops, revises and maintains conditional trade ideas using Opus's direction, the day plan and the specialists' reads. It can propose an idea on its own when conditions change, or respond to a request from Opus. It presents ideas directly to Opus; it cannot enter a trade.

The agents do not replace Opus's judgment. Python builds and monitors proposals between agent calls and enforces the existing execution and risk checks.

## Why: what the 29 Oct session showed

From 11:30 to the close of the session the desk took no trades, and every NO_TRADE was justified. But the reasons it gave were never turned into anything tradeable:

- Chain and the devil agreed that 22800 was a pin: max pain, CALL_WALL_3 and PUT_WALL_3 on one strike. Chain and vol agreed that "if the squeeze resolves up, CALL_WALL_1 23000 is the draw". Price said "up-break needs OI up, not more covering". Breadth called the move "a breakout in name only".
- The CANDIDATES table showed the same 22850/23100 and 22900/23150 call spreads and 22600/22500 put spreads all afternoon. The generator (`desk/strategies.py`) chooses strikes by delta band (debit: long 0.45–0.62, short 0.20–0.36; credit: short 0.18–0.28). It never anchors to the walls, max pain or plan levels the desk was discussing.
- The head trader wrote real trade ideas into `--watch` every round. For example, at 12:18: "clean break of CALL_WALL_1 with fresh long buildup". At 13:29: "w26 FUT_OI_CHG_PCT > -1.0 with w24 ADX up and w30 breadth together would justify the S3". Nothing tracked those conditions, priced the trade they implied, or brought it back when they came true.
- The devil could only attack the grid's top row. Specialists argued about the market, never about a specific trade.
- With no trades and nothing tracked, the session gives no evidence about whether the mesh's reasoning has any edge.

## Core idea

```
 specialists ──reads──▶ strategist ──IDEA (refs only)──▶ Python builds + prices
      ▲  SUPPORT / CHALLENGE  │                                  │
      └──────── idea thread on the board ◀────────────────────────┘
                                                                 │ every minute:
                                                    re-price, check trigger / invalidation
                                                                 │ trigger holds
                                                                 ▼
                         devil attacks it ──▶ head trader: ENTER idea / pass
                                                                 │
                                    entered: idea's exits watched │ not entered: shadow book
```

An idea is a hypothesis about **today**. It names a market view, the structure that expresses it, where its strikes sit relative to levels the desk cares about, what must happen before it is worth entering, and what would prove it wrong. Python turns that into a priced candidate, using the same engine and the same `today` block as now. Python then keeps the candidate current until the idea arms, dies or expires.

### How a trade reaches Opus

1. **Direction and evidence.** Opus sets its view and priorities. The chief of staff coordinates the specialists and brings disagreements and unanswered questions to Opus. The strategist reads this work and may also receive a direct request from Opus.
2. **Proposal.** The strategist proposes a conditional idea: a market thesis, a structure anchored to feature references, an entry trigger, an invalidation and a target. The proposal is not an order.
3. **Build.** Python resolves the references to listed strikes, checks quotes and structure, and calculates the candidate's price, size and risk. If it rejects the idea, it returns the reason and available numbers to the strategist for a possible revision.
4. **Track.** A built idea waits on the board. Python re-prices it and checks its trigger and invalidation each minute. The specialists can support or challenge it, and the chief of staff can surface their disagreement. If invalidated before entry, the idea dies.
5. **Decision.** If the trigger holds for two minutes, the idea arms and is brought directly to Opus with its current candidate and context. Opus decides to enter at full or half size, or pass. Opus can also request early consideration using `arm`.
6. **Execution and monitoring.** An ENTER decision goes through the existing re-pricing, coverage and risk checks before the paper broker can open the position. Python then watches the position's conditions and exit rules. The precise division between automatic exits and requests for Opus to decide remains open below.
7. **Review.** In phase 3, the shadow book records a virtual trade for every armed idea, including ones Opus passes, and tracks the mechanical grid as a comparison baseline.

For example, Opus may be interested in an upside breakout only if participation improves. The chief of staff follows up with price, chain and breadth; the strategist expresses the view as a conditional bullish spread; and Python watches for the trigger. Opus makes the entry decision when the idea is brought back.

## The idea object

### What an agent writes (no numbers it did not copy)

```json
{
  "thesis": "BREAKOUT_UP",
  "family": "S3",
  "direction": "BULL",
  "legs": [
    {"action": "BUY",  "side": "CE", "at": "OC.ATM_STRIKE",                "steps": 0},
    {"action": "SELL", "side": "CE", "at": "OC.CALL_WALLS.CALL_WALL_1",    "steps": 0}
  ],
  "trigger":      [["PX.SPOT", ">", "PX.OR_HIGH"], ["PX.FUT_OI_CHG_PCT", ">", "-1.0"]],
  "invalidation": [["PX.SPOT", "<", "PX.VWAP"]],
  "target":       [["PX.SPOT", ">", "OC.CALL_WALLS.CALL_WALL_1"]],
  "why": "Pin breaks up only with new longs; 23000 is where call writers sit.",
  "refs": ["OC.MAX_PAIN", "PX.FUT_OI_CHG_PCT", "VOL.SQUEEZE"]
}
```

- **thesis** is an enum: BREAKOUT_UP, BREAKOUT_DOWN, FADE_UP, FADE_DOWN, PIN, VOL_UP, VOL_DOWN. It describes the market view, so the lead and the shadow book can group ideas.
- **family** is S1 to S5 or S7, the families `desk/strategies.py` already prices. Phase 1 adds no new structures.
- **legs** anchor each strike to a feature id that resolves to a price level. The anchors are: OC.ATM_STRIKE, the OC.CALL_WALLS.* and OC.PUT_WALLS.* walls, OC.MAX_PAIN, OC.EXPECTED_UPPER and OC.EXPECTED_LOWER, PX.VWAP, PX.OR_HIGH, PX.OR_LOW, PX.PREV_HIGH, PX.PREV_LOW, and the morning plan's levels (PLAN_LEVELS by index). `steps` shifts the strike by that many listed strikes; it is a small integer, which the validator already allows as a free word (0–10). Python snaps each anchor to the nearest listed strike for that side.
- **trigger**, **invalidation** and **target** each take up to three conditions, all of which must hold (AND). A condition is `[feature, op, threshold]`, where the threshold is a feature id or a number copied from the packet. This is the same form and the same validator as today's `--inval` and agent watches, including the new same-scale check. An empty trigger means "arm now".
- **why** is at most 300 characters. **refs** lists the feature ids the case rests on.

### What Python adds

| Field | Source |
|---|---|
| `id` (i1, i2, …), `by`, `born`, `thread` (its board thread) | Python |
| `cand`: the built candidate (legs, lots, max_loss, `today` block) | `strategies.evaluate` + `intraday`, re-run every minute |
| `status`, `status_since`, `history` | lifecycle below |
| `support` / `challenge`: agent → message id | the idea thread |
| `shadow`: virtual entry and exit, P&L | shadow book |

## Building an idea (Python)

`desk/ideas.py` gains `build(idea, chain, market, ctx, costs) -> Candidate | Rejection`:

1. Resolve every anchor through the validator's `resolve`, so short forms work as they do now. The anchor must be a numeric price-level feature, or the idea is rejected with "anchor X is not a price level".
2. Snap the anchor plus `steps` to a listed strike with live two-sided quotes on the feed; streamable is checked as `offer()` does now.
3. Check the shape is legal for the family. A debit spread's long and short legs must be in the right order with width ≥ 1 step. A condor or fly must have wings outside the shorts. Any failure is rejected with a reason.
4. Price with `make_leg` and `evaluate` (sizing, costs, liquidity) and attach the `today` block. The candidate id follows today's format, so the risk gate and broker need no change.
5. Apply the intraday floor that is missing today. Reject an idea whose `today.POP_PCT` is under a configurable floor, or whose `TARGET` cannot be reached and has no target condition of its own. Today all four S4 candidates would have been rejected with their own numbers, and the rejection would have gone back to the strategist. That feedback is the point.

A rejected idea is posted to its thread with Python's reason and numbers. The author can revise it once, using the same bounce the validator already does.

## Lifecycle

```
PROPOSED ──built ok──▶ TRACKED ──trigger holds 2 min──▶ ARMED ──head trader ENTER──▶ ENTERED ──exit──▶ CLOSED
    │                     │  ▲                             │
    │ rejected            │  └── trigger lapses (no ENTER) ─┘
    ▼                     │
 REJECTED          invalidation holds / 14:30 / killed ──▶ DEAD
```

- **TRACKED**: Python re-prices it every minute, so its `today` block is always current. The trigger and invalidation are evaluated by the watch engine (`desk/watches.py`) as a new priority, IDEA.
- **ARMED**: the trigger has held for 2 minutes, which reuses the confirmation idea from the scenario fix. The conductor opens a head-trader request with the reason `IDEA i3 ARMED: <thesis>`. The 5-minute gap applies, but an armed idea moves to the front of the pending reasons.
- **ENTERED**: the head trader answers `ENTER i3 FULL|HALF`. Execution is unchanged: re-price tolerance, coverage, risk gate. The idea's invalidation and target become the position's watches (today's POSITION priority), so the trader no longer re-types `--inval`.
- **DEAD**: the invalidation held, 14:30 passed (`no_entry_after`), the head trader or strategist killed it, or it was replaced. A dead idea keeps its record and its shadow result.
- **Caps**: at most 3 ideas TRACKED or ARMED at once, and at most 8 proposed per day. A new idea over the cap must name the one it replaces.

## Who does what

**Strategist (new seat, DeepSeek).** Part of the Head Trader's Office and a direct report to Opus. It was in the original mesh design and never built. It reads the tape (every specialist's stance and view), DESK_SO_FAR, the active DAY_PLAN scenario, the live ideas with their `today` blocks, and the head trader's latest `--view`/`--watch`. It writes at most one new idea per wake, plus kills or revisions. It wakes:
- after each round of specialist reads that changed a stance,
- when a scenario changes (after the 3-minute confirmation),
- when an idea it owns is rejected or dies,
- on a head-trader order.

It is the only seat that proposes ideas. Specialists react to them; they do not propose. This keeps one owner per idea and bounds the token cost.

**Specialists.** Each live idea's thread appears in their inbox. They SUPPORT or CHALLENGE it, with refs to their own features: chain on the anchor walls, price on the trigger, vol on whether a debit or a credit is right, breadth on participation. Board kinds and validation are unchanged. Each idea row shows a running count of support and challenge.

**Devil.** It attacks the idea that is ARMED, or the TRACKED idea closest to arming, instead of the grid's top row. The idea's thread is its context.

**Chief of staff (existing desk lead).** A direct report to Opus, it coordinates specialist work and follows up on Opus's priorities and unanswered questions. Its brief gains an IDEAS line: each live idea, its status, who backs and who challenges it, and any unanswered challenge. It escalates when an armed idea has an unanswered challenge from the specialist who owns the trigger's domain. The strategist can communicate directly with Opus; the chief of staff does not approve or filter its ideas.

**Head trader (Opus).** It can direct and question the chief of staff and strategist independently, and retains the final entry decision. The request's CANDIDATES table becomes **IDEAS**. Each row holds the id, thesis, status, trigger state, support/challenge counts, the devil's verdict and the built candidate with its `today` block. New orders:
- `order strategist --idea "<plain words>"`: ask for an idea, which the strategist must express in the schema;
- `kill i3`;
- `arm i3`: ask now even though the trigger hasn't fired; the trader takes responsibility.

ENTER takes an idea id. When no idea is armed, a NO_TRADE is expected, and HEARTBEAT requests can be shorter.

**Python.** Python builds, prices, watches, enforces the caps and runs the shadow book. It also keeps the mechanical grid running **in the shadow book only**, as the baseline the mesh has to beat.

## Shadow book

Every idea that reaches ARMED gets a virtual entry at the prices it would have filled at (asks for buys, bids for sells, as the paper broker does). Python then follows its own exits:
- the idea's target or invalidation;
- the S-family stop from `EXIT_RULES`;
- the time stop;
- the flat at 15:15.

The result is the P&L net of round-trip costs. The grid's top candidate gets the same treatment at every head-trader request.

At the end of the day `data/desk/ideas/<date>.json` holds every idea with its history and shadow result. A short IDEAS section goes into the lead's day story and tomorrow's morning brief, for example: "BREAKOUT_UP i2 armed 13:52, shadow +₹1,410; grid S3 shadow −₹380". Over a few weeks this answers whether the mesh's ideas beat the grid, which nothing can answer today.

## Exits

The idea's target replaces the S3/S7 rule "65% of the at-expiry max profit", which cannot be reached intraday (open item 1 in PR #11). Exits are checked in this order:
1. the idea's invalidation;
2. the idea's target;
3. the family stop from `EXIT_RULES`, kept as a hard backstop;
4. the 60-minute no-progress time stop;
5. the flat at 15:15.

An idea without a target falls back to `today.PNL_UP_1SD` (or `PNL_DOWN_1SD` for bears) as the profit level, which the head trader can see before entering.

## Tokens and time

- The strategist adds one call per wake. With the triggers above, that is about 8–12 calls a day at about 5k prompt tokens each, in line with the specialists measured on 29 Oct (3.7–5.1k).
- An idea's thread adds at most 6 messages to an inbox, the existing cap. Rejected and dead ideas leave the inboxes.
- Re-pricing the live ideas every minute is Python-only (the 3 ideas cost about as much as the current grid), with no model calls.
- An ARMED request replaces most HEARTBEAT requests. Those currently arrive every 30 minutes with nothing new.

## What does not change

- No agent types a strike, price or size. Anchors are feature ids, and steps are small integers. The validator still rejects any foreign number.
- The risk gate, the paper broker, the daily stop, `max_loss_per_trade`, `max_lots`, `no_entry_after`, the 3-of-4 coverage rule and live-trading approval are untouched.
- The head trader still makes every entry and every early exit.

The last point needs a precise implementation decision: which watched conditions request an Opus exit decision, and which hard stops or force-flat rules execute automatically? The shadow book's hypothetical exits do not settle authority over real positions.

## Build phases

1. **Ideas and the strategist.** Covers the schema and validator, `desk/ideas.py` (build, store in `desk.db` table `idea`, lifecycle, re-price each minute), IDEA-priority watches, the strategist seat and prompt, the IDEAS section in the head-trader packet, `ENTER <idea id>`, and the `kill`/`arm`/`--idea` orders. The grid moves to the shadow book; until phase 3 it is still logged. This is the smallest version that connects the mesh to trades. Tests: build from anchors on a synthetic chain, each rejection reason, each lifecycle transition, the cap, and the arming trigger through the conductor.
2. **Debate on ideas.** Idea threads in inboxes, SUPPORT/CHALLENGE counts, the devil on the arming idea, the IDEAS line in the lead's brief, the escalation rule.
3. **Shadow book and idea exits.** Virtual fills and exits, the grid baseline, the end-of-day file, the brief and day story sections, and idea-driven exits for entered positions.

Each phase is replayed against the 29 Oct board and snapshots (`data/desk/snapshots/2026-10-29.jsonl`) before a live paper session. On that day, phase 1 should have produced a BREAKOUT_UP idea anchored at CALL_WALL_1 with an OI trigger, and Python should have rejected a PIN credit structure with its intraday numbers.

## Decisions needed

1. **Who proposes ideas.** Proposed: the strategist only, with specialists supporting or challenging. The alternative is any specialist, which costs more tokens and spreads ownership of each idea.
2. **Structures.** Proposed: the S1–S5/S7 families only in phase 1. The alternative is allowing single long options or ratio spreads, which needs new pricing and exit rules.
3. **The grid.** Proposed: shadow-only from phase 1, so the trader's table holds only what the desk argued for. The alternative is offering both until the shadow book shows ideas winning.
4. **Arming confirmation.** Proposed: 2 minutes, and `arm` lets the trader override.
5. **Intraday floor for a built idea.** A `today.POP_PCT` floor and/or `PNL_SPOT_UNCHANGED` limit, set in `config/settings.yaml`. The value is yours to choose; 29 Oct candidates ran from 36.8 to 46.5.
6. **Morning brief.** Should the 08:45 brief propose the day's first one or two ideas (as DAY_PLAN scenarios with legs), so the strategist starts from them at 09:20?
7. **Exit authority.** Which idea conditions and existing stops require Opus to decide, and which execute automatically? Define this before implementing idea-driven exits for entered positions.
