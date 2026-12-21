"""Moduły analityczne: Early Opportunity Detector (rozdz. 27), Detektor Manipulacji
(rozdz. 28), Crash Risk Engine (rozdz. 31) i Global Market Intelligence (rozdz. 29).

Wspólna zasada: score to SYGNAŁ/PRZESŁANKA, nie dowód ani prawdopodobieństwo.
Każdy wynik zapisuje składniki, źródła, horyzont i niepewność do tabeli signals.
"""
import numpy as np

import config
import db
import market_data


# ------------------------------------------------------------ rozdz. 27: okazje
def opportunity_score(conn, symbol, df, depth=None, funding=None, known_symbols=None):
    """Opportunity Score 0-100 z jawnymi składnikami. Score != prawdopodobieństwo."""
    if df is None or len(df) < 30:
        return None
    r = df.iloc[-1]
    comp = {}
    vol_ratio = float(r["volume"]) / (float(r["vol_sma"]) + 1e-9)
    comp["volume_anomaly"] = float(np.clip((vol_ratio - 1.0) * 18, 0, 25))       # 0-25
    ret = float(df["close"].pct_change().iloc[-6:].sum())
    comp["accumulation"] = float(np.clip(12 - abs(ret) * 160, 0, 15)) if vol_ratio > 1.2 else 3.0
    imb = (depth or {}).get("imbalance", 0.0)
    comp["order_book"] = float(np.clip((imb + 0.3) * 12, 0, 15))                  # 0-15
    fr = (funding or {}).get("funding_rate")
    comp["funding"] = float(np.clip(10 - abs((fr or 0.0)) * 8000, 0, 12))         # niski |funding| = brak przegrzania
    oi = (funding or {}).get("open_interest")
    comp["open_interest"] = 6.0 if oi else 0.0
    trend = 1.0 if float(r["close"]) > float(r["ema_50"]) else 0.0
    comp["sector_relative"] = float(8 * trend + (4 if float(r["rsi"]) < 60 else 0))
    is_new = 1.0 if (known_symbols is not None and symbol not in known_symbols) else 0.0
    comp["new_listing"] = float(7 * is_new)
    comp["social_news"] = 5.0  # neutralnie, gdy brak danych social w cyklu
    score = round(sum(comp.values()), 1)
    payload = {
        "score": score, "components": {k: round(v, 2) for k, v in comp.items()},
        "sources": ["binance_klines", "binance_depth", "binance_fapi"],
        "horizon": "4h-3d", "uncertainty": "wysoka" if vol_ratio > 3 else "średnia",
        "false_signal_risk": "podwyższone" if score > 75 else "standardowe",
        "note": "Score 0-100 to miara siły sygnałów, NIE prawdopodobieństwo wzrostu.",
    }
    db.log_signal(conn, "opportunity", symbol, score, payload)
    conn.commit()
    return payload


# ------------------------------------------------------------ rozdz. 28: manipulacje
def manipulation_risk(conn, symbol, df, depth=None):
    """Risk Score 0-100. Anomalia = przesłanka ryzyka, NIE dowód manipulacji."""
    if df is None or len(df) < 30:
        return None
    r = df.iloc[-1]
    comp = {}
    vol_ratio = float(r["volume"]) / (float(r["vol_sma"]) + 1e-9)
    comp["volume_anomaly"] = float(np.clip((vol_ratio - 1.5) * 12, 0, 25))
    jump = abs(float(r["ret_1"] or 0))
    comp["pump_dump_pattern"] = float(np.clip((jump - 0.03) * 300, 0, 20)) if vol_ratio > 2 else 0.0
    spread = (depth or {}).get("spread_pct", 0.05)
    comp["liquidity_risk"] = float(np.clip(spread * 60, 0, 20))
    imb = abs((depth or {}).get("imbalance", 0.0))
    comp["spoofing_like_imbalance"] = float(np.clip((imb - 0.6) * 40, 0, 15))
    rets = df["close"].pct_change().iloc[-24:]
    churn = float((rets.abs() > 0.01).sum())
    comp["wash_like_churn"] = float(np.clip((churn - 8) * 1.2, 0, 10))
    wick = (float(r["high"]) - float(r["low"])) / (float(r["close"]) + 1e-9)
    comp["false_breakout_wicks"] = float(np.clip((wick - 0.04) * 120, 0, 10))
    score = round(sum(comp.values()), 1)
    payload = {"score": score, "components": {k: round(v, 2) for k, v in comp.items()},
               "note": "Wykryte anomalie to przesłanki ryzyka, nie dowód manipulacji.",
               "defensive_reject_threshold": 70}
    db.log_signal(conn, "manipulation", symbol, score, payload)
    conn.commit()
    return payload


# ------------------------------------------------------------ rozdz. 31: crash risk
CRASH_BANDS = [(20, "niskie"), (40, "umiarkowane"), (60, "podwyższone"),
               (80, "wysokie"), (100, "krytyczne")]

