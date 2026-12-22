"""Backtest na historycznych świecach Binance (rdzeń + rozdz. 37 LEVEL 2/3).

Symuluje portfel w pamięci (te same reguły: prowizja, poślizg, trailing stop),
przechodzi świeca po świecy — bez look-ahead (sygnał z zamknięcia świecy,
wykonanie po cenie zamknięcia następnej).

Audyt v5 (pakiet P1, backtest):
(a) win_rate liczony od ZAMKNIĘTYCH transakcji (sprzedaży), nie od
    wins + trades//2 — `trades` liczy kupna i sprzedaże, więc 1 wygrana
    na 1 zamkniętą transakcję pokazywała 50% zamiast 100%.
(b/d) PnL transakcji jest NETTO po wszystkich kosztach: prowizja
    wejściowa wchodzi do kosztu transakcji (wcześniej była potrącana
    z gotówki, ale nie z PnL, więc transakcja o PnL netto -2,01 USD
    była klasyfikowana jako wygrana i zawyżała profit_factor).
    Wygrana = PnL netto > 0; zero/ujemny = nie wygrana.
(c) profit_factor = suma zysków brutto / |suma strat brutto|, liczony
    na PnL netto po kosztach (definicja zweryfikowana ręcznym
    przykładem w tests/test_auditv5_backtest.py).
(e) pozycja otwarta na końcu backtestu jest wyceniana po kosztach
    likwidacji (poślizg + prowizja sprzedaży, te same stawki config),
    nie po gołej cenie zamknięcia.
(f) sizing pozycji używa TEJ SAMEJ skonfigurowanej wartości limitu co
    broker (broker._position_limit_pct): max_position_pct z reguł
    ryzyka, fallback config.MAX_POSITION_PCT. Wcześniej backtest mnożył
    limit x2 (40% kapitału przy ustawieniu bazowym 20%).
"""
import numpy as np

import config
import indicators
import strategies


def _position_limit_pct(risk):
    """Limit ekspozycji jednej pozycji — ta sama reguła co u brokera
    (PaperBroker._position_limit_pct, audyt v4 P0-1): wartość z reguł
    ryzyka portfela, a gdy jej brak — config.MAX_POSITION_PCT (jedno
    źródło prawdy w config, bez hardkodowania w backteście)."""
    pct = (risk or {}).get("max_position_pct")
    return float(pct) if pct is not None else float(config.MAX_POSITION_PCT)


def run_backtest(df, code, params, initial=10000.0, horizon_check=False):
    if df is None or len(df) < 60:
        return {"ok": False, "reason": "za mało danych"}
    d = indicators.add_indicators(df.reset_index(drop=True))
    cash, qty, avg = initial, 0.0, 0.0
    entry_cost = 0.0  # pełny koszt wejścia: wartość nominalna + prowizja
    peak_price, trades, wins, gp, gl = 0.0, 0, 0, 0.0, 0.0
    closed = 0  # zamknięte transakcje (sprzedaże) — mianownik win_rate
    equity_curve = []
    risk = strategies.BASE_RISK
    max_position_pct = _position_limit_pct(risk)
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
            notional = cash * max_position_pct
            exec_price = price * (1 + config.SLIPPAGE_RATE)
            qty = notional / exec_price
            avg = exec_price
            entry_fee = notional * config.FEE_RATE
            entry_cost = notional + entry_fee
            cash -= entry_cost
            peak_price = price
            trades += 1
        elif action == "SELL" and qty > 0:
            exec_price = price * (1 - config.SLIPPAGE_RATE)
            gross = qty * exec_price
            fee = gross * config.FEE_RATE
            # PnL netto: przychód ze sprzedaży minus PEŁNY koszt wejścia
            # (nominal + prowizja wejściowa) — audyt v5 (b)/(d)
            pnl = gross - fee - entry_cost
            if pnl > 0:
                wins += 1; gp += pnl
            else:
                gl += abs(pnl)
            closed += 1
            cash += gross - fee
            qty, avg, peak_price, entry_cost = 0.0, 0.0, 0.0, 0.0
            trades += 1
    # Wycena końcowa: otwarta pozycja po kosztach likwidacji (sprzedaż
    # po poślizgu, minus prowizja) — audyt v5 (e)
    last_close = float(d["close"].iloc[-1])
    if qty > 0:
        liq_gross = qty * last_close * (1 - config.SLIPPAGE_RATE)
        final = cash + liq_gross - liq_gross * config.FEE_RATE
    else:
        final = cash
    eq = np.array(equity_curve + [final])
    peak = np.maximum.accumulate(eq)
    dd = float(np.max((peak - eq) / np.maximum(peak, 1e-9))) if len(eq) else 0.0
    return {"ok": True, "initial": initial, "final_equity": round(final, 2),
            "net_pnl": round(final - initial, 2), "trades": trades, "wins": wins,
            "closed_trades": closed,
            "win_rate": round(wins / closed, 3) if closed else 0,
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
