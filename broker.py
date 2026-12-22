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
from decimal import Decimal, ROUND_DOWN

import config
import db
import precision as precision_mod
from money import D, Q8, f, q_money, q_price, q_qty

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


def _book_mismatch(book, symbol, exchange):
    """Audyt v4 (P0-4): weryfikacja zgodności książki ze zleceniem PRZED
    wykonaniem. Zwraca powód niezgodności albo None, gdy książka pasuje.

    Sprawdzamy pola, które książka niesie (fetch_book i provider v3 zawsze
    ustawiają 'symbol' i 'exchange'):
    - symbol książki == symbol zlecenia — symbol niesie instrument ORAZ
      walutę kwotowaną (BTCUSDT = BTC kwotowany w USDT; BTCUSDC to inny
      instrument kwotowania), więc równość symboli pokrywa oba,
    - giełda książki == giełda zlecenia.
    Brak zgodności = odrzucenie zlecenia, bez żadnego fallbacku.

    Audyt v5 (P0): BRAK pola też jest odrzuceniem. W v4 warunek
    `is not None and !=` przepuszczał książkę bez symbolu albo bez
    giełdy (brak klucza / None / pusta wartość) — książka, której
    pochodzenia nie da się zweryfikować, nie może wykonać zlecenia.
    Dotyczy to każdej książki trafiającej do execute(): przekazanej
    jawnie i pochodzącej od book providera (obie ścieżki przechodzą
    przez to sprawdzenie)."""
    if not isinstance(book, dict):
        return f"książka nie jest słownikiem: {type(book).__name__}"
    book_symbol = book.get("symbol")
    if not isinstance(book_symbol, str) or not book_symbol.strip():
        return (f"książka bez symbolu — odrzucenie zlecenia {symbol} "
                f"na {exchange}")
    if book_symbol != symbol:
        return (f"niezgodność książki: symbol książki {book_symbol} "
                f"!= symbol zlecenia {symbol}")
    book_exchange = book.get("exchange")
    if not isinstance(book_exchange, str) or not book_exchange.strip():
        return (f"książka bez giełdy — odrzucenie zlecenia {symbol} "
                f"na {exchange}")
    if book_exchange != exchange:
        return (f"niezgodność książki: giełda książki {book_exchange} "
                f"!= giełda zlecenia {exchange}")
    return None


