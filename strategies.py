"""AI QUANT LAB (rozdz. 23) — dokładnie 100 wariantów strategii w 10 rodzinach po 10.

Każdy wariant: niezależne parametry, pozycje, historia, wyniki, reguły ryzyka,
identyfikator wersji (np. 'MOM-001 v1'), baza decyzji, statystyki skuteczności.
Wszystkie korzystają ze WSPÓŁDZIELONEGO strumienia danych (Market Data Engine).
Sygnały: wskaźniki techniczne; rodziny Whale/Copy/News = heurystyki na dostępnych
danych (wolumen, funding, sentyment RSS). ML: regresja logistyczna (numpy/sklearn).
"""
import json

import numpy as np

import config
import db
import indicators

FAMILIES = [
    ("MOM", "Momentum", 1, 10),
    ("TRD", "Trend Following", 11, 20),
    ("MRV", "Mean Reversion", 21, 30),
    ("BRK", "Breakout", 31, 40),
    ("WHL", "Whale Tracking", 41, 50),
    ("CPY", "Copy Trading", 51, 60),
    ("NWS", "News & Sentiment", 61, 70),
    ("MLX", "Machine Learning", 71, 80),
    ("DPM", "Dynamic Portfolio Management", 81, 90),
    ("HYB", "Hybrid AI Strategies", 91, 100),
]

BASE_RISK = {"max_position_pct": 0.20, "stop_loss_pct": 0.08,
             "trail_pct": 0.05, "max_positions": 3}


def _variant_params(code, idx):
    """Deterministyczna parametryzacja wariantu wewnątrz rodziny (idx 0..9)."""
    j = idx  # 0..9
    if code == "DEF":
        # rodzina defensywna nie ma 10 wariantów labu — jedna parametryzacja
        return defensive_params()
    common = {"symbol_pool": config.CRYPTO_SYMBOLS[: 3 + (j % 6)]}
    if code == "MOM":
        return {**common, "ema_fast": 5 + j, "ema_slow": 20 + 3 * j,
                "rsi_max": 75 - j, "min_momentum": 0.002 * (j + 1)}
    if code == "TRD":
        return {**common, "ema_fast": 10 + 2 * j, "ema_slow": 50 + 5 * j,
                "use_macd": j % 2 == 0, "adx_like_min": 0.001 * j}
    if code == "MRV":
        return {**common, "bb_period": 14 + j, "bb_k": 1.5 + 0.15 * j,
                "rsi_buy": 25 + j, "rsi_sell": 70 - j}
    if code == "BRK":
        return {**common, "donchian": 14 + 2 * j, "vol_mult": 1.1 + 0.15 * j,
                "atr_mult": 1.5 + 0.2 * j}
    if code == "WHL":
        return {**common, "vol_spike": 1.8 + 0.25 * j, "funding_max": 0.0005 + 0.0002 * j,
                "candle_body_min": 0.01 + 0.003 * j}
    if code == "CPY":
        return {**common, "leader": ["MOM", "TRD", "BRK", "MRV", "WHL"][j % 5],
                "lag_bars": j % 3, "copy_weight": 0.5 + 0.05 * j}
    if code == "NWS":
        return {**common, "sentiment_buy": 0.15 + 0.06 * j, "sentiment_sell": -0.15 - 0.06 * j,
                "confirm_rsi": j % 2 == 0}
    if code == "MLX":
        return {**common, "lookback": 60 + 12 * j, "threshold": 0.55 + 0.03 * j,
                "horizon": 4 + (j % 4)}
    if code == "DPM":
        return {**common, "rebalance_bars": 24 + 12 * j, "method": j % 4,
                "target_vol": 0.01 + 0.002 * j}
    return {**common, "mix": [("MOM", 0.4), ("MRV", 0.3), ("BRK", 0.3)] if j % 2 == 0
            else [("TRD", 0.5), ("WHL", 0.25), ("NWS", 0.25)],
            "agree_min": 1 + (j % 2), "ema_fast": 8 + j, "ema_slow": 24 + 2 * j,
            "rsi_buy": 30 + j, "donchian": 18 + j, "vol_spike": 2.0 + 0.2 * j}


