# Nifty Agentic Desk: speed and workflow, discussion notes

Author: Sidhant. Written 31 Oct 2026 from handwritten notes, then checked against the repo and the
30 Oct live paper run. Purpose: a brief to discuss with the AI agent before anything is built.

**What this file is.** A dump of my overnight thoughts and ideas, not an exhaustive list. Other ideas
will come up, and some of these may not survive discussion.

**How I want to work.**

- One step at a time. Small gains first. No overhaul of the repo.
- Go slowly: make a small change, watch live performance over the coming days, then decide the next step.
- **The goal is speed.** Token cost and token consumption are not an issue: the whole of 30 Oct ran
  well within budget. Tokens appear below only as a rough proxy for how long a call takes.

How to read this file:

- **My notes** are what I wrote, tidied but not changed in meaning.
- **From the repo / 30 Oct run** are facts pulled from the code and logs, so we argue from evidence.
- **Questions to discuss** are the decisions I want the agent to challenge or answer.
- Nothing here is approved for build. Per the desk rules, propose first and wait for my OK.

---

## 1. The problem

**My notes.** Decisions arrive about 2 to 4 minutes behind the market. Some lag is unavoidable because
AI agents need time to respond, but I want the desk to run as a well-oiled machine anyway.

**From the repo / 30 Oct run.** The lag matches the logs. Round of 10:44 as an example:

| Time | Step |
| --- | --- |
| 10:44:54 | Watches fire (`w62`, `w73`), the round starts |
| 10:45:30 to 10:47:04 | Price, Chain, Strategist, Breadth reply (specialists and strategist run partly in series) |
| 10:46:34 to 10:47:40 | Desk lead writes its report (three passes in this round) |
| 10:47:54 | Head trader decides: NO_TRADE |

That is about 3 minutes from trigger to decision. The slow seats are the ones that think longest.
Average tokens per call across the three 30 Oct logs (`data/logs/paper-20261030-*.log`), shown as a
proxy for time, not for cost:

| Seat (schema) | Calls | Avg prompt | Avg completion | Avg reasoning |
| --- | --- | --- | --- | --- |
| Desk lead (`LeadReport`) | 70 | 6492 | 5992 | 5128 |
| Strategist (`StrategistReply`) | 55 | 14077 | 5330 | 4404 |
| Risk officer (`RiskOfficerReply`) | 12 | 10928 | 7208 | 6214 |
| Trade manager (`ManagerReply`) | 11 | 10043 | 4871 | 3927 |
| Chain / Vol / Breadth / Price | 32 to 43 each | about 8000 | 2700 to 3850 | 1800 to 3000 |
| Head trader (`TraderDecision`) | 35 | 11025 | 1664 | 958 |

Most completion tokens are reasoning, not output. The lead alone averages roughly 5000 reasoning
tokens a call, and it runs 70 times a day. The head trader is the cheapest seat; the preparation is
the slow part.

---

## 2. Three ways to go faster

### A. Faster API (tokens per second): ruled out

**My notes.** Faster tokens per second would make agents, and so the work, faster. Our AI setup stays
on OpenCode, so this is not an option for us.

### B. Hand repetitive work from agents to Python

**My notes.**

- There are two kinds of workstream. **Python** is fast and deterministic but cannot think, reason or
  adapt to context. **LLM agents** are intelligent and capable but slow.
- Explore what more work can move from agents to Python to speed things up.
- **Guiding principle: it must not hurt the quality of the output.** So only move tasks that are
  repetitive, tasks the agents do today that are really logic, or tasks that can be built as code.
- Anything taken from agents and given to Python saves time in the decision loop.
- It does not need a massive overhaul. Start with some basic ones. As more day logs accumulate, we can
  automate more.

**From the repo / 30 Oct run.** Candidates visible in the data, to check, not to assume:

- The board had 920 messages on 30 Oct. 111 came from Python itself (`f: python`). Specialist `OBS`
  posts (breadth 30, chain 33, price 36, vol 28) often restate packet values. Question is how many add
  a judgment versus repeat what Python already knows.
- The desk lead posted 69 `BRIEF` messages and 24 `ESCALATE` in one day. Part of a lead report may be
  assemblable by Python (what changed since last round, which threads are open, which watches fired),
  leaving the lead only the judgment.
- Python already does the numbers, the risk gate, watches (checked every minute), idea pricing and
  validation. The question is what else sits inside agent calls that is really bookkeeping.

