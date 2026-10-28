# Nifty agent desk: mesh design

Proposed design, 28 Oct 2026. Not built yet. Live version with comments: https://claude.ai/artifact/6f1eZBzoQA69CuKjpfcEk6

The desk becomes a team that meets on a shared board. Opus is head trader: it sets the day view and tells each agent what to track. The DeepSeek specialists post findings to the board, reply to each other, and debate, supporting or challenging each claim. A DeepSeek desk lead runs the discussion and decides with the team what is worth taking to Opus. Every agent keeps a small notebook of its own, and the board keeps the team's shared memory. Python stores both and hands each agent exactly what it needs on every call, so the desk remembers all day while each call stays about the same size at 14:30 as at 09:30. Agents write ids instead of retyping numbers, and Python turns those ids back into values for whoever reads them. That keeps messages short without losing any meaning.

## How agent teams remember when every call starts blank

Every API call to any model, DeepSeek or Opus, starts blank. A model remembers nothing between calls. What it knows on a call is exactly what is in that call's prompt.

The "agents did this and that" systems in the news get continuity the same way: an orchestrator program keeps the state and writes it back into every prompt. Three things do the work:

1. **A shared board.** One place where every message goes, like a desk chat. When agent A "talks to" agent B, A's reply contains a message addressed to B; the orchestrator stores it and puts it in B's next prompt. To B it reads exactly like being spoken to.
2. **Each agent's own notes.** The agent ends each turn by updating its notebook (current view, what it is tracking, what it believes and why). The orchestrator saves it and gives it back next call, so the agent picks up where it left off.
3. **Summaries, not transcripts.** Simple systems replay the whole chat history every call, which gets slower and more expensive all day until it overflows. Good ones keep recent messages word for word and compress older ones into short summaries the agents themselves write.

For us the orchestrator is the Python desk (`scripts.run_desk`). It already does this for Opus (the morning brief and TRADER_STATE). The design below extends the same idea to every agent and to the conversation between them.

One more help: DeepSeek's API caches repeated prompt prefixes and charges less for them. If every call starts with the same fixed text (rules, role, glossary), that part is cheap on repeat. To confirm: whether the OpenCode gateway passes this through.

## The team

Opus calls the shots; everyone else exists to make its calls easier and better. Five specialists stay, the devil's advocate stays, and three DeepSeek roles are added so the desk can organise itself.

| Seat | Model | Owns | Works with |
| --- | --- | --- | --- |
| Head trader | Opus | The day view, every trade and exit decision, and what each agent should track | Everyone; reads the desk lead's note each round |
| Desk lead (new) | DeepSeek | Runs the discussion: keeps threads moving, closes settled ones, decides with the team what goes to Opus, keeps dissent visible | All agents; the only one who writes the desk note |
| Price and futures | DeepSeek | Trend, VWAP, opening range, futures build-up | Breadth (does participation confirm?), chain (are walls holding?) |
| Options chain | DeepSeek | OI walls and shifts, PCR, max pain, expected move | Price, vol |
| Volatility | DeepSeek | VIX, IV percentile, IV vs realised, skew, squeeze | Chain, event, strategist (buy or sell premium) |
| Breadth | DeepSeek | Weighted advance/decline, heavyweights, banks vs rest | Price |
| Event and risk | DeepSeek | Scheduled events, expiry timing, size guidance | Vol, strategist |
| Strategist (new) | DeepSeek | Connects the parts to Opus's plan: maps the desk's read onto DAY_PLAN scenarios and the CANDIDATES table, proposes ideas and the setup that should trigger them | Everyone; feeds the desk lead |
| Position keeper (new) | DeepSeek | Every open position: is its thesis still alive, is its invalidation close | Whichever specialist the trade depends on |
| Devil's advocate | DeepSeek | Attacks the leading idea before it reaches Opus, and the trade Opus is leaning to | Strategist, desk lead |

All agents also get a shared desk tape (spot, regime, key levels, time), so they can follow each other's points, not just their own data. The strategist and the devil can only point at candidates Python generated; nobody invents strikes, lots or prices.

## How agents talk

Every message is a small structured envelope with a real sentence of reasoning inside. The structure carries what can be typed (who, to whom, what kind, about what, how sure), so the words only have to carry the argument.

