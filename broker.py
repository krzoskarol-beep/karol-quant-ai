"""Paper Broker — symulowane wykonanie zleceń.

Cechy (rdzeń rozdz. 1-22 + wymagania testu rozdz. 39):
- prowizja 0,1% (config.FEE_RATE),
- poślizg rosnący przy spadkach i dużej zmienności (reakcja na spadki),
- częściowe realizacje (partial fills) dla dużych zleceń — chunki w tabeli trades,
- trailing stop aktualizowany po każdej świecy; wykonanie przy przebiciu,
- niezależne przeliczenie equity z gotówki + pozycji (używane też przez Audytora).
Kapitał wyłącznie symulacyjny. Zero prawdziwych zleceń.
"""
import config
import db


def slippage_rate(market_move_pct=0.0, volatility=0.0):
    """Poślizg bazowy + premia za gwałtowny ruch / zmienność."""
    return config.SLIPPAGE_RATE + min(0.01, abs(market_move_pct) * 0.05 + volatility * 0.1)


class PaperBroker:
    def __init__(self, conn):
        self.conn = conn

    # ------------------------------------------------------------ portfel
    def get_portfolio(self, pid):
        row = self.conn.execute("SELECT * FROM portfolios WHERE id=?", (pid,)).fetchone()
        return dict(row) if row else None

    def get_position(self, pid, symbol):
        row = self.conn.execute(
            "SELECT * FROM positions WHERE portfolio_id=? AND symbol=?",
            (pid, symbol)).fetchone()
        return dict(row) if row else None

    def positions(self, pid):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM positions WHERE portfolio_id=? AND qty>0", (pid,)).fetchall()]

    def equity(self, pid, prices):
        pf = self.get_portfolio(pid)
        if not pf:
            return 0.0
        eq = pf["cash"]
        for pos in self.positions(pid):
            eq += pos["qty"] * prices.get(pos["symbol"], pos["avg_price"])
        return eq

    def exposure(self, pid, prices):
        pf = self.get_portfolio(pid)
        eq = self.equity(pid, prices)
        if not pf or eq <= 0:
            return 0.0
        invested = sum(p["qty"] * prices.get(p["symbol"], p["avg_price"])
                       for p in self.positions(pid))
        return invested / eq

    # ------------------------------------------------------------ wykonanie
    def _chunks(self, notional):
        """Częściowe realizacje: duże zlecenia dzielone na chunki (rozdz. 39)."""
        if notional <= config.PARTIAL_FILL_THRESHOLD:
            return [1.0]
        n = config.PARTIAL_FILL_CHUNKS
        return [1.0 / n] * n

    def execute(self, pid, symbol, side, notional=None, qty=None, price=None,
                decision_id=None, reason="", market_move_pct=0.0, volatility=0.0):
        """Wykonuje zlecenie papierowe. Zwraca listę wykonanych chunków albo None."""
        pf = self.get_portfolio(pid)
        if not pf or pf["status"] != "active" or price is None or price <= 0:
            return None
        slip = slippage_rate(market_move_pct, volatility)
        fills = []
        if side == "BUY":
            want = notional if notional is not None else qty * price
            want = min(want, pf["cash"])
            if want < 10:  # min. zlecenie 10 USD
                return None
            for frac in self._chunks(want):
                part = want * frac
                exec_price = price * (1 + slip)
                q = part / exec_price
                fee = part * config.FEE_RATE
                if pf["cash"] < part + fee:
                    part = max(0.0, pf["cash"] - fee)
                    q = part / exec_price
                    if part < 1:
                        break
                pf["cash"] -= (part + fee)
                self._apply_buy(pid, symbol, q, exec_price, decision_id)
                self._record(pid, symbol, "BUY", q, exec_price, part, fee,
                             part * slip, 1 if frac < 1.0 else 0, decision_id, reason)
                fills.append({"qty": q, "price": exec_price, "fee": fee})
        else:  # SELL
            pos = self.get_position(pid, symbol)
            if not pos or pos["qty"] <= 0:
                return None
            sell_qty = pos["qty"] if qty is None else min(qty, pos["qty"])
            total_notional = sell_qty * price
            for frac in self._chunks(total_notional):
                q = sell_qty * frac
                exec_price = price * (1 - slip)
                gross = q * exec_price
                fee = gross * config.FEE_RATE
                pf["cash"] += (gross - fee)
                self._apply_sell(pid, symbol, q)
                self._record(pid, symbol, "SELL", q, exec_price, gross, fee,
                             gross * slip, 1 if frac < 1.0 else 0, decision_id, reason)
                fills.append({"qty": q, "price": exec_price, "fee": fee})
        self.conn.execute("UPDATE portfolios SET cash=? WHERE id=?", (pf["cash"], pid))
        self.conn.commit()
        return fills or None

    def _apply_buy(self, pid, symbol, qty, price, decision_id):
        pos = self.get_position(pid, symbol)
        if pos:
            new_qty = pos["qty"] + qty
            avg = (pos["qty"] * pos["avg_price"] + qty * price) / new_qty
            self.conn.execute(
                "UPDATE positions SET qty=?, avg_price=? WHERE portfolio_id=? AND symbol=?",
                (new_qty, avg, pid, symbol))
        else:
            self.conn.execute(
                "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at, decision_id)"
                " VALUES (?,?,?,?,?,?)",
                (pid, symbol, qty, price, db.now(), decision_id))

    def _apply_sell(self, pid, symbol, qty):
        pos = self.get_position(pid, symbol)
        new_qty = pos["qty"] - qty
        if new_qty <= 1e-10:
            self.conn.execute("DELETE FROM positions WHERE portfolio_id=? AND symbol=?",
                              (pid, symbol))
        else:
            self.conn.execute(
                "UPDATE positions SET qty=? WHERE portfolio_id=? AND symbol=?",
                (new_qty, pid, symbol))

    def _record(self, pid, symbol, side, qty, price, gross, fee, slip_cost,
                partial, decision_id, reason):
        self.conn.execute(
            "INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross, fee,"
            " slippage, partial, decision_id, reason, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, symbol, side, qty, price, gross, fee, slip_cost, partial,
             decision_id, reason, db.now()))

    # ------------------------------------------------------------ trailing stop
    def update_trailing_stops(self, pid, prices, trail_pct):
        """Aktualizuje trailing stop każdej pozycji; zwraca listę wykonanych stopów."""
        executed = []
        for pos in self.positions(pid):
            price = prices.get(pos["symbol"])
            if price is None:
                continue
            peak = max(pos["trailing_peak"] or pos["avg_price"], price)
            stop = peak * (1 - trail_pct)
            prev_stop = pos["trailing_stop"] or 0.0
            stop = max(stop, prev_stop)  # trailing stop nigdy nie idzie w dół
            self.conn.execute(
                "UPDATE positions SET trailing_peak=?, trailing_stop=? "
                "WHERE portfolio_id=? AND symbol=?",
                (peak, stop, pid, pos["symbol"]))
            if price <= stop and pos["trailing_stop"]:
                did = db.new_decision_id()
                db.log_decision(self.conn, did, pid, pos["symbol"], "SELL", 1.0,
                                {"trigger": "trailing_stop", "stop": stop, "price": price},
                                "broker:trailing_stop")
                fills = self.execute(pid, pos["symbol"], "SELL", price=price,
                                     decision_id=did, reason="trailing_stop")
                if fills:
                    executed.append({"symbol": pos["symbol"], "stop": stop, "price": price})
        self.conn.commit()
        return executed

    def snapshot_equity(self, pid, prices):
        eq = self.equity(pid, prices)
        pf = self.get_portfolio(pid)
        self.conn.execute(
            "INSERT OR REPLACE INTO equity_snapshots VALUES (?,?,?,?,?)",
            (pid, db.now(), eq, pf["cash"], self.exposure(pid, prices)))
        self.conn.commit()
        return eq
