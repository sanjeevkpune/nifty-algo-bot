"""Charges, metrics and the HTML report shared by both engines."""
import datetime as dt
import html
import os

import pandas as pd


def option_charges(buy, sell, qty, date, index):
    """One round trip (2 orders). buy/sell = premium paid/received per unit. Today's rates."""
    bt, st = buy * qty, sell * qty
    rate = 0.0003553
    if index == "SENSEX":
        rate = 0.000325 if date < dt.date(2027, 1, 1) else 0.000355
    brok, txn, sebi = 40.0, (bt + st) * rate, (bt + st) * 1e-6
    return brok + txn + sebi + 0.18 * (brok + txn + sebi) + st * 0.0015 + bt * 0.00003


def delivery_charges(buy, sell, qty, dp=True):
    """One round trip of cash-delivery equity at AngelOne."""
    bt, st = buy * qty, sell * qty
    brok = sum(max(5.0, min(20.0, v * 0.001)) for v in (bt, st))
    txn, sebi = (bt + st) * 0.0000307, (bt + st) * 1e-6
    return (brok + txn + sebi + 0.18 * (brok + txn + sebi) + (bt + st) * 0.001
            + bt * 0.00015 + (23.6 if dp else 0))


def stats(daily, trades, capital):
    """daily = rupee P&L per trading day (date index); trades = frame with a 'net' column."""
    eq = capital + daily.cumsum()
    peak = eq.cummax().clip(lower=capital)
    dd = eq - peak
    years = max((daily.index[-1] - daily.index[0]).days / 365.25, 1 / 365.25)
    last = eq.iloc[-1]
    net = trades["net"]
    wins, losses = net[net > 0], net[net <= 0]
    under, longest, start = dd < 0, 0, None
    for d, u in under.items():
        start = (start or d) if u else None
        if start:
            longest = max(longest, (d - start).days)
    return {
        "Net profit": f"Rs {last - capital:,.0f}",
        "Per year": f"{((last / capital) ** (1 / years) - 1) * 100:.1f}% compounded" if last > 0 else "capital lost",
        "Worst fall from peak": f"Rs {dd.min():,.0f} ({(dd / peak).min() * 100:.1f}%)",
        "Longest time below peak": f"{longest} days",
        "Trades": f"{len(net):,}",
        "Win rate": f"{len(wins) / len(net) * 100:.1f}%",
        "Average win / loss": f"Rs {wins.mean() if len(wins) else 0:,.0f} / Rs {losses.mean() if len(losses) else 0:,.0f}",
        "Profit factor": f"{wins.sum() / -losses.sum():.2f}" if losses.sum() < 0 else "no losses",
        "Share of profit from top 10 trades": f"{net.nlargest(10).sum() / net.sum() * 100:.0f}%" if net.sum() > 0 else "-",
    }


def _chart(s, title, colour):
    w, h = 900, 220
    lo, hi = float(s.min()), float(s.max())
    span = (hi - lo) or 1
    pts = " ".join(f"{i * w / max(len(s) - 1, 1):.1f},{h - (v - lo) / span * h:.1f}" for i, v in enumerate(s))
    return (f"<h2>{title}</h2><p class=m>Rs {lo:,.0f} to Rs {hi:,.0f} | {s.index[0]} to {s.index[-1]}</p>"
            f"<svg viewBox='0 0 {w} {h}' preserveAspectRatio='none'><polyline fill='none' stroke='{colour}' "
            f"stroke-width='1.5' points='{pts}'/></svg>")


def _table(df):
    return "<div class=s>" + df.to_html(border=0, na_rep="", float_format=lambda v: f"{v:,.0f}") + "</div>"


def report(name, runs, daily, trades, capital, out_dir, split=None, notes=()):
    """runs = {slippage label: (daily, trades)} for the sensitivity table; daily/trades = main run."""
    os.makedirs(out_dir, exist_ok=True)
    trades.to_csv(os.path.join(out_dir, f"{name}_trades.csv"), index=False)
    cols = {"All": stats(daily, trades, capital)}
    if split:
        d = dt.date.fromisoformat(split)
        for label, md, mt in (("Before " + split, daily.index < d, trades["exit_date"] < d),
                              ("From " + split, daily.index >= d, trades["exit_date"] >= d)):
            if md.any() and mt.any():
                cols[label] = stats(daily[md], trades[mt], capital)
    m = pd.Series(daily.values, index=pd.to_datetime(daily.index))
    monthly = m.groupby([m.index.year, m.index.month]).sum().unstack()
    monthly.columns = [dt.date(2000, c, 1).strftime("%b") for c in monthly.columns]
    monthly["Year"] = monthly.sum(axis=1)
    eq = capital + daily.cumsum()
    body = [f"<h1>{html.escape(name)}</h1><p class=m>Capital Rs {capital:,.0f}. Net of charges and slippage.</p>",
            _table(pd.DataFrame(cols)),
            _chart(eq, "Equity", "#1f6feb"),
            _chart(eq - eq.cummax().clip(lower=capital), "Fall from peak", "#cf222e"),
            "<h2>Month by month (Rs)</h2>", _table(monthly),
            "<h2>Slippage sensitivity</h2>",
            _table(pd.DataFrame({k: stats(d, t, capital) for k, (d, t) in runs.items()})),
            "<h2>Exit reasons</h2>", _table(trades.groupby("reason")["net"].agg(["count", "sum", "mean"]))]
    body += [f"<p class=m>{html.escape(n)}</p>" for n in notes]
    path = os.path.join(out_dir, f"{name}.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                f"<title>{html.escape(name)}</title><style>body{{font:14px system-ui;max-width:960px;margin:auto;"
                "padding:16px}table{border-collapse:collapse}td,th{border:1px solid #ddd;padding:4px 8px;"
                "text-align:right}.s{overflow-x:auto}.m{color:#666}svg{width:100%;height:220px;"
                "background:#fafafa}</style>" + "".join(body))
    return path, cols["All"]
