# Sell the at-the-money straddle at 09:20, 50% stop on each leg, close at 15:15.
STRATEGY = dict(
    kind="options", index="NIFTY", capital=250_000,
    entry="09:20", exit="15:15",
    all_legs=True,                    # trade only if every leg has a strike
    # day_sl=5000, day_target=8000,   # rupees, across all legs
    # weekdays=[0, 1],                # 0 = Monday
    # min_dte=0, max_dte=1,           # days to expiry
    legs=[
        dict(side="sell", right="CE", strike=("atm", 0), lots=1, sl=0.5),
        dict(side="sell", right="PE", strike=("atm", 0), lots=1, sl=0.5),
    ],
)
