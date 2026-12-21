"""Paper Broker — symulowane wykonanie zleceń (po audycie, Etap 1–2).

Naprawione względem wersji pierwotnej:
- IDEMPOTENCJA: każde zlecenie ma order_id i idempotency_key
  (decision_id + intencja). Ponowne wykonanie z tym samym kluczem zwraca
  istniejące realizacje — bez drugiego obciążenia. Wykonanie jest atomowe
  (BEGIN IMMEDIATE: zamówienie + fille + pozycja + gotówka w jednej transakcji),
  a constraint UNIQUE na idempotency_key chroni przed równoległymi próbami.
- DECIMAL: cała arytmetyka pieniędzy/ilości w Decimal (money.py).
- WYCENA: equity() NIE używa już avg_price jako zapasowej ceny. Brak ceny =
  wycena niekompletna (complete=False, missing=[...]), zachowana ostatnia
  poprawna wycena ze znacznikiem czasu (stale), ostrzeżenie w audit_log.
- BUDŻET: przy config.INCLUDE_FEE_IN_BUDGET budżet zakupu obejmuje prowizję.
- WYKONANIE: gdy dostępna jest książka zleceń, realizacja idzie przez
  execution_engine (order book, VWAP, głębokość); inaczej model legacy
  oznaczony wprost jako 'legacy' w rekordzie zlecenia.
- WETO RYZYKA: zarejestrowany callback veto (agents/Risk Manager) blokuje
  zakupy symboli objętych wetem — egzekwowane tutaj, nie w podsumowaniu.

Kapitał wyłącznie symulacyjny. Zero prawdziwych zleceń.
"""
import hashlib
import json
import logging
import uuid
from decimal import Decimal

import config
import db
from money import D, f, q_money, q_price, q_qty

log = logging.getLogger("quant.broker")

_veto_fn = None  # fn(conn, symbol) -> (bool, reason) — ustawiane przez run_cycle (Etap 8)


def set_veto_fn(fn):
    global _veto_fn
    _veto_fn = fn


_book_provider = None  # fn(exchange, symbol, ref_price) -> book|None (audyt v3, P0-1)


def set_book_provider(fn):
    """Rejestruje providera książki zleceń dla wykonań BEZ jawnej książki
    (audyt v3, P0-1): copy trading, capital protection (cykl i stream),
    trailing stop, loss-limit — żadna z tych ścieżek nie przekazuje book,
    a w trybie orderbook brak książki = odrzucenie. Provider jest wołany
    PRZED otwarciem transakcji (nie trzymamy BEGIN IMMEDIATE na czas sieci).
    fn=None przywraca provider domyślny (execution_engine.fetch_book)."""
    global _book_provider
    _book_provider = fn


def _default_book_provider(exchange, symbol, ref_price):
    import execution_engine  # leniwy import (jak plan_fills w execute)
    return execution_engine.fetch_book(exchange, symbol)


def global_stop_active(conn):
    """GLOBAL EMERGENCY STOP (audyt v2, P0-4): stan trzymany w bazie
    (risk_state 'global_stop'), więc przetrwa restart procesu. Broker
    sprawdza go przy KAŻDYM wykonaniu — niezależnie od ścieżki wywołania
    (strategie, copy trading, lab, stream, scheduler, zabezpieczenia).

    Audyt v3 (P0-6): FAIL-CLOSED. Brak wiersza = stop nieaktywny (False).
    Wiersz istnieje, ale wartość jest uszkodzona (nie-JSON, nie-dict, brak
    klucza 'active') albo odczyt z bazy rzuca wyjątek = traktujemy jak
    AKTYWNY stop (True) — niepewny stan bezpieczeństwa nigdy nie otwiera
    handlu."""
    try:
        row = conn.execute(
            "SELECT value FROM risk_state WHERE key='global_stop'").fetchone()
    except Exception:
        return True
    if row is None:
        return False
    try:
        parsed = json.loads(row["value"])
    except Exception:
        return True
    if not isinstance(parsed, dict) or "active" not in parsed:
        return True
    return bool(parsed["active"])