def defensive_params():
    """Parametry rodziny DEF (Cash / Defensive) — audyt v6 pkt 1.

    OSOBNA parametryzacja, NIE _variant_params("MRV", ...): DEF nie jest
    wariantem Mean Reversion. Logika (patrz _def_signal): kupowanie
    głębokich dołków WYŁĄCZNIE wewnątrz długoterminowego trendu
    wzrostowego, przy niskiej zmienności; wyjście przy umiarkowanym
    odbiciu albo po czasie (max_hold_hours egzekwowane w portfolios).
    """
    return {"symbol_pool": ["BTCUSDT", "ETHUSDT"],  # tylko najbardziej płynne
            "rsi_buy": 28.0,        # głębokie wyprzedanie (MRV kupuje już ~<41)
            "rsi_exit": 55.0,       # umiarkowane odbicie = wyjście
            "atr_pct_max": 0.035,   # bramka zmienności: ATR/cena > 3,5% = zakaz handlu
            "trend_ema": 200,       # cena musi być nad długą średnią (kolumna ema_200)
            "max_hold_hours": 72}   # wyjście po czasie: 3 doby


def _def_signal(params, df, r, ev):
    """Sygnał DEF: jakość ponad częstotliwość. Zwraca (action, conf, ev)."""
    close = float(r["close"])
    rsi = float(r["rsi"]) if r["rsi"] is not None else 50.0
    atr_pct = (float(r["atr"] or 0.0) / close) if close > 0 else 0.0
    ema_long = float(r["ema_200"])
    ema_long_prev = float(df["ema_200"].iloc[-11]) if len(df) > 11 else ema_long
    ev.update({"rsi": rsi, "atr_pct": atr_pct, "ema_200": ema_long,
               "family": "DEF"})
    # 1) BRAMKA ZMIENNOŚCI: wysoka zmienność = brak handlu w ogóle (HOLD).
    #    MRV w tych samych warunkach kupuje spadek — DEF trzyma gotówkę.
    if atr_pct > float(params.get("atr_pct_max", 0.035)):
        ev["reason"] = "volatility_gate"
        return "HOLD", 0.3, ev
    # 2) WYJŚCIE przy umiarkowanym odbiciu (RSI z powrotem ponad próg
    #    albo cena z powrotem nad średnią Bollingera). Wyjście po czasie
    #    obsługuje warstwa portfela (zna opened_at pozycji).
    if rsi >= float(params.get("rsi_exit", 55.0)) or close >= float(r["bb_mid"]):
        ev["reason"] = "moderate_rebound_exit"
        return "SELL", 0.55, ev
    # 3) WEJŚCIE tylko przy JEDNOCZESNYM: głębokim wyprzedaniu (RSI)
    #    i cenie nad długą średnią przy średniej nierosnącej w dół
    #    (dołek w trendzie wzrostowym, NIE łapanie spadającego noża).
    trend_up = close > ema_long and ema_long >= ema_long_prev
    ev["trend_up"] = bool(trend_up)
    if trend_up and rsi <= float(params.get("rsi_buy", 28.0)):
        ev["reason"] = "deep_dip_in_uptrend"
        return "BUY", 0.55 + min(0.25, (float(params.get("rsi_buy", 28.0)) - rsi) / 100.0), ev
    ev["reason"] = "no_quality_setup"
    return "HOLD", 0.3, ev


def variant_defs():
    """Lista 100 definicji: (portfolio_id, family_code, family_name, number, params)."""
    defs = []
    for code, name, lo, hi in FAMILIES:
        for n in range(lo, hi + 1):
            defs.append((f"lab_{n:03d}", code, name, n, _variant_params(code, n - lo)))
    return defs


def ensure_lab(conn):
    """Tworzy 100 portfeli labu po 6000 USD (idempotentnie). Zwraca liczbę portfeli."""
    n = 0
    for pid, code, name, num, params in variant_defs():
        exists = conn.execute("SELECT 1 FROM portfolios WHERE id=?", (pid,)).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO portfolios(id, kind, name, family, version, params, risk_rules,"
                " initial_capital, cash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (pid, "lab", f"{name} #{num:03d}", code, f"{code}-{num:03d} v1",
                 json.dumps(params), json.dumps(BASE_RISK),
                 config.LAB_CAPITAL_EACH, config.LAB_CAPITAL_EACH, db.now()))
            n += 1
    conn.commit()
    return conn.execute("SELECT COUNT(*) c FROM portfolios WHERE kind='lab'").fetchone()["c"]