# reakcje portfela papierowego per pasmo (rozdz. 31)
CRASH_ACTIONS = {
    "niskie": {"allow_buys": True, "exposure_cap": 1.0, "protection_boost": 0.0},
    "umiarkowane": {"allow_buys": True, "exposure_cap": 0.8, "protection_boost": 0.05},
    "podwyższone": {"allow_buys": True, "exposure_cap": 0.5, "protection_boost": 0.10},
    "wysokie": {"allow_buys": False, "exposure_cap": 0.3, "protection_boost": 0.15},
    "krytyczne": {"allow_buys": False, "exposure_cap": 0.0, "protection_boost": 0.25},
}


def crash_band(score):
    for limit, name in CRASH_BANDS:
        if score <= limit:
            return name
    return "krytyczne"


def crash_risk(conn, market, depths=None, stable_share=None, prev_share=None):
    """Crash Risk Score 0-100 ze składników: zmienność, korelacje, spread/głębokość,
    przepływy stablecoinów. Zwraca (score, pasmo, payload)."""
    depths = depths or {}
    comp = {}
    vols, rets = [], {}
    for sym, df in market.items():
        if df is not None and len(df) > 25:
            v = float(df["volatility"].iloc[-1] or 0)
            vols.append(v)
            rets[sym] = df["close"].pct_change().iloc[-48:].values
    avg_vol = float(np.mean(vols)) if vols else 0.0
    comp["volatility_spike"] = float(np.clip(avg_vol * 900, 0, 30))
    if len(rets) >= 3:
        keys = list(rets)
        cors = []
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                a, b = rets[keys[i]], rets[keys[j]]
                n = min(len(a), len(b))
                if n > 10 and np.std(a[-n:]) > 0 and np.std(b[-n:]) > 0:
                    cors.append(np.corrcoef(a[-n:], b[-n:])[0, 1])
        avg_cor = float(np.nanmean(cors)) if cors else 0.0
    else:
        avg_cor = 0.0
    comp["correlation_surge"] = float(np.clip((avg_cor - 0.5) * 40, 0, 25))
    spreads = [d.get("spread_pct", 0.05) for d in depths.values()] or [0.05]
    comp["spread_depth_stress"] = float(np.clip(np.mean(spreads) * 120, 0, 20))
    if stable_share is not None and prev_share is not None:
        comp["stablecoin_inflow"] = float(np.clip((stable_share - prev_share) * 30, 0, 15))
    else:
        comp["stablecoin_inflow"] = 5.0
    drops = [float(df["close"].pct_change().iloc[-1] or 0) for df in market.values() if len(df)]
    comp["selloff_momentum"] = float(np.clip(-np.mean(drops) * 300, 0, 10)) if drops else 0.0
    score = round(float(np.clip(sum(comp.values()), 0, 100)), 1)
    band = crash_band(score)
    payload = {"score": score, "band": band,
               "components": {k: round(v, 2) for k, v in comp.items()},
               "actions": CRASH_ACTIONS[band],
               "avg_volatility": avg_vol, "avg_correlation": round(avg_cor, 3)}
    db.log_signal(conn, "crash", "MARKET", score, payload)
    conn.commit()
    return score, band, payload


# ------------------------------------------------------------ rozdz. 29: global intel
def global_intelligence(conn, crypto, macro, stable):
    """Korelacje krypto vs makro z lagami, rotacja BTC->ETH->alty, tryb risk-on/off."""
    out = {"correlations": {}, "rotation": {}, "regime": "unknown"}
    btc = crypto.get("BTCUSDT")
    if btc is not None and len(btc) > 60:
        btc_ret = btc["close"].pct_change().dropna().values[-120:]
        for ticker, df in macro.items():
            if df is None or len(df) < 30:
                continue
            m_ret = df["close"].pct_change().dropna().values
            for lag in (0, 1, 3):
                n = min(len(btc_ret), len(m_ret)) - lag
                if n > 20:
                    c = np.corrcoef(btc_ret[-n:], m_ret[lag:lag + n] if lag else m_ret[-n:])[0, 1]
                    out["correlations"][f"BTC_vs_{ticker}_lag{lag}"] = round(float(c), 3)
    def ret(df, n):
        return float(df["close"].iloc[-1] / df["close"].iloc[-n] - 1) if df is not None and len(df) > n else 0.0
    r_btc, r_eth = ret(btc, 24 * 7), ret(crypto.get("ETHUSDT"), 24 * 7)
    alts = [ret(crypto[s], 24 * 7) for s in config.CRYPTO_SYMBOLS[2:] if s in crypto]
    r_alt = float(np.mean(alts)) if alts else 0.0
    out["rotation"] = {"btc_7d": round(r_btc, 4), "eth_7d": round(r_eth, 4),
                       "alts_7d_mean": round(r_alt, 4),
                       "phase": ("altseason" if r_alt > r_eth > r_btc else
                                 "eth" if r_eth > r_btc else "btc")}
    if stable:
        out["stablecoin_share_pct"] = stable.get("stablecoin_share_pct")
    vix = macro.get("^VIX")
    vix_last = float(vix["close"].iloc[-1]) if vix is not None and len(vix) else None
    spx_trend = ret(macro.get("^GSPC"), 20)
    out["vix"] = vix_last
    out["regime"] = ("risk-on" if (vix_last or 20) < 20 and spx_trend > 0 else
                     "risk-off" if (vix_last or 20) > 28 or spx_trend < -0.03 else "neutral")
    db.log_signal(conn, "global_intel", "MARKET", None, out)
    conn.commit()
    return out