### C. Touch the agentic workflow itself

**My notes.** Changing the workflow affects speed and quality of output together, because for an
agentic workflow they work hand in hand. So this needs more care than B. Five areas:

1. **Data packet it receives.** The base of all its work.
2. **Prompt it receives.**
3. **Memory management.** How agents handle memory across the day and how it helps them.
4. **Orchestration.** The loop through which agents talk to each other, including the tripwires and
   the timeout and work between agents, to prevent an infinite agent loop.
5. **Communication.** The language and output schema agents use with each other, and with Python when
   machine-readable output is needed.

Areas 1 to 3 I only listed. Areas 4 and 5 are expanded below.

---

## 3. Orchestration (area 4): exploratory idea

**My notes.** Orchestration is one of the crucial aspects of the agentic mesh, because it decides who
works and talks, when and how. This section is completely exploratory.

### 3.1 Channels

Imagine a Slack or Teams for the agents, with proper channels for agents to speak to each other. These
are illustrative only; channels should follow the use case and structure of the desk:

- A channel where only the **specialised agents** talk and discuss.
- A channel where the **head trader's office** is in constant contact: head trader, desk lead,
  strategist.
- A **risk and position management** channel.

### 3.2 @tags

Since all my AI agents are essentially API calls, we can bypass a limit that applies to human traders:
they cannot be in more than one place. An `@agent` tag lets any agent be called into any channel.

### 3.3 Multiple copies of one agent (parallel work)

**My notes.** Right now one agent is one API call at a time. There is only one head trader, so it is
called once at a time. Instead, the same agent could be represented in several places at once through
parallel API calls, for example:

- Head Trader 1 is with the specialist agents.
- Head Trader 2 works alongside the head trader's office.

This allows parallel workstreams instead of a serial loop.

**The risk I flagged: version control.** Several bodies of the same agent can disagree about the world:

- HT_1 saw one thing, and a few minutes later HT_2 saw something else in its data packet.
- The output of one simultaneously working agent has a bearing on another, so important information
  gets missed.
- This can multiply across several agents.

So this must be managed very carefully if we do anything of the sort.

**From the repo / 30 Oct run.** Where the code stands today:

- The roles are in `desk/agents/roles.py` (price, chain, vol, breadth, strategist, risk, manager,
  devil, lead, opus). Every message goes onto one board (`data/desk/board/<date>.jsonl`) with an id,
  sender `f`, addressee `to` (null means the whole desk), kind `k` and reply link `re`.
- `to` already works like an @tag, but only for the agents named in the schema (`price, chain, vol,
  breadth, devil, lead, opus`), and only through `post` (max 2 per reply). There are no channels yet:
  one shared board.
- `docs/AGENT_MESH_DESIGN.md` describes the board, threads, notebooks and a turn-1 / turn-2 round.
- The `DESK` block each agent sees is built per call from the board (`desk/agents/mesh.py`,
  `Mesh.lens`), keyed to a snapshot id (`snap`, for example `S1100`). That snapshot id is the natural
  tool for the version problem: every parallel call could be stamped with the snapshot it read, and a
  reply could be rejected or flagged if the world has moved on.
- Not yet checked: how much of the 3-minute chain is serial that need not be.

### 3.4 Open design points for orchestration

- Which channels earn their place, and who is in them.
- Which agents benefit from running as parallel copies, and which must stay singular (the head trader
  deciding a trade should probably stay singular).
- How to stamp each call with the data version it read, and what to do when two copies disagree.
- Timeouts and hop limits, so agent-to-agent talk cannot loop. Today the guard is turn limits and the
  `to`/`re` structure; the 30 Oct logs show 24 `ESCALATE` and 16 devil `CHALLENGE` messages, so a
  look at whether any threads ran long is worthwhile.

---

## 4. Communication (area 5): language and schema

**My notes.**

- Here I want to touch on the language and output schema agents use for agent-to-agent communication,
  and when needed for talking to Python through machine-readable output.
- Since agent-to-agent communication does not need natural language, we can optimise there.
- I also think there are safeguards already there to stop the models from hallucinating and
  inventing numbers.

**From the repo / 30 Oct run.**

- Output is already schema-bound (`desk/agents/schemas.py`): enums, feature-id `refs`, and a free-text
  `say` capped at 400 characters (the 30 Oct average was about 353). `rationale` is capped at 600.