# ------------------------------------------------------------------ sygnały
def _last(df):
    return df.iloc[-1] if df is not None and len(df) else None


def signal_for(code, params, df, context=None):
    """Zwraca (action, confidence, evidence) dla ostatniej świecy df (po wskaźnikach)."""
    context = context or {}
    if df is None or len(df) < 30:
        return "HOLD", 0.0, {"reason": "za mało danych"}
    r = _last(df)
    prev = df.iloc[-2]
    close = float(r["close"])
    ev = {"close": close}

    if code == "DEF":
        return _def_signal(params, df, r, ev)

    if code in ("MOM", "TRD", "HYB"):
        ef = indicators.ema(df["close"], params.get("ema_fast", 9))
        es = indicators.ema(df["close"], params.get("ema_slow", 26))
        ev["ema_fast"], ev["ema_slow"] = float(ef.iloc[-1]), float(es.iloc[-1])
        mom = (close / float(df["close"].iloc[-11]) - 1) if len(df) > 11 else 0.0
        ev["momentum_10"] = mom
        if code == "MOM":
            if ef.iloc[-1] > es.iloc[-1] and mom > params["min_momentum"] and r["rsi"] < params["rsi_max"]:
                return "BUY", 0.6 + min(0.3, mom * 10), ev
            if ef.iloc[-1] < es.iloc[-1]:
                return "SELL", 0.6, ev
        elif code == "TRD":
            if close > r["ema_200"] and ef.iloc[-1] > es.iloc[-1]:
                return "BUY", 0.65, ev
            if close < r["ema_200"] and ef.iloc[-1] < es.iloc[-1]:
                return "SELL", 0.65, ev
        else:  # HYB: głosowanie podstrategii
            votes = []
            sub_mom = signal_for("MOM", _variant_params("MOM", 4), df, context)[0]
            sub_mrv = signal_for("MRV", _variant_params("MRV", 4), df, context)[0]
            sub_brk = signal_for("BRK", _variant_params("BRK", 4), df, context)[0]
            votes = [sub_mom, sub_mrv, sub_brk]
            ev["sub_votes"] = votes
            if votes.count("BUY") >= params.get("agree_min", 2):
                return "BUY", 0.6, ev
            if votes.count("SELL") >= 2:
                return "SELL", 0.6, ev
    elif code == "MRV":
        ev["rsi"] = float(r["rsi"])
        if close <= r["bb_low"] * 1.005 and r["rsi"] < params["rsi_buy"] + 12:
            return "BUY", 0.62, ev
        if close >= r["bb_up"] * 0.995 or r["rsi"] > params["rsi_sell"]:
            return "SELL", 0.62, ev
    elif code == "BRK":
        dc_up = float(df["dc_up"].iloc[-2]) if len(df) > 1 else np.inf
        vol_ok = float(r["volume"]) > float(r["vol_sma"] or 0) * params["vol_mult"]
        ev["dc_up_prev"], ev["vol_ok"] = dc_up, bool(vol_ok)
        if close > dc_up and vol_ok:
            return "BUY", 0.7, ev
        if close < float(df["dc_low"].iloc[-2]):
            return "SELL", 0.65, ev
    elif code == "WHL":
        # Etap 6 audytu: najpierw RZECZYWY sygnał z danych blockchain
        # (whale_events: napływ/odpływ giełd); heurystyka wolumenowa tylko
        # jako fallback, jawnie oznaczona w evidence.
        ws = context.get("whale_signal")
        if ws and ws.get("direction") in ("BUY", "SELL") and ws.get("strength", 0) >= 0.3:
            ev["whale_source"] = ws["source"]
            ev["whale_strength"] = ws["strength"]
            ev["whale_observations"] = ws["observations"]
            return ws["direction"], 0.45 + 0.45 * ws["strength"], ev
        ev["whale_source"] = "volume_heuristic_fallback"
        vol_ratio = float(r["volume"]) / (float(r["vol_sma"]) + 1e-9)
        body = abs(close - float(r["open"])) / (float(r["open"]) + 1e-9)
        funding = context.get("funding_rate")
        ev["vol_ratio"], ev["body"], ev["funding"] = vol_ratio, body, funding
        if vol_ratio > params["vol_spike"] and body > params["candle_body_min"]:
            if close > float(r["open"]) and (funding is None or funding < params["funding_max"]):
                return "BUY", 0.66, ev
            if close < float(r["open"]):
                return "SELL", 0.66, ev
    elif code == "CPY":
        # Etap 5 audytu: najpierw RZECZYWY sygnał z publicznych pozycji
        # inwestorów Hyperliquid (context['copy_signal']); dopiero gdy go brak —
        # fallback wewnętrzny, jawnie oznaczony jako internal_fallback.
        cs = context.get("copy_signal")
        if cs:
            ev["copy_source"] = cs["source"]
            ev["copy_strength"] = cs["strength"]
            ev["copy_observations"] = cs["observations"]
            if cs["direction"] in ("BUY", "SELL") and cs["strength"] >= 0.3:
                return cs["direction"], 0.4 + 0.5 * cs["strength"], ev
            return "HOLD", 0.3, ev
        leader = params["leader"]
        sub_params = _variant_params(leader, 4)
        a, c, e = signal_for(leader, sub_params, df, context)
        ev["leader"], ev["leader_action"] = leader, a
        ev["copy_source"] = "internal_fallback"
        if a in ("BUY", "SELL"):
            return a, c * params["copy_weight"] + 0.2, ev
    elif code == "NWS":
        sent = context.get("sentiment", 0.0)
        ev["sentiment"] = sent
        if sent > params["sentiment_buy"] and (not params["confirm_rsi"] or r["rsi"] < 70):
            return "BUY", 0.55 + min(0.3, sent), ev
        if sent < params["sentiment_sell"]:
            return "SELL", 0.6, ev
    elif code == "MLX":
        # Etap 7 audytu: champion z ml_engine (porównanie modeli, walk-forward);
        # ABSTAIN modelu = HOLD strategii. Legacy model tylko jako fallback.
        pred = context.get("ml_prediction")
        if pred is not None:
            ev["ml_model_version"] = pred.get("model_version")
            ev["p_up"] = pred.get("p_up")
            if pred["action"] == "BUY" and (pred.get("p_up") or 0) > params["threshold"]:
                return "BUY", float(pred["p_up"]), ev
            if pred["action"] == "SELL" and (pred.get("p_up") or 1) < 1 - params["threshold"]:
                return "SELL", 1 - float(pred["p_up"]), ev
            return "HOLD", 0.3, ev
        model = context.get("ml_model")
        if model is not None:
            feats = indicators.feature_vector(r).reshape(1, -1)
            try:
                p = float(model.predict_proba(feats)[0])
            except Exception:
                p = 0.5
            ev["p_up"] = p
            if p > params["threshold"]:
                return "BUY", p, ev
            if p < 1 - params["threshold"]:
                return "SELL", 1 - p, ev
        else:
            ev["reason"] = "model nietrenowany w tym cyklu"
    elif code == "DPM":
        # dynamiczna alokacja: trzymaj najsilniejszy trend, tnij słabe (sygnał per symbol)
        if close > r["ema_50"] and r["ema_fast"] > r["ema_slow"]:
            return "BUY", 0.55, ev
        if close < r["ema_50"]:
            return "SELL", 0.55, ev
    return "HOLD", 0.3, ev


def train_ml_model(df, horizon=4):
    """Trenuje regresję logistyczną na cechach wskaźników (rozdz. 23: ML 71-80)."""
    if df is None or len(df) < 80:
        return None
    X, y = [], []
    fut = df["close"].shift(-horizon)
    for i in range(30, len(df) - horizon):
        X.append(indicators.feature_vector(df.iloc[i]))
        y.append(1 if fut.iloc[i] > df["close"].iloc[i] else 0)
    if len(X) < 40:
        return None
    model = indicators.NumpyLogistic()
    model.fit(np.array(X), np.array(y))
    return model