def global_stop_active(conn):
    """GLOBAL EMERGENCY STOP (audyt v2, P0-4): stan trzymany w bazie
    (risk_state 'global_stop'), więc przetrwa restart procesu. Broker
    sprawdza go przy KAŻDYM wykonaniu — niezależnie od ścieżki wywołania
    (strategie, copy trading, lab, stream, scheduler, zabezpieczenia).

    Audyt v3 (P0-6): FAIL-CLOSED. Brak wiersza = stop nieaktywny (False).
    Wiersz istnieje, ale wartość jest uszkodzona (nie-JSON, nie-dict, brak
    klucza 'active') albo odczyt z bazy rzuca wyjątek = traktujemy jak
    AKTYWNY stop (True) — niepewny stan bezpieczeństwa nigdy nie otwiera
    handlu.

    Audyt v4 (P0-2): wartość 'active' musi być DOKŁADNIE typu bool.
    {"active": null} przechodził w v3 jako falsy (bool(None) == False) i
    pozwalał handlować; tak samo "", [], {}, 0, 1, "true". Każda wartość
    nie-bool = stop AKTYWNY (fail-closed). Odblokowuje wyłącznie
    {"active": false} z bool; blokuje {"active": true} z bool."""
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
    active = parsed["active"]
    if not isinstance(active, bool):
        return True
    return active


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
        {equity, cash, complete, missing, stale, as_of, last_complete_equity}.

        Audyt v6 (pkt 4): przy braku ceny choćby jednej otwartej pozycji
        equity = None — ŻADNA liczba nie udaje prawdziwej wyceny. Wcześniej
        zwracana była sama gotówka (pozycja wyceniona na 0), co w raporcie
        dało fikcyjną stratę 17 343,75 USD, a gdy istniała starsza wycena —
        jej wartość jako bieżąca. Ostatnia kompletna wycena jest dostępna
        wyłącznie osobno jako last_complete_equity (z as_of = jej czas,
        stale=True) i NIE wolno jej publikować jako bieżącego equity.
        NIGDY nie podstawiamy avg_price za cenę.
        """
        pf = self.get_portfolio(pid)
        if not pf:
            return {"equity": None, "cash": 0.0, "complete": False,
                    "missing": [], "stale": True, "as_of": None,
                    "last_complete_equity": None}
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
                    "missing": [], "stale": False, "as_of": db.now(),
                    "last_complete_equity": f(q_money(eq))}
        last = self._last_complete_valuation(pid)
        db.log_audit(self.conn, "valuation", False,
                     {"portfolio": pid, "missing_prices": missing,
                      "note": "wycena niekompletna — equity=None (audyt v6)"})
        return {"equity": None, "cash": pf["cash"], "complete": False,
                "missing": missing, "stale": True,
                "as_of": last["ts"] if last is not None else None,
                "last_complete_equity": last["equity"] if last is not None else None}

    def equity_value(self, pid, prices):
        """Liczba equity albo None przy niekompletnej wycenie (audyt v6)."""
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

        Audyt v6 (pkt 4) — wybór udokumentowany: przy niekompletnej
        wycenie NIE zapisujemy nic — ani do equity_snapshots, ani do
        valuations. Wcześniej valuations dostawał wiersz complete=0 z
        liczbą = sama gotówka, którą część czytelników (raport/API)
        mogła wziąć za wycenę; equity=None nie da się też uczciwie
        zapisać w kolumnie REAL NOT NULL. Brak wiersza + wpis audit_log
        z equity() to jawny sygnał niekompletności."""
        val = self.equity(pid, prices)
        if not val["complete"]:
            self.conn.commit()
            return val
        self.conn.execute(
            "INSERT OR REPLACE INTO valuations VALUES (?,?,?,?,?,?)",
            (pid, db.now(), val["equity"], val["cash"],
             1, json.dumps(val["missing"])))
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
            # Audyt v6 (pkt 3): precyzja giełdy PRZED wykonaniem — cena
            # referencyjna w dół do tick size, ilość w dół do step size;
            # ilość/notional poniżej minimum = jawne odrzucenie, nie dust.
            prec = precision_mod.get_precision(symbol)
            price = float(precision_mod.floor_to_tick(D(price), prec))
            if price <= 0:
                return reject(f"cena po normalizacji do tick {prec.tick_size} = 0")
            if qty is not None:
                qty_norm = precision_mod.floor_to_step(D(qty), prec)
                if qty_norm <= 0:
                    return reject(
                        f"qty {qty} poniżej step size {prec.step_size} "
                        f"dla {symbol} (min_qty {prec.min_qty}) — "
                        f"precision: odrzucenie zamiast dust")
                qty = float(qty_norm)
            if notional is not None and D(notional) < D(prec.min_notional):
                return reject(
                    f"notional {notional} poniżej min_notional "
                    f"{prec.min_notional} dla {symbol} — precision")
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
                # Audyt v4 (P0-1): NIE przycinamy już zlecenia przed
                # planowaniem po cenie referencyjnej i NIE liczymy limitu
                # od historycznej wyceny ani od avg_price. Limit ekspozycji
                # jest egzekwowany na OSTATECZNYM planie fills (po
                # plan_fills / planie legacy), z rzeczywistą ceną wykonania
                # (VWAP), prowizjami i bieżącym equity — patrz
                # _enforce_plan_position_limit wywoływane za planem.
                pass
            # Audyt v4 (P0-4): książka (jawna albo od providera) musi
            # dotyczyć TEGO zlecenia — inny symbol/giełda = REJECTED.
            if book is not None:
                mismatch = _book_mismatch(book, symbol, exchange)
                if mismatch is not None:
                    return reject(mismatch)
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
            # Audyt v6 (pkt 3): ostateczna bramka precyzji — każdy fill
            # (orderbook, legacy, przycięcia) normalizowany do step/tick;
            # fill poniżej min_qty/min_notional jest ODRZUCANY z planu,
            # nigdy wykonywany jako dust.
            plan, gate_reason = self._precision_gate(symbol, plan)
            if gate_reason is not None:
                return reject(gate_reason)
            if not plan or not plan["fills"]:
                return reject("brak realizacji po bramce precision "
                              "(wszystkie fille poniżej min_notional/step)")
            if side == "BUY":
                # Audyt v4 (P0-1): limit ekspozycji na OSTATECZNYM planie.
                plan, limit_reason = self._enforce_plan_position_limit(
                    pid, pf, symbol, plan)
                if limit_reason is not None:
                    return reject(limit_reason)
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

    # ------------------------------------------------------------ limit ekspozycji (audyt v4, P0-1)
    def _position_limit_pct(self, pf):
        try:
            rules = json.loads(pf["risk_rules"] or "{}")
            if not isinstance(rules, dict):
                rules = {}
        except Exception:
            rules = {}
        pct = rules.get("max_position_pct")
        return D(str(pct)) if pct is not None else D(str(config.MAX_POSITION_PCT))

    def _enforce_plan_position_limit(self, pid, pf, symbol, plan):
        """Egzekwuje limit ekspozycji na GOTOWYM planie fills (audyt v4, P0-1).

        Zwraca (plan, None) — plan ewentualnie przycięty do statusu PARTIAL —
        albo (None, powód) przy odrzuceniu.

        Zasada: wartość pozycji w symbolu po zakupie, liczona po RZECZYWISTEJ
        cenie wykonania planu (VWAP), plus prowizje nowych filli, nie może
        przekroczyć max_position_pct * bieżące equity. Bieżące equity =
        gotówka portfela + istniejąca pozycja w TYM symbolu wyceniona po
        VWAP planu. Świadomie NIE używamy: historycznej (ostatniej kompletnej)
        wyceny — może być nieaktualna — ani avg_price jako ceny zastępczej.
        Pozycje w innych symbolach nie mają bieżącej ceny w execute, więc
        nie są wliczane do equity: limit jest wtedy niższy, nigdy wyższy
        niż z pełnej bieżącej wyceny (kierunek bezpieczny)."""
        fills = plan["fills"]
        total_qty = sum((D(fl["qty"]) for fl in fills), D(0))
        total_gross = sum((D(fl["gross"]) for fl in fills), D(0))
        if total_qty <= 0:
            return plan, None
        vwap = total_gross / total_qty
        pos = self.get_position(pid, symbol)
        held_qty = D(pos["qty"]) if pos else D(0)
        held_value = held_qty * vwap
        equity_now = D(pf["cash"]) + held_value
        pct = self._position_limit_pct(pf)
        limit_value = pct * equity_now
        # maksymalny łączny koszt (gross + prowizje) nowych filli
        budget = limit_value - held_value
        if budget < D(str(config.MIN_ORDER_USD)):
            return None, (
                f"limit ekspozycji: pozycja {symbol} po VWAP planu "
                f"{q_money(vwap)} warta {q_money(held_value)} USD przy limicie "
                f"{float(pct):.0%} x equity {q_money(equity_now)} = "
                f"{q_money(limit_value)} USD — brak miejsca na zakup "
                f"(zostało {q_money(budget)} USD)")
        kept, remaining, trimmed = [], budget, False
        for fl in fills:
            gross, fee = D(fl["gross"]), D(fl["fee"])
            cost = gross + fee
            if cost <= remaining:
                kept.append(fl)
                remaining -= cost
                continue
            trimmed = True
            if remaining <= 0:
                break
            # częściowy fill na tym poziomie; stawka prowizji z samego filla
            # (działa dla planu order book i legacy bez zgadywania modelu)
            rate = (fee / gross) if gross > 0 else D(0)
            unit_cost = D(fl["price"]) * (Decimal(1) + rate)
            if unit_cost <= 0 or D(fl["qty"]) <= 0:
                break
            # Audyt v6 (pkt 3): przycięcie do step size symbolu (nie Q8) —
            # to ta resztka generowała fille-dust typu 0,00000008 ADA.
            prec = precision_mod.get_precision(symbol)
            take = precision_mod.floor_to_step(remaining / unit_cost, prec)
            if take <= 0:
                break
            if take > D(fl["qty"]):
                take = D(fl["qty"])
            gross2 = q_money(take * D(fl["price"]))
            fee2 = q_money(gross2 * rate)
            while gross2 + fee2 > remaining and take > 0:
                take -= D(prec.step_size)
                gross2 = q_money(take * D(fl["price"]))
                fee2 = q_money(gross2 * rate)
            if take <= 0:
                break
            ok, _why = precision_mod.fill_ok(take, D(fl["price"]), prec)
            if not ok:
                break  # resztka poniżej min_qty/min_notional — nie wykonywać
            slip2 = q_money(D(fl["slippage"]) * take / D(fl["qty"]))
            kept.append({**fl, "qty": q_qty(take), "gross": gross2,
                         "fee": fee2, "slippage": slip2})
            remaining -= gross2 + fee2
            break
        if not kept:
            return None, (
                f"limit ekspozycji: brak miejsca na zakup {symbol} "
                f"(limit {float(pct):.0%} x equity {q_money(equity_now)} = "
                f"{q_money(limit_value)} USD, pozycja {q_money(held_value)} USD)")
        if trimmed:
            new_qty = sum((D(fl["qty"]) for fl in kept), D(0))
            new_gross = sum((D(fl["gross"]) for fl in kept), D(0))
            plan = {**plan, "fills": kept, "status": "PARTIAL",
                    "vwap": float(q_price(new_gross / new_qty)) if new_qty > 0 else 0.0,
                    "filled_qty": float(new_qty)}
            if plan.get("unfilled_qty") is not None:
                plan["unfilled_qty"] = float(
                    D(str(plan["unfilled_qty"])) + (total_qty - new_qty))
        return plan, None

    def _precision_gate(self, symbol, plan):
        """Audyt v6 (pkt 3): bramka precyzji na gotowym planie filli.

        Każdy fill: qty w dół do step size, cena w dół do tick size,
        gross/fee przeliczone proporcjonalnie. Fill, który po
        normalizacji nie spełnia min_qty/min_notional, jest usuwany
        z planu (resztka partial fill nie jest wykonywana jako dust).
        Zwraca (plan, None) albo (None, powód), gdy plan był pusty /
        wszystkie fille odpadły z powodu precyzji."""
        prec = precision_mod.get_precision(symbol)
        kept, dropped = [], False
        for fl in plan["fills"]:
            q0, p0 = D(fl["qty"]), D(fl["price"])
            q = precision_mod.floor_to_step(q0, prec)
            p = precision_mod.floor_to_tick(p0, prec)
            ok, _why = precision_mod.fill_ok(q, p, prec)
            if not ok:
                dropped = True
                continue
            if q == q0 and p == p0:
                kept.append(fl)
                continue
            dropped = True
            gross0 = D(fl["gross"])
            rate = (D(fl["fee"]) / gross0) if gross0 > 0 else D(0)
            gross = q_money(q * p)
            kept.append({**fl, "qty": q_qty(q), "price": q_price(p),
                         "gross": gross, "fee": q_money(gross * rate),
                         "slippage": q_money(D(fl["slippage"]) * q / q0)
                         if q0 > 0 else D(0)})
        if not kept:
            return None, (f"precision: wszystkie fille {symbol} poniżej "
                          f"min_notional {prec.min_notional} / step "
                          f"{prec.step_size} — odrzucenie zamiast dust")
        if dropped:
            new_qty = sum((D(fl["qty"]) for fl in kept), D(0))
            new_gross = sum((D(fl["gross"]) for fl in kept), D(0))
            plan = {**plan, "fills": kept, "status": "PARTIAL",
                    "filled_qty": float(new_qty)}
            if new_qty > 0:
                plan["vwap"] = float(q_price(new_gross / new_qty))
        return plan, None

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
        # Audyt v6 (pkt 3): także ścieżka legacy podlega precyzji giełdy —
        # cena wykonania w dół do tick, ilości w dół do step, chunki
        # poniżej min_qty/min_notional pomijane (nie wykonywane jako dust).
        prec = precision_mod.get_precision(symbol)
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
                exec_price = precision_mod.floor_to_tick(
                    price_d * (Decimal(1) + slip), prec)
                if exec_price <= 0:
                    break
                q = precision_mod.floor_to_step(part / exec_price, prec)
                part = q_money(q * exec_price)
                fee = q_money(part * fee_rate)
                if cash_left < part + fee:
                    part = q_money(cash_left / (Decimal(1) + fee_rate))
                    fee = q_money(part * fee_rate)
                    q = precision_mod.floor_to_step(part / exec_price, prec)
                    part = q_money(q * exec_price)
                    fee = q_money(part * fee_rate)
                    if part < 1:
                        break
                ok, _why = precision_mod.fill_ok(q, exec_price, prec)
                if not ok:
                    continue  # chunk-dust: pomijamy, nie wykonujemy
                cash_left -= part + fee
                fills.append({"qty": q, "price": exec_price, "gross": part,
                              "fee": fee, "slippage": q_money(part * slip)})
            status = "FILLED" if fills else "REJECTED"
            return {"fills": fills, "status": status}
        pos = self.get_position(pid, symbol)
        if not pos or D(pos["qty"]) <= 0:
            return None
        sell_qty = D(pos["qty"]) if qty is None else min(D(qty), D(pos["qty"]))
        sell_qty = precision_mod.floor_to_step(sell_qty, prec)
        if sell_qty <= 0:
            return None
        total = sell_qty * price_d
        for frac in self._chunks(float(total)):
            q = precision_mod.floor_to_step(sell_qty * D(str(frac)), prec)
            exec_price = precision_mod.floor_to_tick(
                price_d * (Decimal(1) - slip), prec)
            if exec_price <= 0:
                break
            gross = q_money(q * exec_price)
            fee = q_money(gross * fee_rate)
            ok, _why = precision_mod.fill_ok(q, exec_price, prec)
            if not ok:
                continue  # chunk-dust: pomijamy, nie wykonujemy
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
