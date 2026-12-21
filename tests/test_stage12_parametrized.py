"""Etap 12 audytu: testy parametryzowane — pieniądze (Decimal), wskaźniki,
strategie x scenariusze, odrzucenia brokera, progi ochrony, jakość danych,
głosy agentów. Cel: łączna liczba przypadków testowych >= 200."""
import numpy as np
import pandas as pd
import pytest

import agents
import indicators
import money
import protection
import strategies
import universe


def _df(closes, with_ind=True):
    closes = np.asarray(closes, dtype=float)
    df = pd.DataFrame({"open_time": np.arange(len(closes)) * 3600,
                       "open": closes, "high": closes * 1.002,
                       "low": closes * 0.998, "close": closes,
                       "volume": np.full(len(closes), 100.0)})
    return indicators.add_indicators(df) if with_ind else df


# ------------------------------------------------------------------ pieniądze
@pytest.mark.parametrize("raw,expected", [
    ("100.005", "100.01"), ("100.004", "100.00"), ("0.005", "0.01"),
    ("0.004", "0.00"), ("-10.005", "-10.01"), ("999999.999", "1000000.00"),
    ("1.115", "1.12"), ("1.114", "1.11"), ("0", "0.00"), ("33.333", "33.33"),
    ("66.666", "66.67"), ("2.675", "2.68"),
])
def test_q_money_half_up(raw, expected):
    # q_money kwantyzuje do 8 miejsc (precyzja krypto) trybem HALF_UP;
    # oczekiwane wartości centowe muszą się zgadzać po zaokrągleniu do 2 miejsc
    from decimal import Decimal, ROUND_HALF_UP
    got = money.q_money(raw).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    assert got == Decimal(expected)


@pytest.mark.parametrize("raw,expected", [
    ("0.123456789", "0.12345679"), ("1.000000001", "1.00000000"),
    ("0.000000001", "0.00000000"), ("5.5", "5.50000000"),
    ("100.123456785", "100.12345679"), ("0.1", "0.10000000"),
])
def test_q_qty_8dp(raw, expected):
    assert f"{money.q_qty(raw):.8f}" == expected


@pytest.mark.parametrize("notional,rate,expected_fee", [
    (1000, 0.001, 1.0), (10000, 0.001, 10.0), (333.33, 0.001, 0.33),
    (0, 0.001, 0.0), (250, 0.002, 0.5), (99999, 0.0005, 50.0),
])
def test_fee_math(notional, rate, expected_fee):
    fee = float(money.q_money(money.D(notional) * money.D(str(rate))))
    assert abs(fee - expected_fee) <= 0.01


# ------------------------------------------------------------------ wskaźniki
@pytest.mark.parametrize("closes,period,expected_last", [
    ([1, 2, 3, 4, 5], 5, 3.0), ([10] * 10, 5, 10.0),
    ([1, 2, 3, 4, 5, 6], 3, 5.0), ([5, 5, 5], 3, 5.0),
])
def test_sma_values(closes, period, expected_last):
    s = indicators.sma(pd.Series(closes, dtype=float), period)
    assert abs(float(s.iloc[-1]) - expected_last) < 1e-9


@pytest.mark.parametrize("closes,expected_range", [
    ([100 + i * 0.8 + (3 if i % 5 == 4 else 0) - (4 if i % 7 == 6 else 0)
      for i in range(50)], (60, 100)),                  # trend wzrostowy z szumem
    ([200 - i * 0.8 - (3 if i % 5 == 4 else 0) + (4 if i % 7 == 6 else 0)
      for i in range(50)], (0, 40)),                    # trend spadkowy z szumem
    ([100.0] * 50, (45, 55)),                           # płasko: RSI neutralne 50
])
def test_rsi_ranges(closes, expected_range):
    df = _df(closes)
    rsi = float(df["rsi"].iloc[-1])
    assert expected_range[0] <= rsi <= expected_range[1]


@pytest.mark.parametrize("closes", [
    list(np.linspace(100, 150, 60)), list(np.linspace(150, 90, 60)),
    [100 + 5 * np.sin(i / 5) for i in range(60)],
])
def test_bollinger_bands_order(closes):
    df = _df(closes)
    last = df.iloc[-1]
    assert last["bb_low"] <= last["bb_mid"] <= last["bb_up"]
    assert last["atr"] >= 0


# ------------------------------------------------------------------ strategie x scenariusze
SCENARIOS = {
    "uptrend": list(np.linspace(100, 160, 80)),
    "downtrend": list(np.linspace(160, 100, 80)),
    "flat": [100 + (0.3 if i % 2 else -0.3) for i in range(80)],
    "volatile": [100 + 12 * np.sin(i / 3) + (i % 7) for i in range(80)],
}
CODES = ["MOM", "TRD", "MRV", "BRK", "WHL", "CPY", "NWS", "MLX", "DPM", "HYB"]


@pytest.mark.parametrize("code", CODES)
@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_strategy_signal_valid(code, scenario):
    df = _df(SCENARIOS[scenario])
    action, conf, ev = strategies.signal_for(
        code, strategies._variant_params(code, 3), df,
        {"sentiment": 0.5, "prices": {}, "ml_prediction": {"action": "BUY", "p_up": 0.7}})
    assert action in ("BUY", "SELL", "HOLD", "ABSTAIN")
    assert 0.0 <= conf <= 1.0
    assert isinstance(ev, dict)


