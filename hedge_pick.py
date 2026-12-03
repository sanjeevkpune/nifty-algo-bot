"""
hedge_pick.py  --  choose the protective (hedge) option for the option-selling bots, the same way the
Sunshine & Sunset bot does (sunshine_sunset/sns_paper.py, pick_hedge): the OTM strike NEAREST to the
short strike whose premium is HEDGE_MAX_PREMIUM (Rs 5) or less. If no scanned strike is that cheap, the
cheapest one that has a price is taken (and the note says so).

Used by adaptive_strangle_v2.py and lemonn_nifty_sideways_v4_angelone.py. No broker calls here: the bot
passes the candidate contracts (nearest first) and their prices, so this stays a pure, testable function.
"""
from typing import Dict, List, Optional, Tuple


def choose_hedge(cands: List[dict], prices: Dict[str, float], max_premium: float,
                 first_offset: int = 1) -> Tuple[Optional[dict], float, str]:
    """cands: contracts ordered nearest-to-the-short-strike first, each with a "token".
    prices: {token: ltp}. first_offset: how many strikes OTM the first candidate is (for the note).
    Returns (contract or None, its premium, note)."""
    priced = [(n, c, float(prices.get(str(c["token"])) or 0)) for n, c in enumerate(cands, first_offset)]
    priced = [x for x in priced if x[2] > 0]
    if not priced:
        return None, 0.0, f"no prices for the {len(cands)} strikes scanned"
    under = [x for x in priced if x[2] <= max_premium]
    if under:
        n, c, px = under[0]
        return c, px, f"{n} strikes away, ₹{px:.2f}"
    n, c, px = min(priced, key=lambda x: (x[2], -x[0]))
    return c, px, f"nothing at ₹{max_premium:g} or less in {len(cands)} strikes; took the cheapest ({n} away, ₹{px:.2f})"
