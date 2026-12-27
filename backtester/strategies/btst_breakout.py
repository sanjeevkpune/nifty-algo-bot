# Note the ~0.36%-of-spot premium at 09:25, buy at 1.3x from 11:00, 50% stop, sell next morning.
# strike: ("atm", n strikes out of the money) | ("premium", rupees) | ("premium_pct", % of spot)
# leg options: sl, target, trail (fractions of price), trigger (multiple of the noted price)
STRATEGY = dict(
    kind="options", index="NIFTY", capital=100_000,
    ref_time="09:25", entry="11:00", exit="09:20", exit_next_day=True, min_dte=1,
    legs=[
        dict(side="buy", right="CE", strike=("premium_pct", 0.36), lots=1, trigger=1.3, sl=0.5),
        dict(side="buy", right="PE", strike=("premium_pct", 0.36), lots=1, trigger=1.3, sl=0.5),
    ],
)
