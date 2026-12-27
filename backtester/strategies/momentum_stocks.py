# Buy a 100-day closing high while the index is above its 50-day average; 10% stop, 30% target.
# entry/exit/rank get P: open, high, low, close, volume frames (date x symbol) and P["index"].


def entry(P):
    c = P["close"]
    up = P["index"] > P["index"].rolling(50).mean()
    return (c >= c.rolling(100).max()).mul(up, axis=0).astype(bool)


STRATEGY = dict(
    kind="stocks", capital=1_000_000, max_positions=15,
    entry=entry,
    exit=lambda P: P["close"] < P["close"].rolling(50).mean(),
    rank=lambda P: P["close"] / P["close"].shift(63),      # strongest 3-month return first
    stop=0.10, target=0.30,
)
