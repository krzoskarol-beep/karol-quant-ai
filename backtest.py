"""Backtest na historycznych świecach Binance (rdzeń + rozdz. 37 LEVEL 2/3).

Symuluje portfel w pamięci (te same reguły: prowizja, poślizg, trailing stop),
przechodzi świeca po świecy — bez look-ahead (sygnał z zamknięcia świecy,
wykonanie po cenie zamknięcia następnej).
"""
import numpy as np

import config
import indicators
import strategies


def run_backtest(df, code, params, initial=10000.0, horizon_check=False):
    if df is None or len(df) < 60:
        return {"ok": False, "reason": "za mało danych"}
    d = indicators.add_indicators(df.reset_index(drop=True))
    cash, qty, avg = initial, 0.0, 0.0
    peak_price, trades, wins, gp, gl = 0.0, 0, 0, 0.0, 0.0
    equity_curve = []
    risk = strategies.BASE_RISK
    for i in range(30, len(d) - 1):
        window = d.iloc[:i + 1]
        action, conf, _ = strategies.signal_for(code, params, window, {})
        price = float(d["close"].iloc[i + 1])  # wykonanie następna świeca
        equity_curve.append(cash + qty * float(d["close"].iloc[i]))
        # trailing stop
        if qty > 0:
            peak_price = max(peak_price, float(d["close"].iloc[i]))
            if float(d["close"].iloc[i]) <= peak_price * (1 - risk["trail_pct"]):
                action = "SELL"
        if action == "BUY" and qty == 0 and cash > 100:
            notional = cash * risk["max_position_pct"] * 2
            exec_price = price * (1 + config.SLIPPAGE_RATE)
            qty = notional / exec_price
            avg = exec_price
            cash -= notional + notional * config.FEE_RATE
            peak_price = price
            trades += 1
        elif action == "SELL" and qty > 0:
            exec_price = price * (1 - config.SLIPPAGE_RATE)
            gross = qty * exec_price
            fee = gross * config.FEE_RATE
            pnl = gross - fee - qty * avg
            if pnl > 0:
                wins += 1; gp += pnl
            else:
                gl += abs(pnl)
            cash += gross - fee
            qty, avg, peak_price = 0.0, 0.0, 0.0
            trades += 1
    final = cash + qty * float(d["close"].iloc[-1])
    eq = np.array(equity_curve + [final])
    peak = np.maximum.accumulate(eq)
    dd = float(np.max((peak - eq) / np.maximum(peak, 1e-9))) if len(eq) else 0.0
    return {"ok": True, "initial": initial, "final_equity": round(final, 2),
            "net_pnl": round(final - initial, 2), "trades": trades, "wins": wins,
            "win_rate": round(wins / max(1, sum(1 for _ in range(wins)) + (trades // 2)), 3) if trades else 0,
            "profit_factor": round(gp / gl, 3) if gl > 0 else (999.0 if gp > 0 else 0.0),
            "max_drawdown": round(dd, 4), "bars": len(d)}


def walk_forward(df, code, params, folds=3):
    """Walk-forward: kolejne okna testowe poza próbą treningową (rozdz. 37)."""
    if df is None or len(df) < folds * 60:
        return {"ok": False, "reason": "za mało danych do walk-forward"}
    n = len(df)
    step = n // (folds + 1)
    results = []
    for k in range(folds):
        test = df.iloc[step * (k + 1): step * (k + 2)]
        results.append(run_backtest(test, code, params))
    ok = [r for r in results if r.get("ok")]
    return {"ok": bool(ok), "folds": len(ok),
            "mean_net_pnl": round(float(np.mean([r["net_pnl"] for r in ok])), 2) if ok else None,
            "positive_folds": sum(1 for r in ok if r["net_pnl"] > 0),
            "results": ok}