```json
{"id":"m41","t":"10:15","f":"chain","to":"price","k":"CHALLENGE","re":"m38",
 "refs":["OC.CALL_WALLS.CALL_WALL_1","OC.PCR_OI_CHANGE"],"c":"MED",
 "say":"Your breakout case needs CALL_WALL_1 to give way, but call OI is still being added there and PCR_OI_CHANGE is falling. Writers are leaning on it, not covering."}
```

| Kind (`k`) | Used for |
| --- | --- |
| OBS | Something I see in my data that others should know |
| CLAIM | A view I'm putting forward, with the refs behind it |
| SUPPORT / CHALLENGE | Agree or disagree with a specific message (`re`) |
| ASK / ANSWER | A question to a specific agent, and its reply |
| IDEA | Strategist: a candidate id, the scenario it fits, the trigger |
| ESCALATE | Desk lead: this goes to Opus now |
| ORDER / DECISION | From Opus only |

What keeps it short without losing quality:

- **Ids, not numbers.** Agents cite `OC.CALL_WALLS.CALL_WALL_1`, not the strike. When Python shows the message to another agent or to Opus, it prints the current value next to each ref. The reader sees the number, the writer never typed it, and the no-invented-numbers rule holds for free.
- **Threads.** `re` links a reply to the message it answers, so nobody repeats context. A thread is one topic ("is CALL_WALL_1 holding?") with a status: OPEN, SETTLED or ESCALATED.
- **Room to argue.** `say` gets up to about 400 characters, enough for a real point and its reason. The cap stops padding, not thinking. The structured fields take load off the words; the reasoning is not squeezed.
- **Validated like today.** Unknown refs, unknown candidate ids or invented numbers get the message bounced back to its author once, then dropped.

## Memory: each agent and the desk

All memory lives in files Python owns. Nothing depends on a model remembering, so a restart or a crashed call loses nothing. The trick to keeping it bounded is fixed slots plus compaction: every layer has a size limit, and when a layer fills up, older detail is folded into a summary.

**What one agent sees on every call**, in this order (fixed text first so it caches):

| Layer | Contents | Changes | Bound |
| --- | --- | --- | --- |
| Charter | Desk rules, its role, message format, feature-id glossary | Never during the day | Fixed |
| Mandate | Opus's day view and this agent's current instructions from Opus | When Opus changes them | One short block |
| Notebook | Its own stance, up to 3 live hypotheses (each with what would kill it), up to 3 things it is watching | It edits it every turn | Fixed slots |
| Desk so far | The desk lead's running summary of the day | Rewritten every round | One paragraph |
| Inbox | Open threads it is part of: last few messages in full, older ones as the thread summary | Every turn | Last 6 messages |
| Data | Its packet sections, plus what changed since its last turn | Every turn | As today |

**What the desk keeps:**

- **Board log**, `data/desk/board/<date>.jsonl`: every message, order and decision, append-only. The full record for audit and replay. Never sent to a model whole.
- **Thread table**: each open thread's topic, members, status and a one-line state ("chain and price split on CALL_WALL_1; vol neutral"). The desk lead updates it.
- **Desk so far**: the desk lead rewrites one paragraph each round from the last version plus this round's settled threads. That is how 09:30 is still known at 14:30 without replaying it.
- **Opus's TRADER_STATE and DAY_PLAN**, as the morning-brief work built them, plus the orders it has given.
- **End of day**: the desk lead writes a short day story, which tomorrow's morning brief reads alongside the 3 to 4 days it already covers.

So context per call is roughly charter + a few fixed blocks + data, and stays flat through the day. History grows only in the board log on disk.

## A day on the desk

**The open (no trades before 09:30, as today).**

1. 08:45: the morning brief gives Opus the last 3 to 4 days and writes DAY_PLAN.
2. 09:15 to 09:20: once the first candles are in, each specialist writes an opening report to the board: what it sees against the brief, and what it will watch today. The desk lead turns these into one opening note.
3. About 09:22: Opus reads the brief and the opening note and writes the day view, plus a mandate for each agent ("chain: tell me the moment PUT_WALL_1 loses OI"; "breadth: banks vs rest is the swing factor today").
4. 09:30: first full round, with the opening range complete.

**One decision round:**

```
Python (builds packet) -> Specialists (turn 1) -> Desk board -> Desk lead (desk note) -> Opus (decide, orders)
                                                    |   ^
                              messages to an agent  v   |  support, challenge
                                          Turn 2 (replies, ideas, devil)

Opus's orders become each agent's mandate in the next round.
```

Talk happens on the board between turn 1 and turn 2; only the desk lead's note goes to Opus, and Opus's orders steer the next round.