def _cooldown_active(conn, pid, symbol):
    """Cooldown re-entry egzekwowany centralnie w brokerze (audyt v2, P0-5):
    po flash crash / zamknięciu pozycji żaden BUY nie przejdzie, dopóki
    cooldown nie wygaśnie — także dla copy tradingu i streamu.

    Audyt v3 (P0-6): FAIL-CLOSED dla BUY (jedyna strona, dla której ta
    funkcja jest wołana) — wyjątek odczytu = cooldown aktywny. Tabela
    cooldowns jest zawsze tworzona przez db.init_db (migracja 3), więc
    wyjątek oznacza realny problem z bazą, nie brak schematu."""
    try:
        row = conn.execute(
            "SELECT until_ts FROM cooldowns WHERE portfolio_id=? AND symbol=?",
            (pid, symbol)).fetchone()
    except Exception:
        return True
    return bool(row and row["until_ts"] > db.now())


def slippage_rate(market_move_pct=0.0, volatility=0.0):
    """Poślizg bazowy + premia za gwałtowny ruch / zmienność (model legacy)."""
    return config.SLIPPAGE_RATE + min(0.01, abs(market_move_pct) * 0.05 + volatility * 0.1)


def make_idempotency_key(decision_id, pid, symbol, side, notional=None, qty=None):
    if decision_id:
        raw = f"{decision_id}|{pid}|{symbol}|{side}"
        return "IDEM-" + hashlib.sha256(raw.encode()).hexdigest()[:40]
    return "IDEM-" + uuid.uuid4().hex  # brak decision_id = zlecenie jednorazowe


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

    # ------------------------------------------------------------ wycena (Etap 1.2)
    def equity(self, pid, prices):
        """Wycena portfela. Zwraca dict:
        {equity, cash, complete, missing, stale, as_of}.
        Brak ceny pozycji => complete=False i equity = OSTATNIA POPRAWNA wycena
        (stale=True, as_of = jej czas) albo — gdy jej brak — wycena częściowa
        oznaczona jako niekompletna. NIGDY nie podstawiamy avg_price za cenę.
        """
        pf = self.get_portfolio(pid)
        if not pf:
            return {"equity": 0.0, "cash": 0.0, "complete": False,
                    "missing": [], "stale": True, "as_of": None}
        prices = prices or {}
        missing = []
        eq = D(pf["cash"])
        for pos in self.positions(pid):
            p = prices.get(pos["symbol"])
            if p is None or D(p) <= 0:
                missing.append(pos["symbol"])
            else:
                eq += D(pos["qty"]) * D(p)
        if not missing:
            return {"equity": f(q_money(eq)), "cash": pf["cash"], "complete": True,
                    "missing": [], "stale": False, "as_of": db.now()}
        last = self._last_complete_valuation(pid)
        db.log_audit(self.conn, "valuation", False,
                     {"portfolio": pid, "missing_prices": missing,
                      "note": "wycena niekompletna — użyto ostatniej poprawnej"})
        if last is not None:
            return {"equity": last["equity"], "cash": pf["cash"], "complete": False,
                    "missing": missing, "stale": True, "as_of": last["ts"]}
        return {"equity": f(q_money(eq)), "cash": pf["cash"], "complete": False,
                "missing": missing, "stale": True, "as_of": None}

    def equity_value(self, pid, prices):
        return self.equity(pid, prices)["equity"]

    def _last_complete_valuation(self, pid):
        row = self.conn.execute(
            "SELECT * FROM valuations WHERE portfolio_id=? AND complete=1 "
            "ORDER BY ts DESC LIMIT 1", (pid,)).fetchone()
        return dict(row) if row else None

    def exposure(self, pid, prices):
        """Ekspozycja liczona tylko z wycenionych pozycji; None gdy wycena
        niekompletna (decyzje zależne od ekspozycji mają być blokowane)."""
        val = self.equity(pid, prices)
        if not val["complete"] or val["equity"] <= 0:
            return None
        invested = sum(D(p["qty"]) * D(prices[p["symbol"]])
                       for p in self.positions(pid))
        return float(D(invested) / D(val["equity"]))

    def snapshot_equity(self, pid, prices):
        """Zapisuje wycenę. Audyt v2 (P0-3): snapshot do equity_snapshots
        (seria ATH/drawdown) powstaje WYŁĄCZNIE z kompletnej wyceny.
        Niekompletna jest zapisywana tylko w valuations z complete=0 —
        nigdy jako świeży punkt serii kapitału."""
        val = self.equity(pid, prices)
        self.conn.execute(
            "INSERT OR REPLACE INTO valuations VALUES (?,?,?,?,?,?)",
            (pid, db.now(), val["equity"], val["cash"],
             1 if val["complete"] else 0, json.dumps(val["missing"])))
        if val["complete"]:
            exp = self.exposure(pid, prices)
            self.conn.execute(
                "INSERT OR REPLACE INTO equity_snapshots VALUES (?,?,?,?,?)",
                (pid, db.now(), val["equity"], val["cash"], exp or 0.0))
        self.conn.commit()
        return val

    # ------------------------------------------------------------ wykonanie
    def _chunks(self, notional):
        """Model legacy: równe chunki (używany tylko jako fallback bez książki)."""
        if notional <= config.PARTIAL_FILL_THRESHOLD:
            return [1.0]
        n = config.PARTIAL_FILL_CHUNKS
        return [1.0 / n] * n

    def _existing_fills(self, order_id):
        rows = self.conn.execute(
            "SELECT * FROM fills WHERE order_id=? ORDER BY chunk_index",
            (order_id,)).fetchall()
        return [{"qty": r["qty"], "price": r["price"], "fee": r["fee"],
                 "fill_id": r["fill_id"], "order_id": order_id} for r in rows]

    def execute(self, pid, symbol, side, notional=None, qty=None, price=None,
                decision_id=None, reason="", market_move_pct=0.0, volatility=0.0,
                exchange=None, book=None, idempotency_key=None):
        """Wykonuje zlecenie papierowe — atomowo i idempotentnie.

        Zwraca listę filli (dict: qty, price, fee, fill_id, order_id) albo None.
        Ponowne wywołanie z tym samym decision_id zwraca TE SAME fille bez
        ponownego obciążenia gotówki.
        """
        exchange = exchange or config.DEFAULT_EXECUTION_EXCHANGE
        idem = idempotency_key or make_idempotency_key(
            decision_id, pid, symbol, side, notional, qty)
        conn = self.conn
        # Audyt v3 (P0-1): brak jawnej książki w trybie orderbook -> pobierz
        # ŚWIEŻĄ książkę przez providera (zarejestrowanego albo domyślnego
        # execution_engine.fetch_book). Robimy to PRZED BEGIN IMMEDIATE, by
        # nie trzymać blokady zapisu bazy na czas pobierania. Brak książki
        # od providera / wyjątek providera = odrzucenie wewnątrz transakcji
        # (NIE fallback legacy). Idempotentne powtórki nie wołają providera.
        provider_error = None
        if book is None and config.EXECUTION_MODE != "legacy":
            already = conn.execute(
                "SELECT 1 FROM orders WHERE idempotency_key=?", (idem,)).fetchone()
            if not already:
                provider = _book_provider or _default_book_provider
                try:
                    book = provider(exchange, symbol, price)
                except Exception as e:
                    provider_error = f"{type(e).__name__}: {e}"
                    book = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = conn.execute(
                "SELECT * FROM orders WHERE idempotency_key=?", (idem,)).fetchone()
            if existing:
                fills = self._existing_fills(existing["order_id"])
                conn.execute("COMMIT")
                return fills or None
            pf = self.get_portfolio(pid)
            order_id = "ORD-" + uuid.uuid4().hex[:20].upper()
            base = {"order_id": order_id, "idem": idem, "pid": pid, "symbol": symbol,
                    "side": side, "notional": notional, "qty": qty,
                    "decision_id": decision_id, "reason": reason,
                    "exchange": exchange, "ts": db.now()}

            def reject(why):
                # powód odrzucenia trafia do rekordu zlecenia (audyt, Etap 8)
                self._insert_order({**base, "reason": f"{base['reason']}|{why}"},
                                   "REJECTED", "legacy")
                conn.execute("COMMIT")
                log.warning("zlecenie odrzucone %s: %s", order_id, why)
                return None

            if not pf or pf["status"] != "active":
                return reject("portfel nieaktywny/brak")
            # P0-4: GLOBAL EMERGENCY STOP — blokada w samym brokerze, dla
            # każdej ścieżki i obu stron; stan z bazy (przetrwa restart).
            if global_stop_active(conn):
                return reject("GLOBAL_STOP aktywny — wykonania zablokowane")
            if price is None or D(price) <= 0:
                return reject("brak ceny wykonania")
            if side == "BUY" and _veto_fn is not None:
                vetoed, vreason = _veto_fn(conn, symbol)
                if vetoed:
                    return reject(f"weto Risk Managera: {vreason}")
            # P0-5: cooldown re-entry egzekwowany centralnie (BUY).
            if side == "BUY" and _cooldown_active(conn, pid, symbol):
                return reject("cooldown re-entry aktywny dla symbolu")

            # --- plan filli: silnik order book albo (jawnie wybrany) legacy
            pos0 = self.get_position(pid, symbol) if side == "SELL" else None
            if side == "SELL":
                # P0-1 OVERSELL: twarda granica = posiadana ilość. Dotyczy
                # każdej ścieżki wykonania (order book i legacy), także
                # częściowych realizacji i zleceń równoległych (jesteśmy
                # w BEGIN IMMEDIATE, więc stan pozycji jest aktualny).
                if not pos0 or D(pos0["qty"]) <= 0:
                    return reject("brak pozycji do sprzedaży")
                held_qty = D(pos0["qty"])
                if qty is None:
                    qty = float(held_qty)
                elif D(qty) > held_qty:
                    qty = float(held_qty)
            if side == "BUY":
                # Audyt v3 (P0-2): LIMIT EKSPOZYCJI egzekwowany centralnie,
                # wewnątrz transakcji: wartość pozycji w symbolu po zakupie
                # nie może przekroczyć max_position_pct * equity_ref.
                # equity_ref = ostatnia KOMPLETNA wycena, a gdy jej brak —
                # cash + wartosc pozycji po avg_price (jawny fallback
                # wyceny odniesienia, nie ceny wykonania).
                try:
                    _rules = json.loads(pf["risk_rules"] or "{}")
                    if not isinstance(_rules, dict):
                        _rules = {}
                except Exception:
                    _rules = {}
                _pct = _rules.get("max_position_pct")
                if _pct is None:
                    _pct = config.MAX_POSITION_PCT
                _last_val = self._last_complete_valuation(pid)
                if _last_val is not None:
                    equity_ref = D(_last_val["equity"])
                else:
                    equity_ref = D(pf["cash"]) + sum(
                        D(p["qty"]) * D(p["avg_price"]) for p in self.positions(pid))
                _cur_pos = self.get_position(pid, symbol)
                _cur_value = (D(_cur_pos["qty"]) * D(price)) if _cur_pos else D(0)
                allowance = D(str(_pct)) * equity_ref - _cur_value
                if allowance < D(str(config.MIN_ORDER_USD)):
                    return reject(
                        f"limit ekspozycji: dozwolone jeszcze "
                        f"{q_money(allowance)} USD dla {symbol} "
                        f"(limit {float(_pct):.0%} x equity {q_money(equity_ref)})")
                if notional is not None and D(notional) > allowance:
                    notional = float(q_money(allowance))
                if qty is not None and D(qty) * D(price) > allowance:
                    qty = float(q_qty(allowance / D(price)))
            plan = None
            model = "legacy"
            if book:
                try:
                    import execution_engine
                    plan = execution_engine.plan_fills(
                        book, side, notional=notional, qty=qty, exchange=exchange)
                    model = "orderbook"
                    if plan and plan["fills"]:
                        if side == "BUY":
                            # książka nie zna naszej gotówki — przytnij do środków
                            cash_avail = D(pf["cash"])
                            kept, acc = [], D(0)
                            for fl in plan["fills"]:
                                cost = D(fl["gross"]) + D(fl["fee"])
                                if acc + cost > cash_avail:
                                    break
                                kept.append(fl)
                                acc += cost
                            if len(kept) < len(plan["fills"]):
                                plan = {**plan, "fills": kept, "status": "PARTIAL"}
                        else:
                            # P0-1: obrona w głąb — plan SELL nigdy ponad stan
                            kept, acc = [], D(0)
                            for fl in plan["fills"]:
                                if acc >= held_qty:
                                    break
                                take = min(D(fl["qty"]), held_qty - acc)
                                if take < D(fl["qty"]):
                                    fl = {**fl,
                                          "qty": q_qty(take),
                                          "gross": q_money(take * D(fl["price"])),
                                          "fee": q_money(take * D(fl["price"])
                                                         * D(str(config.EXCHANGE_FEES.get(
                                                             exchange, config.FEE_RATE))))}
                                kept.append(fl)
                                acc += D(fl["qty"])
                            if len(kept) != len(plan["fills"]) or acc < sum(
                                    D(x["qty"]) for x in plan["fills"]):
                                plan = {**plan, "fills": kept, "status": "PARTIAL"}
                except Exception as e:
                    # P1-11: błąd silnika NIE przechodzi po cichu na model
                    # uproszczony — zlecenie jest odrzucane.
                    return reject(f"execution_engine błąd: {e}")
            if plan is None:
                if config.EXECUTION_MODE != "legacy":
                    why = ("brak książki zleceń (tryb orderbook) — "
                           "model uproszczony niedozwolony")
                    if provider_error:
                        why += f"; provider książki: {provider_error}"
                    elif book is None:
                        why += "; provider książki nie zwrócił książki"
                    return reject(why)
                plan = self._legacy_plan(pid, side, symbol, notional, qty, price,
                                         market_move_pct, volatility)
                model = "legacy"
            if not plan or not plan["fills"]:
                return reject("brak realizacji (brak płynności/środków)")

            self._insert_order(base, plan["status"], model)
            cash = D(pf["cash"])
            out = []
            for i, fl in enumerate(plan["fills"]):
                fill_id = f"{order_id}-F{i}"
                gross, fee = D(fl["gross"]), D(fl["fee"])
                if side == "BUY":
                    cash -= gross + fee
                    self._apply_buy(pid, symbol, fl["qty"], fl["price"], decision_id)
                else:
                    cash += gross - fee
                    self._apply_sell(pid, symbol, fl["qty"])
                conn.execute(
                    "INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (fill_id, order_id, i, pid, symbol, side, f(q_qty(fl["qty"])),
                     f(q_price(fl["price"])), f(q_money(gross)), f(q_money(fee)),
                     f(q_money(fl["slippage"])), db.now()))
                self._record(pid, symbol, side, fl["qty"], fl["price"], gross, fee,
                             fl["slippage"], 1 if len(plan["fills"]) > 1 else 0,
                             decision_id, reason, order_id, fill_id)
                out.append({"qty": f(q_qty(fl["qty"])), "price": f(q_price(fl["price"])),
                            "fee": f(q_money(fee)), "fill_id": fill_id,
                            "order_id": order_id})
            conn.execute("UPDATE portfolios SET cash=? WHERE id=?",
                         (f(q_money(cash)), pid))
            if model == "orderbook":
                db.log_audit(conn, "execution", True,
                             {"order_id": order_id, "exchange": exchange,
                              "vwap": plan.get("vwap"), "spread_pct": plan.get("spread_pct"),
                              "latency_ms": plan.get("latency_ms"),
                              "unfilled_qty": plan.get("unfilled_qty")})
            conn.execute("COMMIT")
            return out or None
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise

    def _insert_order(self, base, status, model):
        self.conn.execute(
            "INSERT INTO orders(order_id, idempotency_key, portfolio_id, symbol, side,"
            " requested_notional, requested_qty, status, decision_id, reason, exchange,"
            " execution_model, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (base["order_id"], base["idem"], base["pid"], base["symbol"], base["side"],
             base["notional"], base["qty"], status, base["decision_id"], base["reason"],
             base["exchange"], model, base["ts"], base["ts"]))

    def _legacy_plan(self, pid, side, symbol, notional, qty, price,
                     market_move_pct, volatility):
        """Dotychczasowy model: poślizg formułowy + równe chunki partial fills."""
        pf = self.get_portfolio(pid)
        slip = D(str(slippage_rate(market_move_pct, volatility)))
        fee_rate = D(str(config.FEE_RATE))
        price_d = D(price)
        fills = []
        if side == "BUY":
            want = D(notional) if notional is not None else D(qty) * price_d
            if config.INCLUDE_FEE_IN_BUDGET:
                want = want / (Decimal(1) + fee_rate)  # budżet obejmuje prowizję
            want = min(want, D(pf["cash"]) / (Decimal(1) + fee_rate))
            if want < D(str(config.MIN_ORDER_USD)):
                return None
            cash_left = D(pf["cash"])
            for frac in self._chunks(float(want)):
                part = q_money(want * D(str(frac)))
                exec_price = q_price(price_d * (Decimal(1) + slip))
                q = q_qty(part / exec_price)
                fee = q_money(part * fee_rate)
                if cash_left < part + fee:
                    part = q_money(cash_left / (Decimal(1) + fee_rate))
                    fee = q_money(part * fee_rate)
                    q = q_qty(part / exec_price)
                    if part < 1:
                        break
                cash_left -= part + fee
                fills.append({"qty": q, "price": exec_price, "gross": part,
                              "fee": fee, "slippage": q_money(part * slip)})
            status = "FILLED" if fills else "REJECTED"
            return {"fills": fills, "status": status}
        pos = self.get_position(pid, symbol)
        if not pos or D(pos["qty"]) <= 0:
            return None
        sell_qty = D(pos["qty"]) if qty is None else min(D(qty), D(pos["qty"]))
        total = sell_qty * price_d
        for frac in self._chunks(float(total)):
            q = q_qty(sell_qty * D(str(frac)))
            exec_price = q_price(price_d * (Decimal(1) - slip))
            gross = q_money(q * exec_price)
            fee = q_money(gross * fee_rate)
            fills.append({"qty": q, "price": exec_price, "gross": gross,
                          "fee": fee, "slippage": q_money(gross * slip)})
        return {"fills": fills, "status": "FILLED" if fills else "REJECTED"}

    def _apply_buy(self, pid, symbol, qty, price, decision_id):
        qty, price = D(qty), D(price)
        pos = self.get_position(pid, symbol)
        if pos:
            new_qty = D(pos["qty"]) + qty
            avg = (D(pos["qty"]) * D(pos["avg_price"]) + qty * price) / new_qty
            self.conn.execute(
                "UPDATE positions SET qty=?, avg_price=? WHERE portfolio_id=? AND symbol=?",
                (f(q_qty(new_qty)), f(q_price(avg)), pid, symbol))
        else:
            self.conn.execute(
                "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at, decision_id)"
                " VALUES (?,?,?,?,?,?)",
                (pid, symbol, f(q_qty(qty)), f(q_price(price)), db.now(), decision_id))

    def _apply_sell(self, pid, symbol, qty):
        pos = self.get_position(pid, symbol)
        if not pos:
            raise ValueError(f"sprzedaż bez pozycji: {pid}/{symbol}")
        if D(qty) > D(pos["qty"]) + D("0.00000001"):
            raise ValueError(
                f"oversell zablokowany w _apply_sell: {qty} > {pos['qty']}")
        new_qty = D(pos["qty"]) - D(qty)
        if new_qty <= D("0.00000001"):
            self.conn.execute("DELETE FROM positions WHERE portfolio_id=? AND symbol=?",
                              (pid, symbol))
        else:
            self.conn.execute(
                "UPDATE positions SET qty=? WHERE portfolio_id=? AND symbol=?",
                (f(q_qty(new_qty)), pid, symbol))

    def _record(self, pid, symbol, side, qty, price, gross, fee, slip_cost,
                partial, decision_id, reason, order_id=None, fill_id=None):
        self.conn.execute(
            "INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross, fee,"
            " slippage, partial, decision_id, reason, ts, order_id, fill_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, symbol, side, f(q_qty(qty)), f(q_price(price)), f(q_money(gross)),
             f(q_money(fee)), f(q_money(slip_cost)), partial,
             decision_id, reason, db.now(), order_id, fill_id))

    # ------------------------------------------------------------ trailing stop
    def update_trailing_stops(self, pid, prices, trail_pct):
        """Aktualizuje trailing stop każdej pozycji; zwraca wykonane stopy.
        Pozycje bez ceny są POMIJANE (brak wyceny != sygnał sprzedaży)."""
        executed = []
        for pos in self.positions(pid):
            price = (prices or {}).get(pos["symbol"])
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
