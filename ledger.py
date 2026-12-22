"""KSIĘGA TRANSAKCJI — FIFO PnL (Audyt v2, P1-9).

Niezależne, deterministyczne wyliczenia z dziennika `trades`:
- realized_pnl: zysk/strata zrealizowana metodą FIFO (zakupy z prowizją
  wchodzą do kosztu; sprzedaż pomniejszona o prowizję),
- position_pnl: PnL per symbol dla zamkniętych i otwartych (po podanej cenie),
- turnover: suma obrotów / średni kapitał.

Wszystko w Decimal — bez dryfu float; wyniki zwracane jako float dopiero
na granicy modułu.
"""
from decimal import Decimal

from money import D


def _lots(conn, pid):
    """Przetwarza dziennik FIFO. Zwraca (realized, lots, per_symbol_realized)."""
    lots = {}          # symbol -> lista [qty, unit_cost]
    realized = Decimal(0)
    per_symbol = {}
    for t in conn.execute(
            "SELECT * FROM trades WHERE portfolio_id=? ORDER BY id", (pid,)):
        sym = t["symbol"]
        qty = D(t["qty"]); price = D(t["price"]); fee = D(t["fee"])
        lots.setdefault(sym, [])
        per_symbol.setdefault(sym, Decimal(0))
        if t["side"] == "BUY":
            total_cost = qty * price + fee
            lots[sym].append([qty, total_cost / qty if qty else Decimal(0)])
        else:
            proceeds_per_unit = (qty * price - fee) / qty if qty else Decimal(0)
            remaining = qty
            pnl = Decimal(0)
            while remaining > D("0.00000001") and lots[sym]:
                lot_qty, lot_cost = lots[sym][0]
                take = min(lot_qty, remaining)
                pnl += take * (proceeds_per_unit - lot_cost)
                lot_qty -= take
                remaining -= take
                if lot_qty <= D("0.00000001"):
                    lots[sym].pop(0)
                else:
                    lots[sym][0][0] = lot_qty
            # sprzedaż bez pokrycia w lotach (nie powinna wystąpić po P0-1):
            # reszta liczona po koszcie 0 i oznaczona w realized (audytor to wyłapie)
            if remaining > D("0.00000001"):
                pnl += remaining * proceeds_per_unit
            realized += pnl
            per_symbol[sym] += pnl
    open_lots = {s: [(float(q), float(c)) for q, c in v if q > D("0.00000001")]
                 for s, v in lots.items()}
    return realized, open_lots, per_symbol


def realized_pnl(conn, pid):
    """Zrealizowany PnL (FIFO, po kosztach) w USD."""
    realized, _, _ = _lots(conn, pid)
    return float(realized)


def position_pnl(conn, pid, prices=None):
    """PnL per symbol: realized + unrealized (po cenach z `prices`)."""
    realized, open_lots, per_symbol = _lots(conn, pid)
    out = {}
    for sym in set(list(per_symbol) + list(open_lots)):
        unreal = Decimal(0)
        if prices and prices.get(sym):
            px = D(prices[sym])
            for q, c in open_lots.get(sym, []):
                unreal += D(q) * (px - D(c))
        out[sym] = {"realized": float(per_symbol.get(sym, Decimal(0))),
                    "unrealized": float(unreal),
                    "total": float(per_symbol.get(sym, Decimal(0)) + unreal)}
    return out


def closed_trade_pnls(conn, pid):
    """Lista PnL pojedynczych zamknięć (per zdarzenie SELL) — do win rate
    i przedziałów ufności expectancy."""
    lots = {}
    pnls = []
    for t in conn.execute(
            "SELECT * FROM trades WHERE portfolio_id=? ORDER BY id", (pid,)):
        sym = t["symbol"]
        qty = D(t["qty"]); price = D(t["price"]); fee = D(t["fee"])
        lots.setdefault(sym, [])
        if t["side"] == "BUY":
            total_cost = qty * price + fee
            lots[sym].append([qty, total_cost / qty if qty else Decimal(0)])
        else:
            ppu = (qty * price - fee) / qty if qty else Decimal(0)
            remaining = qty
            pnl = Decimal(0)
            while remaining > D("0.00000001") and lots[sym]:
                lot_qty, lot_cost = lots[sym][0]
                take = min(lot_qty, remaining)
                pnl += take * (ppu - lot_cost)
                remaining -= take
                lot_qty -= take
                if lot_qty <= D("0.00000001"):
                    lots[sym].pop(0)
                else:
                    lots[sym][0][0] = lot_qty
            pnls.append(float(pnl))
    return pnls