**Each round (every 15 minutes, 09:30 to 14:30).**

1. Python builds the packet and what changed since last round.
2. Turn 1, in parallel: each specialist and the position keeper reads its mandate, notebook and inbox, updates its notebook, and posts observations, claims and replies.
3. Turn 2, only for agents someone addressed: they answer, support or challenge. The strategist reads the board and posts ideas tied to candidate ids and scenarios. The desk lead can allow one more exchange when a thread is close to settling; then talk stops.
4. The devil attacks the leading idea.
5. The desk lead writes the desk note to Opus: what the desk agrees on, splits with both sides kept, ideas with who backs or opposes them, and anything escalated. Then it updates the thread table and "desk so far".
6. Opus decides, gives new orders, and updates the day view. The orders show up in each agent's mandate next turn.

**Between rounds.** Agents can leave watches in their notebook as conditions on packet values ("OC.PCR_OI below a value it was given"). Python checks them every minute. When one fires, it wakes that agent and the desk lead for a quick look. If the desk lead escalates, Python opens an extra Opus round, capped so it can't flood the head trader. This is how "agents spot something, discuss it and decide to share it" happens without waiting for the clock.

## How Opus runs the team

Opus manages by writing to the board, the same way the agents do, with orders only it can give. Each one lands in the named agent's mandate from the next turn.

| Order | Example | Effect |
| --- | --- | --- |
| Set mandate | breadth: "banks vs rest decides today; flag the first divergence" | Standing focus for the day, until replaced |
| Task | chain: "is PUT_WALL_1 still being added to?" | One question, answered next turn |
| Pair | price + chain: "settle the CALL_WALL_1 split" | Opens a thread both must answer before the desk note |
| Challenge | devil: target a candidate id or an open position | Points the devil at the trade Opus is actually considering |
| Pause / resume | event: pause on a day with no events | Saves calls; the agent still gets the desk tape |
| Reset | strategist: clear hypotheses | Wipes a notebook that has gone stale |
| Day view | "range day between the walls unless banks break out" | Rewrites the mandate header every agent sees |

Opus also sets the tone of each round: it can ask for more debate on a split it cares about, or tell the desk lead to cut talk short on a quiet day. In `/desk-round` these are a few extra flags on `scripts.trader decide`, checked like everything else.

## Cost, latency and guardrails

A round goes from 6 DeepSeek calls today to roughly 10 to 14, depending on how much the desk argues and whether positions are open. Each call stays about the size it is today because memory is fixed-size, and the repeated charter can be served from DeepSeek's prefix cache. Real token counts will be measured on a replay of saved rounds before this is turned on.

**Time.** The huddle runs in four sequential steps (turn 1, turn 2, devil, desk lead), each a set of parallel calls. It gets a hard budget, set in config, after which the desk lead writes its note with whatever has settled. Opus's 5-minute window starts after that. Turn 2 and the desk lead can run at a lower reasoning effort than turn 1 if latency is tight.

**Guardrails.**

- Every message goes through the same validator as today: known ids, known candidates, no numbers Python didn't supply.
- Caps per round: up to 3 messages per agent, up to 6 open threads, at most one extra exchange. Off-cycle Opus rounds are capped per hour.
- The desk lead summarises but can't hide dissent: any split still open goes into the desk note with both sides.
- No agent can trade. Opus still picks only from CANDIDATES, the risk gate still checks every entry, and live orders stay off.
- The board log records every message, so any round can be replayed and audited.

## Build phases

Built outside market hours, on top of the morning brief's day plan and trader state, with each phase replayed against saved rounds before a live paper session.

1. **Board and memory**: message format, board log, thread table, notebooks, "desk so far", id-to-value rendering. Existing analysts move onto it with turn 1 only.
2. **Talk**: turn 2, desk lead and desk note, devil on the leading idea, round budgets.
3. **Opus in charge**: orders and mandates, the opening workflow from 09:15, new flags in `/desk-round`.
4. **New seats and alerts**: strategist, position keeper, watches checked every minute with off-cycle rounds.

Phases 1 and 2 make one PR, since talk is useless without memory. Phases 3 and 4 follow, each as its own PR.

## Open questions

- Does this match the intended desk? Anything missing or wrong?
- Are the three new seats (desk lead, strategist, position keeper) right, or should any be added or merged?
- Should off-cycle Opus rounds be allowed, given Opus runs interactively with `/loop 1m`?
