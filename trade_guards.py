"""Strażnicy anty-nadmiarowi (poprawka 2026-12-29, pkt 3 audytu).

Cel: ograniczyć koszty handlu (prowizje 13,5 tys. USD od startu systemu przy
6,8 tys. transakcji/dobę) bez zmieniania logiki strategii. Strażnicy działają
na poziomie portfela i dotyczą WYŁĄCZNIE transakcji sygnałowych (BUY/SELL z
sygnału strategii). Wyjścia ochronne — stop-loss, trailing stop, position
protection, capital protection — NIGDY nie są blokowane.

Aktywacja per portfel przez klucze w portfolios.params (JSON); brak klucza =
strażnik wyłączony (portfele główne bez zmian do czasu decyzji na podstawie
testów OOS / replay kontrfaktycznego):
  - "max_trades_per_day": int — limit transakcji (gross>0) na portfel na dobę UTC,
  - "min_interval_min": int — minimalny odstęp [min] między transakcjami
    tego samego portfela i symbolu,
  - "min_edge_cost_mult": float — minimalna oczekiwana przewaga sygnału jako
    wielokrotność pełnego kosztu rundy (prowizja + poślizg + spread).

Model kosztu i przewagi (jawne założenia, nie ukryte stałe):
  koszt rundy [%] = 2 * (FEE_RATE + SLIPPAGE_RATE) * 100 + spread_pct
  oczekiwana przewaga [%] = confidence * 1.0  (proxy: decyzja o pewności 1,0
  jest traktowana jako oczekiwanie ruchu >= 1%; to założenie modelowe
  udokumentowane tutaj i w FIXES_2026-12-29.md, nie pomiar).
"""
import time

import config


def _day_start(ts):
    return ts - (ts % 86400)


def trades_today(conn, pid, now=None):
    now = int(time.time()) if now is None else now
    row = conn.execute(
        "SELECT COUNT(*) c FROM trades WHERE portfolio_id=? AND ts>=? AND gross>0",
        (pid, _day_start(now))).fetchone()
    return row["c"]


def last_trade_ts(conn, pid, symbol):
    row = conn.execute(
        "SELECT MAX(ts) m FROM trades WHERE portfolio_id=? AND symbol=? AND gross>0",
        (pid, symbol)).fetchone()
    return row["m"]


def round_trip_cost_pct(spread_pct=0.0):
    """Pełny koszt wejścia i wyjścia w procentach wartości transakcji."""
    return 2.0 * (config.FEE_RATE + config.SLIPPAGE_RATE) * 100.0 + float(spread_pct or 0.0)


def expected_edge_pct(confidence):
    return float(confidence or 0.0) * 1.0


def check_signal_trade(conn, params, pid, symbol, confidence, spread_pct=0.0,
                       now=None):
    """Zwraca (True, None) gdy transakcja sygnałowa jest dozwolona,
    albo (False, powód) gdy któryś aktywny strażnik ją blokuje."""
    now = int(time.time()) if now is None else now
    params = params or {}
    cap = params.get("max_trades_per_day")
    if cap is not None and trades_today(conn, pid, now) >= int(cap):
        return False, f"guard:daily_cap ({trades_today(conn, pid, now)}>={int(cap)})"
    interval = params.get("min_interval_min")
    if interval is not None:
        last = last_trade_ts(conn, pid, symbol)
        if last is not None and now - last < int(interval) * 60:
            return False, f"guard:min_interval ({now - last}s < {int(interval) * 60}s)"
    mult = params.get("min_edge_cost_mult")
    if mult is not None:
        cost = round_trip_cost_pct(spread_pct)
        edge = expected_edge_pct(confidence)
        if edge < float(mult) * cost:
            return False, (f"guard:min_edge (edge {edge:.3f}% < "
                           f"{float(mult)}x koszt {cost:.3f}%)")
    return True, None