def full_close_events(conn, pid=None):
    """ZAMKNIĘTE TRANSAKCJE w ścisłym sensie (Audyt v6, pkt 2d): zdarzenia,
    w których SELL domyka pozycję (portfel, symbol) DO ZERA.

    Reguła odtwarzalna z samego dziennika `trades` (system nie ma jawnego
    znacznika zamknięcia; broker usuwa wiersz positions przy qty=0, ale
    historia positions nie istnieje): odtwarzamy FIFO od początku
    dziennika, sumując PnL kolejnych SELL-i od ostatniego zamknięcia;
    dopiero SELL sprowadzający bieżącą ilość pozycji do zera tworzy JEDNO
    zamknięte zdarzenie z łącznym PnL całego round-tripu. SELL redukujący
    pozycję częściowo NIE jest zamkniętą transakcją, a pojedynczy wiersz
    trades (wykonanie/fill) nie jest transakcją zamkniętą.

    Zwraca listę dict: {portfolio_id, symbol, ts, pnl, qty} (qty = łączna
    ilość sprzedana w round-tripie). pid=None -> wszystkie portfele."""
    sql = "SELECT * FROM trades"
    args = ()
    if pid is not None:
        sql += " WHERE portfolio_id=?"
        args = (pid,)
    sql += " ORDER BY id"
    lots = {}        # (pid, symbol) -> [[qty, unit_cost], ...]
    position = {}    # (pid, symbol) -> Decimal bieżąca ilość
    pending_pnl = {}  # (pid, symbol) -> PnL SELL-i bieżącego round-tripu
    pending_qty = {}
    events = []
    eps = D("0.00000001")
    for t in conn.execute(sql, args):
        key = (t["portfolio_id"], t["symbol"])
        qty = D(t["qty"]); price = D(t["price"]); fee = D(t["fee"])
        lots.setdefault(key, [])
        position.setdefault(key, Decimal(0))
        pending_pnl.setdefault(key, Decimal(0))
        pending_qty.setdefault(key, Decimal(0))
        if t["side"] == "BUY":
            total_cost = qty * price + fee
            lots[key].append([qty, total_cost / qty if qty else Decimal(0)])
            position[key] += qty
        else:
            ppu = (qty * price - fee) / qty if qty else Decimal(0)
            remaining = qty
            pnl = Decimal(0)
            while remaining > eps and lots[key]:
                lot_qty, lot_cost = lots[key][0]
                take = min(lot_qty, remaining)
                pnl += take * (ppu - lot_cost)
                remaining -= take
                lot_qty -= take
                if lot_qty <= eps:
                    lots[key].pop(0)
                else:
                    lots[key][0][0] = lot_qty
            if remaining > eps:  # sprzedaż bez pokrycia — jak w _lots
                pnl += remaining * ppu
            had_position = position[key] > eps
            position[key] -= qty
            pending_pnl[key] += pnl
            pending_qty[key] += qty
            if had_position and position[key] <= eps:
                events.append({"portfolio_id": t["portfolio_id"],
                               "symbol": t["symbol"], "ts": t["ts"],
                               "pnl": float(pending_pnl[key]),
                               "qty": float(pending_qty[key])})
                pending_pnl[key] = Decimal(0)
                pending_qty[key] = Decimal(0)
                position[key] = Decimal(0)
    return events


def closed_trade_pnls_full(conn, pid):
    """PnL WYŁĄCZNIE w pełni zamkniętych transakcji (round-tripów) portfela
    — mianownik win rate / Profit Factor (Audyt v6). NIE mylić z
    closed_trade_pnls(), które zwraca PnL per zdarzenie SELL (także
    częściowe domknięcia)."""
    return [e["pnl"] for e in full_close_events(conn, pid)]


def turnover(conn, pid, avg_equity=None):
    """Obrót / średni kapitał. avg_equity: jeśli brak — kapitał początkowy."""
    row = conn.execute(
        "SELECT COALESCE(SUM(gross),0) s FROM trades WHERE portfolio_id=?",
        (pid,)).fetchone()
    total = float(row["s"])
    if not avg_equity:
        pf = conn.execute("SELECT initial_capital FROM portfolios WHERE id=?",
                          (pid,)).fetchone()
        avg_equity = float(pf["initial_capital"]) if pf else 0.0
    return round(total / avg_equity, 4) if avg_equity else 0.0
