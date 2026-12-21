"""Backtest porównawczy wariantów ochrony A–H (Etap 4 audytu).

Dane NIEZALEŻNE od cyklu produkcyjnego: dzienne świece Binance BTCUSDT
i ETHUSDT z ~3 lat (cykl używa 1h/500 świec). Symulacja: wejście, gdy cena
powyżej SMA200; wyjście przy triggerze ochrony danego wariantu albo zejściu
pod SMA200; ponowne wejście po 7 dniach, gdy warunek trendu znów spełniony.
ŻADEN wariant nie jest z góry faworyzowany — wyniki jak wyjdą, tak raportujemy.

Użycie: python3 protection_backtest.py  -> reports/protection_backtest.{json,md}
"""
import json
import os
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import requests

import config
import protection

FEE = config.FEE_RATE


def fetch_daily(symbol, days=1095):
    rows = []
    end = None
    remaining = days
    while remaining > 0:
        limit = min(1000, remaining)
        params = {"symbol": symbol, "interval": "1d", "limit": limit}
        if end:
            params["endTime"] = end
        r = requests.get(f"{config.BINANCE_BASE}/api/v3/klines", params=params,
                         headers=config.HTTP_HEADERS, timeout=config.REQUEST_TIMEOUT)
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        rows = batch + rows
        end = batch[0][0] - 1
        remaining -= len(batch)
        if len(batch) < limit:
            break
    df = pd.DataFrame([{"open_time": int(k[0]) // 1000, "open": float(k[1]),
                        "high": float(k[2]), "low": float(k[3]),
                        "close": float(k[4]), "volume": float(k[5])} for k in rows])
    return df.drop_duplicates("open_time").sort_values("open_time").reset_index(drop=True)


def simulate(df, variant, initial=10000.0):
    d = df.copy()
    d["sma200"] = d["close"].rolling(200).mean()
    d["atr"] = (d["high"] - d["low"]).rolling(14).mean()
    d["vol30"] = d["close"].pct_change().rolling(30).std()
    cash, qty = initial, 0.0
    entry_equity = None
    peak_profit, threshold, active = 0.0, None, False
    cooldown_until = -1
    exits = 0
    equity_curve = []
    for i in range(200, len(d)):
        price = float(d["close"].iloc[i])
        equity = cash + qty * price
        equity_curve.append(equity)
        if qty > 0:
            profit = equity - entry_equity
            peak_profit = max(peak_profit, profit)
            base = entry_equity
            if peak_profit >= protection.MIN_PROFIT_ACTIVATION * base:
                active = True
            if active:
                ctx = {"atr_rel": float(d["atr"].iloc[i] or 0) / price,
                       "volatility": float(d["vol30"].iloc[i] or 0.01),
                       "crash_score": 20}
                ratio = protection._ratio(variant, ctx)
                new_thr = base + peak_profit * ratio
                threshold = new_thr if threshold is None else max(threshold, new_thr)
                if equity <= threshold or price < float(d["sma200"].iloc[i]):
                    cash = qty * price * (1 - FEE)
                    qty, exits = 0.0, exits + 1
                    peak_profit, threshold, active = 0.0, None, False
                    cooldown_until = i + 7
        elif i > cooldown_until and price > float(d["sma200"].iloc[i]):
            qty = cash * (1 - FEE) / price
            entry_equity = cash
            cash = 0.0
    final = cash + qty * float(d["close"].iloc[-1])
    eq = np.array(equity_curve + [final])
    peak = np.maximum.accumulate(eq)
    dd = float(np.max((peak - eq) / np.maximum(peak, 1e-9))) if len(eq) else 0.0
    in_market = 0
    return {"variant": variant, "final_equity": round(final, 2),
            "net_pnl": round(final - initial, 2),
            "return_pct": round((final / initial - 1) * 100, 2),
            "max_drawdown_pct": round(dd * 100, 2), "protection_exits": exits}


def buy_hold(df, initial=10000.0):
    start = float(df["close"].iloc[200])
    end = float(df["close"].iloc[-1])
    final = initial * (1 - FEE) * (end / start) * (1 - FEE)
    eq = initial * (df["close"].iloc[200:] / start)
    peak = np.maximum.accumulate(eq.values)
    dd = float(np.max((peak - eq.values) / np.maximum(peak, 1e-9)))
    return {"variant": "BUY&HOLD", "final_equity": round(final, 2),
            "net_pnl": round(final - initial, 2),
            "return_pct": round((final / initial - 1) * 100, 2),
            "max_drawdown_pct": round(dd * 100, 2), "protection_exits": 0}


def main():
    out = {"generated_at": datetime.now(timezone.utc).isoformat(),
           "data": "Binance daily klines (niezależne od cyklu 1h)", "results": {}}
    lines = ["# Backtest wariantów ochrony A–H — dane dzienne Binance (~3 lata)", ""]
    for sym in ("BTCUSDT", "ETHUSDT"):
        df = fetch_daily(sym)
        rows = [buy_hold(df)] + [simulate(df, v) for v in "ABCDEFGH"]
        out["results"][sym] = {"bars": len(df), "rows": rows}
        lines.append(f"## {sym} ({len(df)} świec dziennych)")
        lines.append("| wariant | wynik % | max DD % | wyjścia ochronne |")
        lines.append("|---|---|---|---|")
        for r in rows:
            lines.append(f"| {r['variant']} | {r['return_pct']} | "
                         f"{r['max_drawdown_pct']} | {r['protection_exits']} |")
        lines.append("")
    os.makedirs(config.REPORTS_DIR, exist_ok=True)
    with open(os.path.join(config.REPORTS_DIR, "protection_backtest.json"), "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    md = os.path.join(config.REPORTS_DIR, "protection_backtest.md")
    with open(md, "w") as fh:
        fh.write("\n".join(lines))
    print("\n".join(lines))
    return out


if __name__ == "__main__":
    main()