- The no-invented-numbers safeguard is real: `desk/agents/validator.py` drops replies or posts
  containing numbers not in the packet, and the logs show it working (`kept, dropped: post 0: unknown
  message id ...`, `Head trader reply failed validation`).
- `AGENT_MESH_DESIGN.md` proposes ids instead of retyped numbers, with Python printing the current
  value next to each ref when another agent reads the message.
- A cost of free text is visible: the format failures in `docs/RUNNING_FIXES_LIVE_30OCT.md` item L6
  (head trader 11:07 and 14:29, lead 13:10, devil 13:36) are rejections for `string_too_long` and
  extra fields. A rejected head trader reply counts as NO_TRADE. A tighter machine-readable form
  for agent-to-agent traffic could remove this class of failure.
- Question for the agent: how much of agent-to-agent talk can become structured fields only (stance,
  refs, a reason code), keeping prose for the head trader's own thesis, where quality matters most?

---

## 5. Do the agents know they are a team?

**My notes.** Do the agents know they are part of this desk, and that they have fellow agents as
teammates?

**From the repo / 30 Oct run.**

- The shared `RULES` block in `desk/agents/prompts.py` opens "You are part of an intraday Nifty options
  desk". The `DESK` block gives each agent the TAPE (every other agent's stance), its INBOX and the
  lead's DESK_PLAN. So they see teammates' output, and can reply to them.
- Not obvious from the prompts: whether each agent is told who the teammates are, what each one owns
  and when to call them. `roles.py` holds that map in code, but it is not clear it reaches the prompt
  as a team description. Worth reading `prompts.py` with this question.

---

## 6. Constraints that stay fixed

- AI setup stays on OpenCode (no faster API).
- Python computes every number. Agents interpret. No agent output may contain a number Python did not
  supply (`CLAUDE.md`, `docs/RISK_DESIGN.md`).
- Quality of the output is the guiding principle for any speed change.
- No code, config or `.env` edits during a trading session.
- Propose first, wait for my OK before changing code, config or branches.
- Live orders need `mode: live`, `LIVE_TRADING_APPROVED=yes` and my explicit approval.

---

## 7. Questions to discuss with the agent

1. **Python handover (B).** From the 30 Oct board and logs, which specific agent tasks are repetitive
   or pure logic? Give me a ranked list with evidence (message counts, tokens, time) and the quality
   risk of moving each. Which are the 3 safest to start with?
2. **Lead time.** The desk lead averages about 5000 reasoning tokens over 70 calls, and its report sits
   late in the chain. How much of a lead report could Python assemble, leaving only the judgment to
   the lead?
3. **Serial versus parallel.** In a round like 10:44 to 10:47, which steps run in series that could
   run in parallel without changing what any agent sees?
4. **Parallel copies and versioning (3.3).** Is it worth it, and if so where? How would a snapshot
   stamp on each call, and a check at merge time, handle two copies reading different data?
5. **Channels (3.1).** Is one board plus `to` tags already enough, or do separate channels bring a
   real gain (less noise per agent prompt, so smaller and faster calls)?
6. **Hop limits.** What stops an agent loop today, and what extra guard would a multi-channel design
   need?
7. **Schema (4).** Which agent-to-agent traffic can become fully structured, and does that cut the
   validation failures (L6) as well as the time?
8. **Team awareness (5).** Should the shared prompt carry a short team charter (who owns what, who to
   @)? Would it change behaviour for the better?
9. **Measurement first.** What should we log each round (time per seat, tokens, rejections, dropped
   posts) so we can show a speed change did not lower decision quality? Compare against the 29 and 30
   Oct days.

## 8. Related files

- `docs/AGENT_MESH_DESIGN.md`, `docs/AGENT_MESH_DESIGN_REVIEW.md`: the mesh as designed.
- `docs/RUNNING_FIXES_LIVE_30OCT.md`: fixes L1 to L6 and questions Q1, Q2 from the first live run
  (L6 is the format-rejection issue above).
- `docs/TRADE_IDEAS_DESIGN.md`, `docs/RISK_DESIGN.md`, `docs/STRATEGY_PLAYBOOK.md`.
- `desk/agents/` (`conductor.py`, `mesh.py`, `prompts.py`, `schemas.py`, `validator.py`, `llm.py`).
- Data: `data/desk/board/2026-10-30.jsonl`, `data/logs/paper-20261030-*.log`.
