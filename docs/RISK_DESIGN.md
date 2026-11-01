# Risk and position management: design

Agreed with Sidhant on 29 Oct 2026. It replaces the risk layer built for the old grid, which
sized and filtered every trade as if it were held to expiry, and which nobody managed once it
was on.

## The idea in one line

The desk decides where a trade is wrong and where it takes money; Python turns that into
rupees and enforces it; agents watch the trade while it is open.

## The Trade Card

Every trade has one card, shared on the mesh (its idea's thread) and shown to every seat.

Before entry, the plan:

| Field | Meaning |
|---|---|
| thesis | the idea's thesis (BREAKOUT_UP, ...) |
| stop | the spot level where the thesis is wrong (below it for BULL, above it for BEAR; both sides for NEUTRAL; none for LONG_VOL, which relies on the time limit and the backstop) |
| T1 | the first target: half the lots are booked there and the stop moves to breakeven |
| T2 | the stretch target: the rest is closed there, or trailed until then |
| time limit | minutes the trade gets to work; not in profit by then, it is closed |
| lots | 1, 2 or 3, by conviction |

Directional trades (BULL, BEAR) carry their targets as spot levels; the others as rupee P&L.
Python prices every level into rupees with the pricer below.

After entry, the live state: P&L, peak P&L, giveback from the peak, distance to the stop and
to each target, time decay per hour, minutes left in the time limit and to the flat, and the
thesis health (GREEN, AMBER, RED).

## Sizing: three sizes

| Conviction | Lots |
|---|---|
| normal | 1 |
| decent | 2 |
| very confident | 3 |

**Each lot may lose at most Rs 3,000 at the stop** (charges and slippage included). The check
is per lot, so it holds at any size. A trade whose stop costs more must use a closer level that
still makes sense, or it is not taken. This replaces FULL / HALF everywhere.

Why Rs 3,000: on 29 Oct (Nifty 22,700-22,950, VIX about 16, lot 65) a normal move was about 45
points in 15 minutes and 60 in 30 minutes, so a sensible thesis stop is 50-90 points away.
Losing at such a stop costs about Rs 2,400-3,300 a lot for a bought ATM option, Rs 1,000-1,500
for a debit spread and Rs 800-1,200 for a credit spread.

## Hard limits (Python, no agent can change them)

| Limit | Value |
|---|---|
| Daily stop | Rs 20,000 (10%): today's realised loss plus every open trade's loss at its stop plus the new one's must fit |
| Expiry worst case per trade | Rs 36,000 (18%): the catastrophe cap if a stop cannot be executed; 3 ATM lots cost about Rs 34,000 |
| Capital in use | Rs 1,20,000 (60%): premiums paid plus margin blocked (a hedged spread blocks about Rs 31,000-34,000 a lot) |
| Losing streak | after 2 losing trades in a row, 1 lot until a winner |
| Profit lock | once the day is +Rs 10,000, stop trading if it falls back to +Rs 5,000 |
| Always | no naked short options, fresh data, entry window 09:30-14:30 (13:30 on expiry day), flat at 15:15 |

Removed: reward:risk at expiry of at least 1.5, the condor credit rule, the 30% POP floor and
sizing on the expiry worst case. In their place the card reports **the win rate the trade
needs**: loss at the stop / (loss at the stop + gain at T1), which the desk weighs against its
own conviction.

## Python: the risk engine

1. **Pricer.** The value of a position at any spot level, some minutes ahead, at the legs' IVs
   (Black-76), crossing half the spread to close. Every level becomes rupees.
2. **Plan checks before entry.**
   - Is there a stop level?
   - Is it beyond the noise (at least the normal 15-minute move)?
   - Does a lot lose at most Rs 3,000 at it?
   - The win rate needed.
   - Does it fit the daily stop, the expiry cap and the capital in use?
3. **Monitor**, every 10 seconds: the live state above, and an event when something matters
   (near the stop or a target, giveback from the peak, the time limit, a thesis condition
   failing, a specialist changing stance on the trade).
4. **Executor**, at once and without an agent:
   - the stop, and a backstop (a loss of 1.5 times the planned loss at the stop, for a fast
     market or an IV collapse);
   - T1: book half (with 2 or more lots) and move the stop to breakeven;
   - the rest trails: closed when it gives back 40% of its peak profit since T1, or at T2;
   - the time limit;
   - the idea's target conditions (held 2 minutes) count as T1 when the trade is in profit;
     otherwise (T1 done, or not in profit) the trade manager is woken (POSITIONS TARGET_HELD);
   - the daily stop, the profit lock and 15:15.

## Agents

Both sit in the head trader's office and use the mesh like every other seat: the tape, their
notebook, MY_RECORD, watches, threads, feature ids and copied numbers only.

**Risk Officer** (before entry, built). When an idea is first built (and when one arms without
a card, or before a request) it reads the idea, the desk's reads and the idea's LEVELS (every
price level around spot: points away, in normal moves, and the P&L a lot there), and writes
the Trade Card: GO or NO_GO, which level is the stop, T1 and T2 (a level it leaves out keeps
Python's draft), the time limit and the lots it recommends. It runs in its own lane, like the
strategist. An idea is enterable only with its GO and a card that passes Python's checks. It posts the card on the idea's thread, where the
specialists support or challenge it. With no sensible card, no trade, and the reason is one
the desk can argue with.

**Trade Manager** (while a trade is open, built). It wakes on Python's position events
(POSITIONS: a new trade, T1 reached, half its peak profit given back, near its stop, its time
limit running out without a profit, a trend label change, 30 minutes to the flat), every 15
minutes while a trade is open, and on questions to it. It reads the card's live state and the
desk, asks the specialists whether the thesis is alive, and **recommends** (at most 2 a call):
TIGHTEN the stop to a level, BOOK some lots, EXIT, or RAISE_TARGET. Each recommendation goes to
the head trader at once, as a position event. It does not act on its own; Python's automatic
exits fire regardless.

**Head trader.** Enters an idea at 1, 2 or 3 lots from its Trade Card, approves the Trade
Manager's recommendations it agrees with (`approve`; the rest shown are rejected, and one not
decided within 15 minutes lapses), and can always order an exit. Python carries out an approved
recommendation only if it reduces risk: a stop moves only toward spot and never past it, a
target only further in the trade's favour, a booking is part of the lots.

## Build order

1. Python risk engine: the Trade Card, the pricer and its checks, 1/2/3-lot sizing in place
   of FULL / HALF, the new limits, and an exit engine with partial booking and trailing (the
   paper broker; also the shadow book, removed 2 Nov 2026). Until step 2, Python drafts each card from the idea
   (its invalidation and target where they are spot levels, else levels from the normal move).
2. Risk Officer.
3. Trade Manager, with the head trader's approve / reject.
4. Book view (built): the direction and exposure of all open trades together (EXPOSURE in
   RISK and BOOK: net long or short, rupees per Nifty point, decay per hour, the trades' P&L if
   spot moves a normal 30 minutes or to the flat either way). No new limit: the desk weighs a
   new trade leaning the same way as the book; the total loss at all stops is the daily stop's.
