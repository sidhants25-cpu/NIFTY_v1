# Trade ideas: connecting the mesh to the trades

Design of 29 Oct 2026, refined the same day after the second live paper session (PR #11) and built
in three phases (see **Build phases**). The open decisions of the first draft are settled in
**Decisions**; each has a config switch or a default Sidhant can change.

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

## Decisions

| # | Question | Settled as | Change it in |
|---|---|---|---|
| 1 | Who proposes ideas | The strategist only. Specialists SUPPORT or CHALLENGE on the idea's thread. One owner per idea, bounded token cost. | — |
| 2 | Structures | S1–S5 and S7, the families `desk/strategies.py` already prices. No single legs or ratios. | — |
| 3 | The grid | Shadow book only. The head trader's table holds only what the desk argued for; the grid's top candidate is traded virtually at every request as the baseline. | — |
| 4 | Arming confirmation | The trigger must hold for 2 snapshots in a row. `arm i3` lets the head trader ask early. | `ideas.arm_min` |
| 5 | Intraday floor | Three checks on every build: `today.POP_PCT` at or above a floor; the family's TARGET reachable by the flat (TARGET_MOVE_PTS not null) unless the idea has its own target; for S3/S7 without a target, a profit after a one-SD move its way. The POP floor is computed on a zero-drift distribution, the same bias that got the EV filter removed, so it starts low (30) and is Sidhant's to raise once the shadow book has data. | `ideas.min_pop_pct` |
| 6 | Morning brief proposing ideas | No. At 08:45 there is no live chain, so no leg can be priced or checked. The strategist's 09:20 opening wake turns the plan's scenarios (and the specialists' first reads) into ideas instead. | — |
| 7 | Exit authority | See **Exits**: risk and profit rules stay automatic as today; an idea's invalidation puts an exit review to Opus, as `--inval` does now. The shadow book, which has no Opus, follows every rule automatically. | — |

## Core idea

```
 specialists ──reads──▶ strategist ──IDEA (refs only)──▶ Python builds + prices
      ▲  SUPPORT / CHALLENGE  │                                  │
      └──────── idea thread on the board ◀────────────────────────┘
                                                                 │ every minute:
                                                    re-price, check trigger / invalidation
                                                                 │ trigger holds 2 min
                                                                 ▼
                         devil attacks it ──▶ head trader: ENTER idea / pass
                                                                 │
                                    entered: idea's exits watched │ armed: shadow book (entered or not)
```

An idea is a hypothesis about **today**. It names a market view, the structure that expresses it, where its strikes sit relative to levels the desk cares about, what must happen before it is worth entering, and what would prove it wrong. Python turns that into a priced candidate, using the same engine and the same `today` block as now. Python then keeps the candidate current until the idea arms, dies or expires.

### How a trade reaches Opus

1. **Direction and evidence.** Opus sets its view and priorities. The chief of staff coordinates the specialists and brings disagreements and unanswered questions to Opus. The strategist reads this work and may also receive a direct request from Opus.
2. **Proposal.** The strategist proposes a conditional idea: a market thesis, a structure anchored to feature references, an entry trigger, an invalidation and an optional target. The proposal is not an order. A malformed proposal (unknown feature, invented number, an anchor that is not a price level, a leg shape the family cannot have, over the cap) bounces back to the strategist at once, like any reply.
3. **Build.** At the next minute Python resolves the references to listed strikes, checks quotes and structure, and calculates the candidate's price, size and risk. If it rejects the idea, it posts the reason and its numbers on the idea's thread and wakes the strategist, which may revise it once.
4. **Track.** A built idea waits on the board. Python re-prices it and checks its trigger and invalidation each minute. The specialists can support or challenge it, and the chief of staff can surface their disagreement. If its invalidation holds before entry, the idea dies.
5. **Decision.** If the trigger holds for two snapshots, the idea arms and is brought directly to Opus with its current candidate and context. Opus decides to enter at full or half size, or pass. Opus can also request early consideration using `arm`.
6. **Execution and monitoring.** An ENTER decision goes through the existing re-pricing, coverage and risk checks before the paper broker can open the position. Python then watches the position's conditions and exit rules (see **Exits**).
7. **Review.** The shadow book records a virtual trade for every armed idea, including ones Opus passes, and for the mechanical grid as a comparison baseline.

For example, Opus may be interested in an upside breakout only if participation improves. The chief of staff follows up with price, chain and breadth; the strategist expresses the view as a conditional bullish spread; and Python watches for the trigger. Opus makes the entry decision when the idea is brought back.

## The idea object

### What the strategist writes (no numbers it did not copy)

The strategist's reply (`StrategistReply` in `desk/agents/schemas.py`) carries its read (conviction, evidence, rationale), up to 2 board posts, ids of its ideas to kill, and at most one new idea:

```json
{
  "thesis": "BREAKOUT_UP",
  "family": "S3",
  "direction": "BULL",
  "legs": [
    {"action": "BUY",  "side": "CE", "at": "OC.ATM_STRIKE",             "steps": 0},
    {"action": "SELL", "side": "CE", "at": "OC.CALL_WALLS.CALL_WALL_1", "steps": 0}
  ],
  "trigger":      [{"feature": "PX.SPOT", "op": ">", "threshold": "PX.OR_HIGH"},
                   {"feature": "PX.FUT_OI_CHG_PCT", "op": ">", "threshold": "-1.0"}],
  "invalidation": [{"feature": "PX.SPOT", "op": "<", "threshold": "PX.VWAP"}],
  "target":       [{"feature": "PX.SPOT", "op": ">", "threshold": "OC.CALL_WALLS.CALL_WALL_1"}],
  "why": "Pin breaks up only with new longs; CALL_WALL_1 is where call writers sit.",
  "refs": ["OC.MAX_PAIN", "PX.FUT_OI_CHG_PCT", "VOL.SQUEEZE"],
  "revises": null,
  "replaces": null
}
```

- **thesis** is an enum: BREAKOUT_UP, BREAKOUT_DOWN, FADE_UP, FADE_DOWN, PIN, VOL_UP, VOL_DOWN. It describes the market view, so the lead and the shadow book can group ideas.
- **family** is S1 to S7, and **direction** must match it: S3/S4/S6/S7 are BULL or BEAR, S1/S2 NEUTRAL, S5 LONG_VOL.
- **legs** anchor each strike to a feature id that resolves to a price level. The anchors are: OC.ATM_STRIKE, OC.CALL_WALLS.* and OC.PUT_WALLS.*, OC.MAX_PAIN, OC.EXPECTED_UPPER and OC.EXPECTED_LOWER, PX.SPOT, PX.VWAP, PX.OR_HIGH, PX.OR_LOW, PX.PREV_HIGH, PX.PREV_LOW, PX.PREV_CLOSE, the CPR levels (PX.CPR_PIVOT, PX.CPR_BC, PX.CPR_TC), and the morning plan's levels as `PLAN_LEVELS.LEVELS[i]`. `steps` is a signed integer from −5 to 5: Python snaps the anchor to the nearest listed strike for that side with a two-sided quote, then moves that many listed strikes up (+) or down (−).
- The leg shape is checked against the family when the reply arrives: a debit spread (S3/S7) is a BUY and a SELL on calls for BULL or puts for BEAR; a credit spread (S4) is a SELL and a BUY on puts for BULL or calls for BEAR; S1/S2 are a bought and a sold put plus a sold and a bought call; S5 buys a call and a put; S6 buys one call (BULL) or one put (BEAR), within 2 strikes of `OC.ATM_STRIKE`. Strike order is checked when Python builds it.
- **trigger**, **invalidation** and **target** each take up to three conditions, all of which must hold (AND). A condition is `{feature, op, threshold}` with op `<` or `>`, the same form as the head trader's `--inval`. The threshold is a numeric feature id on the same scale (the watches' same-scale check), or a number copied from the packet. An empty trigger means "arm now". **The invalidation needs at least one condition**: an idea with nothing that proves it wrong cannot be tracked or watched once entered.
- **why** is at most 300 characters. **refs** lists the feature ids the case rests on.
- **revises** names a rejected idea of its own this one revises (once per rejected idea). **replaces** names a live idea this one replaces; it is required when 3 ideas are already live.

### What Python adds

| Field | Source |
|---|---|
| `id` (i1, i2, …), `by`, `born`, `thread` (the board message that started its thread) | Python, when the reply is accepted |
| `cand`: the built candidate (legs, lots, max_loss, `today` block) or `issue` (why it does not build now) | `ideas.build` with `strategies.evaluate` + `intraday`, re-run every minute until it is entered or dies |
| `status`, `since`, `history` | lifecycle below |
| `trig` / `inval_now` / `target_now`: each condition with its value now and whether it holds | every minute |
| `support` / `challenge`: agent → message id, the latest of each agent on the thread | the idea thread (on demand) |
| `devil`: conviction, objection ref, message id | the devil's last attack on it |
| `shadow`: virtual entry and exit, P&L | shadow book |

Everything lives in the desk database (`data/desk/desk.db`, tables `idea` and `shadow`), so a restart resumes the ideas, their counters and the shadow book.

## Building an idea (Python)

`desk/ideas.build(spec, chain, values, ctx, costs, …) -> (Candidate | None, reason)`, run every minute for every live idea by `Desk.track_ideas`:

1. Resolve each anchor to its value this minute. Anchors are re-resolved every minute: an idea anchored at CALL_WALL_1 follows the wall if it migrates. What the head trader is offered is the candidate of the request; that is what is executed.
2. Snap to the nearest listed strike for the leg's side with a two-sided quote, move `steps` strikes, and check the leg is streamed by the feed (exits need live quotes).
3. Check the strike order for the family: a debit spread's long below its short for calls (above for puts); a credit spread's short nearer the money than its long; a condor's puts below its calls with wings outside the shorts; a fly's shorts on one strike with wings outside; a long strangle's call at or above its put. Legs are put in the grid's order, so the candidate id is the one the grid would give the same structure.
4. Price with `make_leg` and `evaluate` (sizing by worst case, costs, liquidity) and attach the `today` block. S7 and the regime's half-size cells are sized at half, as the grid does. The grid's structure filters apply: reward:risk at least 1.5 for S3/S7, condor credit at least a quarter of its widest wing.
5. Apply the intraday floor (decision 5): `today.POP_PCT` under `ideas.min_pop_pct` rejects; a TARGET that cannot be reached by the flat rejects unless the idea has a target of its own; an S3/S7 idea without a target needs `PNL_UP_1SD` (BULL) or `PNL_DOWN_1SD` (BEAR) above zero, because that is its profit level (see **Exits**).

The first build decides PROPOSED → TRACKED or REJECTED. A rejection is posted on the idea's thread with Python's reason and numbers, the thread is settled, and the strategist is woken (IDEA_REJECTED) with the rejected idea and its numbers in its IDEAS section, so it can revise with `revises` set. A revision that is rejected again does not wake it. Later re-prices that fail keep the idea TRACKED with an `issue` and no candidate; it cannot arm or be entered until it builds again.

The regime's selection matrix is not a filter for ideas, which are conditional on a market that has not happened yet; each row shows `matrix` IN or OUT so the head trader sees it. The playbook's hard rule stays hard: with EVENT_RISK, S1/S2/S4 ideas cannot be entered (they still arm, and the shadow book still trades them).

## Lifecycle

```
PROPOSED ──built ok──▶ TRACKED ──trigger holds 2 min──▶ ARMED ──head trader ENTER──▶ ENTERED ──position closed──▶ CLOSED
    │                     │  ▲                             │
    │ rejected            │  └── trigger fails 2 min ──────┘ (an `arm` by the head trader lasts until its decision)
    ▼                     │
 REJECTED          invalidation holds 2 min / entry cutoff / killed / replaced ──▶ DEAD   (from TRACKED or ARMED)
```

- **TRACKED**: Python re-prices it every minute, so its `today` block is always current. Its trigger and invalidation are checked in `desk/ideas.py` on the per-minute snapshot. An idea is an AND of up to three conditions with one hold counter, which is why it is not three independent watches; once entered, its invalidation becomes POSITION watches in `desk/watches.py` like `--inval`. A condition whose feature is missing this minute leaves the counters as they are.
- **ARMED**: the trigger has held for 2 snapshots and the idea has a built candidate. The conductor puts `IDEA i3 ARMED: BREAKOUT_UP` at the front of the pending head-trader reasons. The 5-minute gap applies. Passing on an armed idea (NO_TRADE) leaves it armed and enterable in later requests without asking again; it goes back to TRACKED when its trigger has failed for 2 snapshots.
- **ENTERED**: the head trader answers ENTER with the idea's id, FULL or HALF. Execution is unchanged: re-price tolerance, coverage, risk gate. The idea's invalidation becomes the position's POSITION watches (with any `--inval` the trader adds), and its target becomes an exit.
- **DEAD**: the invalidation held for 2 snapshots, the entry cutoff passed (`no_entry_after`, 13:30 on expiry day), the head trader or strategist killed it, or it was replaced. A dead idea keeps its record and its shadow result, and its thread is settled so it leaves the inboxes.
- **Caps**: at most 3 ideas PROPOSED, TRACKED or ARMED at once (`ideas.max_live`), and no daily cap on proposals by default (`ideas.max_per_day: null`; a number caps proposals per day, rejected ones included). A new idea over the live cap must name the one it replaces.

## Who does what

**Strategist (new seat, DeepSeek).** Part of the Head Trader's Office and a direct report to Opus. Its packet holds MENU (the standard shapes at the money, S6/S3/S4 each way and S5, priced every minute exactly as an idea is built: numbers, or why it would be rejected), and PX, OC, VOL, BR_SUMMARY, EV, REGIME, PLAN_LEVELS and DATA; DAY_PLAN with each scenario's live status; the head trader's latest view and watch; IDEAS (its live ideas with their candidates and condition states, today's rejected and dead ones with their reasons, free slots and proposals left today); and its DESK lens (wake reason, notebook, MY_RECORD, the desk's tape, DESK_PLAN, inbox, MY_WATCHES). It is an agent of the mesh like the specialists (29 Oct): its reply is an analyst's (conviction, evidence, rationale, hypotheses, watches) plus a `bias` (BULL, BEAR or NEUTRAL: the way it leans, its stance on the tape the specialists and the lead read), at most one new idea, kills, and up to 3 posts (to answer each challenge on its idea, ask, or note). Its hypotheses are the setup it is waiting for and come back to it in its notebook; a watch wakes it when the setup forms, instead of an idea proposed before it is ready. It runs in its own lane: the desk never waits for its call. It wakes:
- at 09:20 with the specialists' opening reads (OPENING),
- after specialist reads that changed a stance,
- when a plan scenario changes (after the 3-minute confirmation),
- when an idea of its own is rejected or dies (once each),
- when Opus orders it (`order strategist --idea "…"` or `--task`), or a question or challenge is addressed to it,
- when one of its watches fires.

It does not wake when the desk is quiet or after the entry cutoff.

**Specialists.** Each live idea's thread (its IDEA message and Python's build note, both desk-wide) reaches their inbox. They SUPPORT or CHALLENGE it by message id, with refs to their own features: chain on the anchor walls, price on the trigger, vol on whether a debit or a credit is right, breadth on participation. Board kinds and validation are unchanged. Each idea row shows who supports and who challenges it (each agent's latest on the thread).

**Devil.** It attacks, in order: an idea the head trader challenged (`order devil --challenge i3`), else the most recently ARMED idea, else the TRACKED idea closest to arming (most trigger conditions holding, then the longest hold). Its attack is posted on the idea's thread and kept on the idea. With no live idea there is no attack.

**Chief of staff (existing desk lead).** A direct report to Opus, it coordinates specialist work and follows up on Opus's priorities and unanswered questions. Its packet gains IDEAS (each live idea, its status, who backs and who challenges it, unanswered challenges, shadow results), and its brief an IDEAS line. When an idea arms with an unanswered CHALLENGE from the specialist who owns its trigger's domain, Python adds it to the arming reason ("unanswered CHALLENGE m52 from price"), so the escalation never depends on a model noticing. The strategist communicates directly with Opus; the chief of staff does not approve or filter its ideas.

**Head trader (Opus).** It can direct and question the chief of staff and strategist independently, and retains the final entry decision. The request's CANDIDATES table becomes **IDEAS** (shown only while ENTRIES is OPEN). Each row holds the id, thesis, family, status, `enterable` (true, or why not), the trigger, invalidation and target with values now, who supports and challenges, the devil's verdict, `fits` and `matrix`, the built candidate with its `today` block, and its shadow trade. New orders:
- `scripts.trader order strategist --idea "<plain words>"`: ask for an idea, which the strategist must express in the schema;
- `scripts.trader kill i3`;
- `scripts.trader arm i3`: ask now even though the trigger hasn't fired; the trader takes responsibility. The idea must have a built candidate.

ENTER takes an idea id (`decide --action ENTER --idea i3 --size FULL`); EXIT_REQUEST still takes the open position's candidate id. When no idea is armed, NO_TRADE is the expected answer.

**Python.** Python builds, prices, watches, enforces the caps and runs the shadow book. It also keeps the mechanical grid running **in the shadow book only**, as the baseline the mesh has to beat.

## Exits

Who closes what, for a real position entered from an idea:

| Rule | Who | Notes |
|---|---|---|
| Kill switch, daily stop, flat at 15:15 | Python, automatic | unchanged |
| Family stop (`EXIT_RULES`), S1 short-delta and short-strike stops, S3/S6/S7 trend exit, time stop (S3/S7 60 minutes, S6 30) | Python, automatic | unchanged, the hard backstop |
| Family profit target (S1/S2/S4/S5; S6 +50% of the premium) | Python, automatic | unchanged; an S6 idea with target conditions uses them instead |
| S3/S7 profit target | Python, automatic | The rule "65% of the at-expiry max profit" cannot be reached intraday (open item 1 in PR #11). An idea with a target uses its target instead; an idea without one uses `today.PNL_UP_1SD` (BULL) or `PNL_DOWN_1SD` (BEAR), frozen at entry and scaled to the lots held, which the head trader sees before entering. |
| The idea's target conditions | Python, automatic | held 2 snapshots; on a position with a Trade Card they count as T1 when it is in profit (half booked, stop to breakeven, the trail and T2 run the rest); otherwise the trade manager is told (POSITIONS TARGET_HELD). Since the risk engine, entered ideas exit by their card (docs/RISK_DESIGN.md); the family rules above apply to the grid's shadow trades |
| The idea's invalidation | **Opus** | POSITION watches: an exit review is put to the head trader at once (not held by the gap), as `--inval` does now. Whether the thesis is broken is a judgment, so the head trader makes it. |
| Any other early exit | **Opus** | EXIT_REQUEST |

The playbook's rule holds: Claude may request an early exit, never delay one. The shadow book has no Opus, so it exits on the invalidation automatically; that is the only place its rules differ from a real position's.

## Shadow book

Every idea that reaches ARMED gets a virtual entry at the prices it would have filled at (asks for buys, bids for sells, plus slippage, as the paper broker does), at its full lots. The grid's top tradeable candidate gets the same at every head-trader request while entries are open, unless the same structure is already open in the shadow book. Python follows each one every minute until:
- the idea's invalidation or target holds for 2 snapshots;
- an exit rule of the table above fires (S3/S7 use the same one-SD profit level, for the grid too, so both are judged alike);
- the flat at 15:15.

The result is the P&L net of round-trip costs. `scripts.trader show ideas` lists it during the day. At the close `data/desk/ideas/<date>.json` holds every idea with its history, the shadow book and a short summary, for example "BREAKOUT_UP i2 armed 13:52, shadow +1410; grid S3 13:30 shadow -380; ideas net +1410, grid net -380". The summary goes into the day's end-of-session record, which tomorrow's morning brief reads (DESK_YESTERDAY), and the lead sees the shadow results in its IDEAS during the day. Over a few weeks this answers whether the mesh's ideas beat the grid, which nothing can answer today.

## Tokens and time

- The strategist adds one call per wake. With the triggers above, that is about 8–12 calls a day at about 5k prompt tokens each, in line with the specialists measured on 29 Oct (3.7–5.1k).
- An idea's thread adds at most 6 messages to an inbox, the existing cap. Rejected and dead ideas leave the inboxes.
- Re-pricing the live ideas every minute is Python-only (at most 3 ideas, about the cost of the current grid), with no model calls. Proposals are built at the next minute, so no model ever waits on pricing.
- An ARMED request replaces most HEARTBEAT requests. Those currently arrive every 30 minutes with nothing new.

## What does not change

- No agent types a strike, price or size. Anchors are feature ids, and steps are small integers. The validator still rejects any foreign number.
- The risk gate, the paper broker, the daily stop, `max_loss_per_trade`, `max_lots`, `no_entry_after`, the 3-of-4 coverage rule and live-trading approval are untouched.
- The head trader still makes every entry and every early exit; mechanical stops and targets stay mechanical.

## Build phases

1. **Ideas and the strategist.** The schema and validator, `desk/ideas.py` (build, store in `desk.db` table `idea`, lifecycle, re-price each minute), the strategist seat and prompt, the IDEAS section in the head-trader packet, `ENTER --idea`, and the `kill`/`arm`/`--idea` orders. The grid leaves the trader's table.
2. **Debate on ideas.** Idea threads in inboxes, support/challenge per idea, the devil on the arming idea, IDEAS in the lead's packet and brief, the unanswered-challenge escalation.
3. **Shadow book and idea exits.** Virtual fills and exits (`desk/shadow.py`, table `shadow`), the grid baseline, the end-of-day file and summary, and idea-driven exits for entered positions.

Tests cover building from anchors on a synthetic chain, each rejection reason, each lifecycle transition, the caps, arming through the conductor to an ENTER, the strategist's wakes, the shadow book's fills and exits, and the idea exits of a real position.

Before a live paper session, check it against the 29 Oct board and snapshots (`data/desk/snapshots/2026-10-29.jsonl`): the snapshots hold every feature, so the conditions, anchors and arming times of the ideas the desk argued for (a BREAKOUT_UP idea anchored at CALL_WALL_1 with an OI trigger) can be replayed; pricing needs the chain, which the snapshots do not keep, so the PIN credit rejection is checked in the first paper session instead.

## Left for Sidhant

- The POP floor (`ideas.min_pop_pct`, 30 to start): raise it once the shadow book shows where losing ideas sat.
- Whether the strategist should also wake on a slow heartbeat on days when nothing changes its inputs.