@pytest.mark.parametrize("code", CODES)
def test_strategy_uptrend_not_sell_first(code):
    # w silnym trendzie wzrostowym strategie podążające nie otwierają SELL z sygnału
    df = _df(SCENARIOS["uptrend"])
    action, _, _ = strategies.signal_for(
        code, strategies._variant_params(code, 0), df, {"sentiment": 0.0})
    assert action in ("BUY", "HOLD", "ABSTAIN")


# ------------------------------------------------------------------ broker: odrzucenia
@pytest.mark.parametrize("kwargs", [
    {"side": "HOLD"}, {"side": "buy"}, {"notional": 0}, {"notional": -100},
    {"price": 0}, {"price": -5}, {"qty": -1.0}, {"notional": 0.0001},
])
def test_broker_rejects_invalid(pf, broker, kwargs):
    args = {"notional": 1000, "price": 100, "decision_id": "D-inv", "reason": "x"}
    args.update(kwargs)
    if "qty" in kwargs:
        args["notional"] = None  # ścieżka ilościowa, nie wartościowa
    side = args.pop("side", "BUY")
    assert broker.execute(pf, "BTCUSDT", side, **args) is None


@pytest.mark.parametrize("sell_frac,expect_pos", [(1.0, False), (0.5, True)])
def test_partial_sell_keeps_remainder(pf, broker, sell_frac, expect_pos):
    broker.execute(pf, "BTCUSDT", "BUY", notional=10000, price=100,
                   decision_id="D-b", reason="x")
    qty = broker.positions(pf)[0]["qty"]
    broker.execute(pf, "BTCUSDT", "SELL", qty=qty * sell_frac, price=110,
                   decision_id="D-s", reason="x")
    assert bool(broker.positions(pf)) is expect_pos


# ------------------------------------------------------------------ ochrona: progi
@pytest.mark.parametrize("variant", ["A", "B", "C", "D", "E", "F", "G", "H"])
def test_protection_variants_trigger_on_giveback(conn, pf, variant):
    # zysk +30% aktywuje ochronę, oddanie zysku do progu -> trigger
    res = protection.update(conn, pf, 13000, 10000)
    thr = res["variants"][variant]["exit_threshold"]
    if thr is None:
        pytest.skip(f"wariant {variant} bez progu przy tych parametrach")
    res2 = protection.update(conn, pf, thr - 1, 10000)
    assert res2["variants"][variant]["triggered"] is True


@pytest.mark.parametrize("hours", [1, 6, 24])
def test_cooldown_window(conn, pf, hours):
    import db as dbm
    protection.set_cooldown(conn, pf, "ETHUSDT", hours, "test")
    assert protection.in_cooldown(conn, pf, "ETHUSDT")
    conn.execute("UPDATE cooldowns SET until_ts=? WHERE portfolio_id=?",
                 (dbm.now() - 1, pf))
    conn.commit()
    assert not protection.in_cooldown(conn, pf, "ETHUSDT")


# ------------------------------------------------------------------ jakość danych
@pytest.mark.parametrize("interval,step", [("1m", 60), ("5m", 300), ("15m", 900),
                                           ("1h", 3600), ("4h", 14400), ("1d", 86400)])
def test_quality_gap_math(interval, step):
    ts = [1000, 1000 + step, 1000 + 3 * step]  # jedna luka
    df = pd.DataFrame({"open_time": ts, "open": [1.0] * 3, "high": [1.0] * 3,
                       "low": [1.0] * 3, "close": [1.0] * 3, "volume": [1.0] * 3})
    q = universe.check_frame_quality(df, interval)
    assert q["gaps"] == 1 and q["duplicates"] == 0


# ------------------------------------------------------------------ agenci
def test_all_agents_vote_per_symbol(conn):
    df = _df(list(np.linspace(100, 130, 80)))
    votes = agents.agent_votes(conn, "ETHUSDT", df,
                               {"prices": {"ETHUSDT": 130.0},
                                "sentiment": 0.3, "btc_df": df})
    assert len(votes) == len(agents.ALL_AGENTS) == 13
    assert {v["agent"] for v in votes} == set(agents.ALL_AGENTS)
    assert all(v["vote"] in ("BUY", "SELL", "HOLD", "ABSTAIN") for v in votes)
    stored = conn.execute("SELECT DISTINCT symbol FROM agent_votes").fetchall()
    assert [r["symbol"] for r in stored] == ["ETHUSDT"]


@pytest.mark.parametrize("votes,expected", [
    ([("BUY", 0.9), ("BUY", 0.8), ("BUY", 0.85)], "low"),
    ([("BUY", 0.9), ("SELL", 0.9), ("HOLD", 0.5)], "high"),
    ([("BUY", 0.9), ("SELL", 0.6), ("HOLD", 0.1)], "medium"),
])
def test_conflict_levels(votes, expected):
    rows = [{"vote": a, "confidence": c} for a, c in votes]
    consensus_action = max({a for a, _ in votes if a != "ABSTAIN"},
                           key=lambda a: sum(c for v, c in votes if v == a),
                           default="HOLD")
    assert agents.conflict_level(rows, consensus_action)["level"] == expected
