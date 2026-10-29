# Agent mesh design review

Review of [AGENT_MESH_DESIGN.md](AGENT_MESH_DESIGN.md), 28 Oct 2026. This captures the discussion and proposed direction; it is not an implementation specification or a replacement for the original design.

## What this review is trying to solve

The original design gives Opus two related jobs: making trading decisions and managing the team. It also makes the desk lead the sole author of the note Opus sees, introduces a strategist between the specialists and Opus, and schedules full rounds every 15 minutes. The proposal gives less attention to the data each agent receives and to when agents should work.

The direction discussed is to simplify the roles, make the desk more event-driven, and treat data delivery as a first-class part of the design. The exact Opus desk view, heartbeat policy and implementation details remain open for discussion.

## Roles and authority

**Opus remains the head trader.** It owns the day view, interprets the desk's evidence, connects that evidence to the day plan and available candidates, and makes entry and requested exit decisions. It sets strategic priorities for the team.

**Remove the proposed strategist.** Connecting the specialists' reads, scenarios and candidate trades is part of Opus's trading job. Specialists can explain how their evidence supports or challenges a scenario, while the desk lead organizes the evidence without making the strategy decision.

**Make the desk lead a chief of staff.** It translates Opus's priorities into tasks, coordinates discussions, follows up on unanswered questions, tracks stale views and watches, and helps Opus navigate the desk's work. It can handle routine administration without Opus directing every pairing, pause or follow-up.

The lead should not control what Opus is allowed to see. It can write a briefing and point to important work, but Opus needs access to specialist reads, the relevant discussion, disagreements, missing or stale data, and the underlying board. The lead does not change the day plan, make trade decisions or override Python's risk rules.

**Specialists** own their domains, interpret data, maintain their views and watches, and ask or challenge one another. The devil's advocate should challenge the actual idea or position being considered when useful. Mechanical position management remains in Python; a dedicated position agent versus a position-review duty coordinated by the lead is still an open choice.

## When agents work

The proposed cadence moves from fixed full-desk rounds toward an active opening followed by tripwires and reviews. The opening schedule needs further design; 10:15 is a possible starting point for the transition, not a fixed decision. There should still be no trade before 09:30 under the current rules.

An agent may wake because:

- One of its tripwires fired.
- It is due for its 30-minute review.
- Another agent asks it a question or challenges its view.
- Opus or the desk lead assigns it a task.
- A scheduled event or a position-related change needs its attention.

### Tripwires

Agents propose relevant watches based on their analysis and mandates. Python evaluates approved, executable conditions between agent calls and wakes the relevant agent when a condition fires. A trigger does not automatically require a full-desk round or an Opus decision.

For a watch to be executable, the design needs to define at least its owner, feature and condition, threshold or referenced level, source and required freshness, expiry, and action on firing. Python should validate that it can evaluate the watch. Cooldowns, rearming and persistence are needed to avoid repeated calls on noisy movements and to survive restarts. Critical position or risk events should not be silently dropped by a generic call cap; ordinary events can be grouped or deferred.

Tripwires are not a complete substitute for review: an agent might not have anticipated the relevant change when it set its watches.

### The 30-minute heartbeat

The heartbeat is a **quick review by each specialist if it has not reviewed its data for 30 minutes**. The clock runs from the agent's last completed review, whether it was prompted by a tripwire, a question, a task or the previous heartbeat. This is a real agent call, not merely a Python health check.

For that review, the agent receives fresh relevant data, changes since its last review, its current view and watches, and any waiting messages. It checks whether its interpretation still holds, whether something unexpected has emerged, whether to revise its watches, whether another agent should be involved, and whether anything warrants Opus's attention. On a quiet market the response can be brief.

Python's feed, data-freshness and process-health checks are separate and continue independently. Tripwires can wake agents at any time; they do not wait for the heartbeat. Mechanical exit and risk checks also remain independent.

Whether Opus should receive a compulsory review at a longer maximum interval on a quiet day remains open. The specialist heartbeat does not by itself require a full mesh discussion or an Opus call.

## Analysis and discussion are both part of the job

An agent first interprets its own data, but it can also initiate a conversation. **An agent can ask Python to wake another agent** with a question or challenge; the desk lead need not approve every exchange. Python delivers the question, the relevant claim and context, and the recipient's own fresh data. Replies return to the requesting agent and are recorded on the board.

For example, a price agent reviewing a breakout can ask breadth whether participation confirms it. Breadth reviews its data and may support or challenge the claim. Price can then revise its view or explain the disagreement. This exchange could start after either a tripwire or a heartbeat review.

The lead tracks discussions and unresolved questions, helps coordinate follow-up and makes disagreements discoverable to Opus. Discussions need time and exchange limits to avoid loops; reaching a limit should preserve an unresolved disagreement, not manufacture consensus. A materially new event can start another discussion.

