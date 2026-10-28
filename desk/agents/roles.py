"""Who is on the desk and what each seat reads, in one place. Prompts are in
desk.agents.prompts and reply schemas in desk.agents.schemas, both keyed by these roles."""
from __future__ import annotations

# The four specialists the conductor wakes; an ENTER needs fresh reads from three of them.
SPECIALISTS = ("price", "chain", "vol", "breadth")
# Everyone who can be addressed on the board.
AGENTS = (*SPECIALISTS, "devil", "lead", "opus")

# Which packet sections each analyst sees. HIST_* (the day's series, desk.history) and DATA
# (input ages, desk.marketdata) come from the live desk; missing sections are left out.
SECTIONS = {
    "price": ["PX", "BR_SUMMARY", "REGIME", "THRESHOLDS", "PLAN_LEVELS", "HIST_PX", "DATA"],
    "chain": ["OC", "SPOT", "REGIME", "THRESHOLDS", "PLAN_LEVELS", "HIST_OC", "DATA"],
    "vol": ["VOL", "OC_EXPECTED", "EV", "REGIME", "THRESHOLDS", "HIST_VOL", "DATA"],
    "breadth": ["BR", "SPOT", "REGIME", "THRESHOLDS", "HIST_BR", "DATA"],
    "devil": ["PX", "OC", "VOL", "BR_SUMMARY", "EV", "REGIME", "THRESHOLDS", "TARGET", "DATA"],
}

# The view field that is each specialist's stance in its notebook and on the tape.
STANCE = {"price": "bias", "chain": "bias", "vol": "vol_view", "breadth": "confirms_trend"}

# Which specialist owns a feature, by its packet section (for a position's invalidation watch).
DOMAIN = {"PX": "price", "BR_SUMMARY": "price", "REGIME": "price", "OC": "chain", "OC_EXPECTED": "chain",
          "SPOT": "chain", "VOL": "vol", "EV": "vol", "BR": "breadth", "DATA": "price"}

# Regime labels and the specialists woken when one changes.
LABELS = {"REGIME.TREND": ("price", "chain"), "REGIME.POSITIONING": ("price", "chain"), "REGIME.VOL": ("vol",)}

# The market numbers the head trader and the desk lead see every time, by feature id: the levels
# a ticket is built around and the context it is judged in. The specialists read their whole
# sections and report on them; the raw dumps (per-stock weights, input ages, the day's series)
# stay with them and with `scripts.trader show market`.
TAPE = ("EV.TIME", "PX.SPOT", "PX.FUT", "PX.VWAP", "PX.OR_HIGH", "PX.OR_LOW", "PX.OR_BREAK", "PX.OR_COMPLETE",
        "PX.PREV_HIGH", "PX.PREV_LOW", "PX.PREV_CLOSE", "PX.CPR_PIVOT", "PX.CPR_BC", "PX.CPR_TC",
        "PX.EMA9_5M", "PX.EMA21_5M", "PX.ADX_15M", "PX.FUT_BUILDUP", "PX.FUT_OI_CHG_PCT",
        "OC.EXPIRY", "OC.ATM_STRIKE", "OC.EXPECTED_MOVE", "OC.EXPECTED_UPPER", "OC.EXPECTED_LOWER",
        "OC.CALL_WALLS", "OC.PUT_WALLS", "OC.MAX_PAIN", "OC.MAX_PAIN_DIST_PCT", "OC.PCR_OI", "OC.PCR_OI_CHANGE",
        "OC.ATM_IV", "OC.SKEW_25D", "VOL.VIX", "VOL.VIX_CHG_PCT", "VOL.IV_PCTL_1Y", "VOL.RV_10D", "VOL.RV_20D",
        "VOL.VRP", "VOL.SQUEEZE", "BR_SUMMARY.PCT_ADVANCING", "BR_SUMMARY.PCT_ABOVE_VWAP",
        "BR_SUMMARY.WEIGHTED_CONTRIBUTION_PTS", "EV.IS_EXPIRY_DAY", "EV.HOURS_TO_EXPIRY", "EV.EVENTS_TODAY")
