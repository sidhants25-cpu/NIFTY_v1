"""Who is on the desk and what each seat reads, in one place. Prompts are in
desk.agents.prompts and reply schemas in desk.agents.schemas, both keyed by these roles."""
from __future__ import annotations

# The four specialists the conductor wakes; an ENTER needs fresh reads from three of them.
SPECIALISTS = ("price", "chain", "vol", "breadth")
# The head trader's office: the desk lead (chief of staff), the strategist, who proposes trade
# ideas, the risk officer, who writes each idea's Trade Card, and the trade manager, who watches
# open trades and recommends to the head trader (docs/RISK_DESIGN.md).
STRATEGIST = "strategist"
RISK = "risk"
MANAGER = "manager"
# Everyone who can be addressed on the board.
AGENTS = (*SPECIALISTS, STRATEGIST, RISK, MANAGER, "devil", "lead", "opus")

# Which packet sections each analyst sees. HIST_* (the day's series, desk.history) and DATA
# (input ages, desk.marketdata) come from the live desk; missing sections are left out.
SECTIONS = {
    "price": ["PX", "BR_SUMMARY", "REGIME", "PLAN_LEVELS", "HIST_PX", "DATA"],
    "chain": ["OC", "SPOT", "REGIME", "PLAN_LEVELS", "HIST_OC", "DATA"],
    "vol": ["VOL", "OC_EXPECTED", "EV", "REGIME", "HIST_VOL", "DATA"],
    "breadth": ["BR", "SPOT", "REGIME", "HIST_BR", "DATA"],
    "devil": ["PX", "OC", "VOL", "BR_SUMMARY", "EV", "REGIME", "TOP_CANDIDATE", "DATA"],
    # Every domain's current features (anchors and conditions), not their history; plus DAY_CONTEXT,
    # the head trader's notes and IDEAS, which the conductor adds (desk.agents.conductor).
    "strategist": ["PLAN_LEVELS", "REGIME", "PX", "OC", "VOL", "BR_SUMMARY", "EV", "DATA", "MENU"],
    # The limits a card must fit (RISK, from the desk's book), the levels' sections; IDEAS with
    # each idea's priced LEVELS are added by the conductor.
    "risk": ["RISK", "PLAN_LEVELS", "REGIME", "PX", "OC", "VOL", "EV", "DATA"],
    # Open trades with their cards' live state (POSITIONS, from the desk), the limits, the market.
    "manager": ["POSITIONS", "RISK", "PLAN_LEVELS", "REGIME", "PX", "OC", "VOL", "BR_SUMMARY", "EV", "DATA"],
}

# The view field that is each specialist's stance in its notebook and on the tape.
STANCE = {"price": "bias", "chain": "bias", "vol": "vol_view", "breadth": "confirms_trend", "strategist": "bias",
          "risk": "appetite", "manager": "health"}

# Which specialist owns a feature, by its packet section (for a position's invalidation watch).
DOMAIN = {"PX": "price", "BR_SUMMARY": "price", "REGIME": "price", "OC": "chain", "OC_EXPECTED": "chain",
          "SPOT": "chain", "VOL": "vol", "EV": "vol", "BR": "breadth", "DATA": "price"}

# Regime labels and the specialists woken when one changes.
LABELS = {"REGIME.TREND": ("price", "chain"), "REGIME.POSITIONING": ("price", "chain"), "REGIME.VOL": ("vol",)}