## Data delivery needs its own design

The quality of each agent's output depends on the data and context it receives. The original design describes packet sections but does not yet establish that each agent has enough information to perform its job, understand change, and participate in discussions. This should be designed role by role before finalizing the mesh protocol.

### 1. Python's market picture

Python collects and computes the market data. Each input and derived feature needs an appropriate source, timestamp and freshness policy. Agents need enough history to interpret change, not only a current value. For example, a chain review may need current and previous readings and changes in OI at relevant strikes; a price review may need recent candle structure as well as the latest price.

Define refresh cadences separately for live prices, completed candles, chain and OI, breadth, volatility and events. A missing or stale input must be visible as such, rather than being treated as evidence that nothing changed. Record the snapshot and values at the time of a claim or trigger; if a later reader also sees current values, label them separately so an old claim is not mistaken for one made on current data.

### 2. Each specialist's working packet

Each role needs domain-specific data and enough shared context to interpret it and talk to the others. The following is a starting point for review, not a final schema:

| Agent | Core data to assess | Additional context to consider |
| --- | --- | --- |
| Price and futures | Recent candles, trend, VWAP, opening range, futures price and OI | Relevant plan levels, spot, time, compact breadth and chain context |
| Options chain | Strike-level OI and changes, walls, PCR, relevant option prices | Spot and recent movement, expiry, relevant plan levels |
| Volatility | VIX, IV, realised volatility, skew and their changes | Expected move, expiry and upcoming events |
| Breadth | Weighted participation, major contributors, banks versus the rest, changes over time | Index direction and relevant price levels |
| Event and risk | Scheduled events, expiry and timing | Current volatility, positions and trading window |

Each agent also needs its previous view and live watches, the reason it was awakened, and any question it is being asked. For each role, specify the questions it is expected to answer and verify that the actual fields and history can answer them. Some information in this table may need new calculations or data sources; it should not be assumed to exist today.

The current system limits specialists' access to the morning plan to help preserve independent reads. The revised design should balance that independence with enough context to answer targeted questions. For example, an agent could form its initial view before seeing another agent's claim it is asked to challenge.

### 3. Opus's desk view

The previously suggested fixed “Python-assembled decision packet” is **not settled**. First decide what Opus needs to see and how it should navigate the desk's thinking. Python will need to store and deliver information reliably, but the form and default presentation remain design questions.

Opus needs access to the latest market picture and candidates, each specialist's current read and review time, changes since Opus last looked, relevant discussion and dissent, its day plan and open-position theses, and missing, stale or unresolved information. The desk lead can offer a concise briefing and navigation aid, but Opus must be able to inspect specialist reads and the exchanges behind it.

One possible default is a concise current read from every specialist plus more detail on the relevant discussion. Another is to begin with the lead's briefing and let Opus request individual reads and threads. Decide this with the user before defining a rigid packet.

## Repo implications to investigate

- `scripts/run_desk.py` currently schedules 15-minute cycles from 09:30 through 14:30 inclusive. The opening mesh, tripwires and specialist heartbeats are not built.
- `desk/agents/desk.py` currently calls the specialists in parallel and gives their views directly to the trader. Its validation is a useful starting point, but board messages and executable watches need their own contracts.
- `desk/snapshot.py` builds many analytical features from fetched candles, the REST option chain and constituent data during a full cycle. Event-driven monitoring requires an explicit refresh and freshness design; checking a condition every minute does not make its input fresh every minute.
- The proposed opening reviews need a partial-opening packet. The current snapshot expects today's candles and calculates a 15-minute opening range, which is not complete before 09:30.
- `desk/runner.py` already keeps mechanical exits independent of model decisions. Preserve that path. Its trend-based exit uses the last decision-cycle trend, which may become older with less frequent full cycles and needs attention.
- The interactive handoff has a default five-minute deadline and the head-trader command is polled via `/loop 1m`. Off-cycle decisions therefore have latency; freshness and candidate validity need consideration again before execution.

## Suggested next steps and open decisions

1. Agree on the roles and authority boundaries, including whether position review needs its own agent.
2. Map each agent's questions to available data, required history, refresh cadence and missing fields.
3. Design Opus's desk view and decide what is visible by default versus on request.
4. Define watch and message contracts, agent wakeups, discussion limits and heartbeat behavior, including failures and restarts.
5. Set the opening schedule and decide whether Opus has a maximum interval between reviews on a quiet day.
6. Replay the proposed scheduling and watches in shadow mode against saved data, comparing event coverage, data freshness, latency and calls with the current schedule before relying on it in a paper session.

This review proposes a direction to test; it does not establish that the new scheduling will improve trading outcomes.
