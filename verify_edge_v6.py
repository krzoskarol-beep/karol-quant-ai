"""WERYFIKACJA RENTOWNOSCI (Audyt v6, zad. 6) + ABLACJA (zad. 7).

Rozszerza verify_edge_v5.py o analityke statystyczna i walidacje na
NIEWYKORZYSTANYCH danych. Paper trading only; dane publiczne Binance.

Zakresy danych (dowod w run_config_v6.json):
- STARE (v4/v5): data/history/, 2023-12-22 -> 2026-12-21 (26 299 swiec 1h
  x 8 symboli); holdout v5 = ostatnie 15% czasu (od ts 1783695600,
  2026-07-10 UTC).
- NOWE (v6, NIGDY wczesniej uzyte): data/history_new/, pobrane z
  publicznego Binance REST (backfill_history.fetch_range, ten sam kod co
  backfill v4) za okres 2022-01-01 -> 2023-12-21, tj. w calosci PRZED
  poczatkiem starych danych. Nic na nich nie bylo strojone ani trenowane
  w v4/v5 (nie istnialy w repo przed tym przebiegiem).

Zad. 6:
(a) Monte Carlo: bootstrap z zwracaniem zwrotow transakcji (10 000
    sciezek, ziarno stale z configu przebiegu). Uzasadnienie metody:
    czysta permutacja kolejnosci transakcji NIE zmienia sumy PnL, wiec
    rozklad koncowego PnL liczymy bootstrapem (losowanie ze zwracaniem
    n zwrotow z empirycznego rozkladu transakcji) -- standardowy
    odpowiednik MC dla sumy. Wynik: P(PnL>0), percentyle 5/50/95.
(b) Bootstrap: 95% CI (percentylowe) dla PnL/trade i PnL lacznego.
(c) Koszty x2/x3/x5: strategie przeliczane pelnym backtestem przy
    skalowanych config.FEE_RATE/SLIPPAGE_RATE; ML analitycznie
    (PnL/trade = zwrot brutto - mnoznik * ROUND_TRIP_COST, te same
    transakcje -- wybor transakcji zalezy od modelu trenowanego na
    etykietach z kosztami bazowymi, co dokumentujemy).
(d) Przeuczenie: in-sample (ML: walk-forward; strategie: okres przed
    holdoutem) vs out-of-sample (holdout v5): degradacja % PnL/trade
    i AUC; stosunek liczby parametrow do liczby transakcji OOS.
(e) Nowe dane: modele ML trenowane WYLACZNIE na starym okresie
    treningowym (te same train_idx co evaluate_holdout v5), strategie
    z zamrozonymi parametrami (wariant idx 4 jak w v5). Zero dostrajania.

Zad. 7 (ablacja): wlasna kopia silnika backtestu (run_bt) z przelacznikami
elementow: trailing stop, limit ekspozycji, filtr RSI, filtr trendu
(EMA200/EMA50), stop-loss. Kopia jest wierna backtest.run_backtest --
parytet wynikow sprawdzany w przebiegu (sekcja engine_parity) i w
testach. UWAGA: backtest.run_backtest NIE implementuje stop-lossa
(BASE_RISK['stop_loss_pct'] istnieje, ale silnik go nie stosuje) --
ablacja tego elementu pokazuje wiec identyczne wyniki, a dodatkowo
liczymy wariant z DODANYM stop-lossem 8% jako informacje.

Bramka promocji ML bez zmian (v3/v5). Holdout v5 nie byl optymalizowany.

Uzycie: python verify_edge_v6.py [--out results/audit_v6]
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

import numpy as np
import pandas as pd

import benchmarks
import config
import indicators
import strategies

SEED = 20261221
MC_PATHS = 10000
HISTORY_DIR = os.path.join(config.DATA_DIR, "history")
NEW_DIR = os.path.join(config.DATA_DIR, "history_new")
STRATEGY_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
STRATEGY_FAMILIES = ["MOM", "TRD", "MRV", "BRK", "DPM"]
COST_MULTIPLIERS = [1, 2, 3, 5]
BASE_FEE = config.FEE_RATE
BASE_SLIP = config.SLIPPAGE_RATE
DEFAULT_OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "results", "audit_v6")


# ------------------------------------------------------------------ dane
def load_frames(directory, symbols=None):
    frames = {}
    for sym in symbols or config.CRYPTO_SYMBOLS:
        path = os.path.join(directory, f"{sym}_1h.csv")
        if os.path.exists(path):
            frames[sym] = pd.read_csv(path)
    return frames


def checksums(directory):
    out = {}
    if not os.path.isdir(directory):
        return out
    for fn in sorted(os.listdir(directory)):
        if fn.endswith("_1h.csv"):
            h = hashlib.sha256()
            with open(os.path.join(directory, fn), "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            out[fn] = h.hexdigest()
    return out


def holdout_start(frames):
    btc = frames["BTCUSDT"]
    uniq = sorted(btc["open_time"].unique())
    return int(uniq[int(len(uniq) * 0.85)])


# ------------------------------------------------- wlasna kopia backtestu
def signal_v6(code, params, d, i, rsi_filter=True, trend_filter=True):
    """Sygnal dla swiecy i na ramie PO wskaznikach (add_indicators).

    Wiernie odtwarza strategies.signal_for dla rodzin MOM/TRD/MRV/BRK/DPM
    przy obu filtrach wlaczoych (EMA sa przyczynowe i rekurencyjne, wiec
    wartosci z pelnej ramy == wartosci z okna-prefixu uzywanego przez
    signal_for). Przelaczniki wylaczaja pojedynczy element:
    - rsi_filter=False: MOM bez warunku rsi<rsi_max; MRV bez warunkow RSI
      (zostaje sam warunek wstegi Bollingera).
    - trend_filter=False: TRD bez warunku EMA200; DPM bez warunku EMA50
      (zostaje EMA fast/slow -- udokumentowana zamiana symetryczna).
    Rodziny bez danego elementu: przelacznik bez wplywu (N/A w raporcie).
    """
    close = float(d["close"].iloc[i])
    r = d.iloc[i]
    if code in ("MOM", "TRD"):
        ef = float(d["_ef"].iloc[i]); es = float(d["_es"].iloc[i])
        if code == "MOM":
            mom = close / float(d["close"].iloc[i - 10]) - 1 if i >= 11 else 0.0
            rsi_ok = (float(r["rsi"]) < params["rsi_max"]) if rsi_filter else True
            if ef > es and mom > params["min_momentum"] and rsi_ok:
                return "BUY"
            if ef < es:
                return "SELL"
        else:  # TRD
            e200 = float(r["ema_200"])
            if trend_filter:
                if close > e200 and ef > es:
                    return "BUY"
                if close < e200 and ef < es:
                    return "SELL"
            else:
                if ef > es:
                    return "BUY"
                if ef < es:
                    return "SELL"
    elif code == "MRV":
        if rsi_filter:
            if close <= float(r["bb_low"]) * 1.005 and float(r["rsi"]) < params["rsi_buy"] + 12:
                return "BUY"
            if close >= float(r["bb_up"]) * 0.995 or float(r["rsi"]) > params["rsi_sell"]:
                return "SELL"
        else:
            if close <= float(r["bb_low"]) * 1.005:
                return "BUY"
            if close >= float(r["bb_up"]) * 0.995:
                return "SELL"
    elif code == "BRK":
        if i >= 1:
            dc_up = float(d["dc_up"].iloc[i - 1])
            vol_ok = float(r["volume"]) > float(r["vol_sma"] or 0) * params["vol_mult"]
            if close > dc_up and vol_ok:
                return "BUY"
            if close < float(d["dc_low"].iloc[i - 1]):
                return "SELL"
    elif code == "DPM":
        if trend_filter:
            if close > float(r["ema_50"]) and float(r["ema_fast"]) > float(r["ema_slow"]):
                return "BUY"
            if close < float(r["ema_50"]):
                return "SELL"
        else:
            if float(r["ema_fast"]) > float(r["ema_slow"]):
                return "BUY"
            if float(r["ema_fast"]) < float(r["ema_slow"]):
                return "SELL"
    return "HOLD"


def run_bt(df, code, params, fee=BASE_FEE, slip=BASE_SLIP, initial=10000.0,
           trailing=True, exposure_limit=True, rsi_filter=True,
           trend_filter=True, stop_loss=False):
    """Kopia backtest.run_backtest z przelacznikami ablacji i zapisem
    PnL poszczegolnych zamknietych transakcji. Przy domyslnych
    przelacznikach i kosztach bazowych wyniki == backtest.run_backtest
    (stop_loss=False, bo oryginalny silnik stop-lossa nie stosuje)."""
    if df is None or len(df) < 60:
        return {"ok": False, "reason": "za malo danych"}
    d = indicators.add_indicators(df.reset_index(drop=True))
    if code in ("MOM", "TRD"):
        d["_ef"] = indicators.ema(d["close"], params.get("ema_fast", 9))
        d["_es"] = indicators.ema(d["close"], params.get("ema_slow", 26))
    cash, qty, avg = initial, 0.0, 0.0
    entry_cost = 0.0
    peak_price, trades, wins, gp, gl = 0.0, 0, 0, 0.0, 0.0
    closed = 0
    trade_pnls = []
    equity_curve = []
    risk = strategies.BASE_RISK
    max_position_pct = (float(risk["max_position_pct"]) if exposure_limit
                        else 1.0)
    for i in range(30, len(d) - 1):
        action = signal_v6(code, params, d, i, rsi_filter, trend_filter)
        price = float(d["close"].iloc[i + 1])
        equity_curve.append(cash + qty * float(d["close"].iloc[i]))
        if qty > 0:
            peak_price = max(peak_price, float(d["close"].iloc[i]))
            if trailing and float(d["close"].iloc[i]) <= peak_price * (1 - risk["trail_pct"]):
                action = "SELL"
            elif stop_loss and avg > 0 and float(d["close"].iloc[i]) <= avg * (1 - risk["stop_loss_pct"]):
                action = "SELL"
        if action == "BUY" and qty == 0 and cash > 100:
            notional = cash * max_position_pct
            exec_price = price * (1 + slip)
            qty = notional / exec_price
            avg = exec_price
            entry_fee = notional * fee
            entry_cost = notional + entry_fee
            cash -= entry_cost
            peak_price = price
            trades += 1
        elif action == "SELL" and qty > 0:
            exec_price = price * (1 - slip)
            gross = qty * exec_price
            fee_amt = gross * fee
            pnl = gross - fee_amt - entry_cost
            if pnl > 0:
                wins += 1; gp += pnl
            else:
                gl += abs(pnl)
            closed += 1
            trade_pnls.append(round(pnl, 4))
            cash += gross - fee_amt
            qty, avg, peak_price, entry_cost = 0.0, 0.0, 0.0, 0.0
            trades += 1
    last_close = float(d["close"].iloc[-1])
    if qty > 0:
        liq_gross = qty * last_close * (1 - slip)
        final = cash + liq_gross - liq_gross * fee
    else:
        final = cash
    eq = np.array(equity_curve + [final])
    peak = np.maximum.accumulate(eq)
    dd = float(np.max((peak - eq) / np.maximum(peak, 1e-9))) if len(eq) else 0.0
    return {"ok": True, "initial": initial, "final_equity": round(final, 2),
            "net_pnl": round(final - initial, 2), "trades": trades,
            "wins": wins, "closed_trades": closed,
            "win_rate": round(wins / closed, 3) if closed else 0,
            "profit_factor": round(gp / gl, 3) if gl > 0 else (999.0 if gp > 0 else 0.0),
            "max_drawdown": round(dd, 4), "bars": len(d),
            "trade_pnls": trade_pnls}


# ------------------------------------------------------------- statystyka
def mc_bootstrap(rets, n_paths=MC_PATHS, seed=SEED):
    """Bootstrap (MC) na zwrotach transakcji: n_paths losowan ze zwracaniem
    n zwrotow; rozklad sumy = rozklad koncowego PnL przy losowej kolejnosci
    i skladzie transakcji. Zwraca P(PnL>0), percentyle sumy oraz 95% CI
    sredniej (PnL/trade) i sumy."""
    r = np.asarray(rets, dtype=float)
    n = len(r)
    if n == 0:
        return {"n_trades": 0, "mc": None, "bootstrap_ci": None}
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n, size=(n_paths, n))
    sums = r[idx].sum(axis=1)
    means = sums / n
    def pct(a, q):
        return float(np.percentile(a, q))
    return {
        "n_trades": int(n),
        "observed_total": float(r.sum()),
        "observed_per_trade": float(r.mean()),
        "method": "bootstrap ze zwracaniem zwrotow transakcji "
                  "(permutacja nie zmienia sumy PnL)",
        "seed": seed, "n_paths": n_paths,
        "mc": {"p_pnl_positive": float(np.mean(sums > 0)),
               "pnl_p5": pct(sums, 5), "pnl_p50": pct(sums, 50),
               "pnl_p95": pct(sums, 95)},
        "bootstrap_ci": {
            "per_trade_95": [pct(means, 2.5), pct(means, 97.5)],
            "total_95": [pct(sums, 2.5), pct(sums, 97.5)]},
    }


# --------------------------------------------------------------------- ML
def ml_collect(frames):
    """Replikuje walk_forward_pnl i evaluate_holdout z ml_engine, ale
    zwraca BRUTTO zwroty transakcji (przed kosztami), by moc liczyc
    dowolny mnoznik kosztow analitycznie. Zwroty netto = brutto -
    ROUND_TRIP_COST (definicja ml_engine)."""
    import ml_engine
    X, y, metas = ml_engine.build_dataset(frames)
    rets_all = ml_engine._returns_for_metas(frames, metas)
    ok = ~np.isnan(rets_all)
    X, y, rets_all = X[ok], y[ok], rets_all[ok]
    metas = [m for m, o in zip(metas, ok) if o]
    uniq = sorted({m[0] for m in metas})
    hold_start = int(uniq[int(len(uniq) * 0.85)])
    embargo = ml_engine._embargo_sec()
    train_idx = np.array([i for i, m in enumerate(metas)
                          if ml_engine._label_end_ts(m) <= hold_start - embargo])
    hold_idx = np.array([i for i, m in enumerate(metas) if m[0] >= hold_start])
    out = {"holdout_start_ts": hold_start, "n_samples": int(len(y)),
           "train_idx": train_idx, "hold_idx": hold_idx,
           "X": X, "y": y, "metas": metas, "rets": rets_all, "models": {}}
    ctors = ml_engine.candidate_models()
    for name in ("logreg", "random_forest", "grad_boost"):
        if name not in ctors:
            continue
        ctor = ctors[name]
        # walk-forward (in-sample / okres strojeniowy) -- jak walk_forward_pnl
        wf_gross, wf_p, wf_y, train_aucs = [], [], [], []
        for f in ml_engine._time_folds(metas, 4):
            tr, te = f["train_idx"], f["test_idx"]
            if len(tr) < 100 or len(te) < 20:
                continue
            model = ml_engine._calibrate(ctor(), X[tr], y[tr],
                                         metas=[metas[i] for i in tr])
            p = model.predict_proba(X[te])[:, 1]
            wf_p.extend(p); wf_y.extend(y[te])
            train_aucs.append(ml_engine._auc(y[tr],
                                             model.predict_proba(X[tr])[:, 1]))
            for j, pj in enumerate(p):
                if pj >= 0.6:
                    wf_gross.append(float(rets_all[te[j]]))
        # holdout (out-of-sample) -- jak evaluate_holdout
        model = ml_engine._calibrate(ctor(), X[train_idx], y[train_idx],
                                     metas=[metas[i] for i in train_idx])
        p_hold = model.predict_proba(X[hold_idx])[:, 1]
        ho_gross = [float(rets_all[hold_idx[j]]) for j, pj in enumerate(p_hold)
                    if pj >= 0.6]
        out["models"][name] = {
            "wf_gross": wf_gross, "ho_gross": ho_gross,
            "wf_auc": ml_engine._auc(np.array(wf_y), np.array(wf_p)) if wf_y else None,
            "wf_auc_train": float(np.mean(train_aucs)) if train_aucs else None,
            "ho_auc": ml_engine._auc(y[hold_idx], p_hold),
            "ho_n": int(len(hold_idx)),
            "trained_model": model,
        }
        print("ML", name, "wf_trades", len(wf_gross), "ho_trades",
              len(ho_gross), flush=True)
    return out


def ml_on_new(ml_old, new_frames):
    """Modele z ml_collect (trenowane tylko na starym okresie treningowym)
    oceniane na NOWYCH danych; strategie zamrozone -- osobna funkcja."""
    import ml_engine
    Xn, yn, metasn = ml_engine.build_dataset(new_frames)
    retsn = ml_engine._returns_for_metas(new_frames, metasn)
    ok = ~np.isnan(retsn)
    Xn, yn, retsn = Xn[ok], yn[ok], retsn[ok]
    out = {}
    for name, m in ml_old["models"].items():
        model = m["trained_model"]
        p = model.predict_proba(Xn)[:, 1]
        gross = [float(retsn[j]) for j, pj in enumerate(p) if pj >= 0.6]
        net = [g - ml_engine.ROUND_TRIP_COST for g in gross]
        out[name] = {"auc_new": ml_engine._auc(yn, p),
                     "n_new": int(len(yn)), "trades": len(gross),
                     "pnl_per_trade": float(np.mean(net)) if net else 0.0,
                     "pnl_total": float(np.sum(net)) if net else 0.0,
                     "gross_rets": gross}
    return out


# -------------------------------------------------------------- strategie
def strat_collect(frames, segment_frames):
    """Uruchamia run_bt (koszty bazowe) na danym segmencie; zwraca wyniki
    per rodzina z polaczonymi PnL transakcji (3 symbole)."""
    out = {}
    for code in STRATEGY_FAMILIES:
        params = strategies._variant_params(code, 4)
        per_sym, pnls = {}, []
        for sym, df in segment_frames.items():
            r = run_bt(df, code, params)
            per_sym[sym] = {k: v for k, v in r.items() if k != "trade_pnls"}
            pnls.extend(r.get("trade_pnls", []))
        ok = [r for r in per_sym.values() if r.get("ok")]
        out[code] = {"per_symbol": per_sym, "trade_pnls": pnls,
                     "total_net_pnl": sum(r["net_pnl"] for r in ok),
                     "closed_trades": sum(r["closed_trades"] for r in ok),
                     "params": params}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    t_start = time.time()
    frames = load_frames(HISTORY_DIR)
    new_frames = load_frames(NEW_DIR)
    if not frames:
        print("BRAK starych danych w", HISTORY_DIR)
        return 1
    import ml_engine
    RTC = ml_engine.ROUND_TRIP_COST
    hold_start = holdout_start(frames)
    hold = {s: df[df["open_time"] >= hold_start].reset_index(drop=True)
            for s, df in frames.items() if s in STRATEGY_SYMBOLS}
    insample = {s: df[df["open_time"] < hold_start].reset_index(drop=True)
                for s, df in frames.items() if s in STRATEGY_SYMBOLS}
    try:
        git_head = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True,
            cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip()
    except Exception:
        git_head = None

    run_config = {
        "audit": "v6", "tasks": [6, 7], "seed": SEED,
        "mc_paths": MC_PATHS, "mc_method": "bootstrap ze zwracaniem "
        "zwrotow transakcji (permutacja nie zmienia sumy PnL)",
        "fee_rate": BASE_FEE, "slippage_rate": BASE_SLIP,
        "round_trip_cost": RTC, "cost_multipliers": COST_MULTIPLIERS,
        "strategy_symbols": STRATEGY_SYMBOLS,
        "strategy_families": STRATEGY_FAMILIES,
        "strategy_params_variant_idx": 4,
        "holdout_fraction": 0.15, "holdout_start_ts": hold_start,
        "promotion_gate": ">=10 transakcji OOS, AUC OOS >= 0.52, "
                          "PnL/trade > 0 po kosztach (bez zmian od v3)",
        "data_ranges": {
            "previously_used_v4_v5": {
                "dir": "data/history/",
                "from_ts": int(min(d["open_time"].min() for d in frames.values())),
                "to_ts": int(max(d["open_time"].max() for d in frames.values())),
                "candles_per_symbol": {s: int(len(d)) for s, d in frames.items()},
                "holdout": "ostatnie 15% czasu (jak v5)"},
            "new_unused_v6": {
                "dir": "data/history_new/",
                "source": "Binance public REST (data-api.binance.vision) "
                          "przez backfill_history.fetch_range -- ten sam "
                          "kod co backfill v4",
                "from_ts": int(min(d["open_time"].min() for d in new_frames.values())) if new_frames else None,
                "to_ts": int(max(d["open_time"].max() for d in new_frames.values())) if new_frames else None,
                "candles_per_symbol": {s: int(len(d)) for s, d in new_frames.items()},
                "unused_proof": "zakres konczy sie 2023-12-21 23:00 UTC, "
                                "tj. PRZED poczatkiem danych v4/v5 "
                                "(2023-12-22); pliki nie istnialy w repo "
                                "przed przebiegiem v6"},
        },
        "git_head_at_run": git_head,
    }

    # ---------- parytet silnika (kopii) z backtest.run_backtest ----------
    import backtest
    parity = {}
    for code in STRATEGY_FAMILIES:
        params = strategies._variant_params(code, 4)
        for sym, df in hold.items():
            ref = backtest.run_backtest(df, code, params)
            mine = run_bt(df, code, params)
            parity[f"{code}/{sym}"] = {
                "ref_net_pnl": ref["net_pnl"], "v6_net_pnl": mine["net_pnl"],
                "ref_trades": ref["trades"], "v6_trades": mine["trades"],
                "match": (ref["net_pnl"] == mine["net_pnl"]
                          and ref["trades"] == mine["trades"])}
    print("parity all match:", all(v["match"] for v in parity.values()),
          flush=True)

    # ---------- strategie: IS / OOS / koszty ----------
    print("strategie: holdout...", flush=True)
    strat_oos = strat_collect(frames, hold)
    print("strategie: in-sample...", flush=True)
    strat_is = strat_collect(frames, insample)
    strat_costs = {}
    for mult in COST_MULTIPLIERS:
        if mult == 1:
            strat_costs["x1"] = {c: {"total_net_pnl": strat_oos[c]["total_net_pnl"],
                                     "closed_trades": strat_oos[c]["closed_trades"],
                                     "pnl_per_trade_closed": (
                                         sum(strat_oos[c]["trade_pnls"]) / len(strat_oos[c]["trade_pnls"])
                                         if strat_oos[c]["trade_pnls"] else None)}
                                 for c in STRATEGY_FAMILIES}
            continue
        per = {}
        for code in STRATEGY_FAMILIES:
            params = strategies._variant_params(code, 4)
            tot, pnls = 0.0, []
            for sym, df in hold.items():
                r = run_bt(df, code, params, fee=BASE_FEE * mult,
                           slip=BASE_SLIP * mult)
                tot += r["net_pnl"]; pnls.extend(r["trade_pnls"])
            per[code] = {"total_net_pnl": tot, "closed_trades": len(pnls),
                         "pnl_per_trade_closed": (sum(pnls) / len(pnls)
                                                  if pnls else None)}
        strat_costs[f"x{mult}"] = per
        print("koszty x", mult, "ok", flush=True)

    # ---------- ML ----------
    print("ML collect...", flush=True)
    ml = ml_collect(frames)
    ml_costs, ml_mc, ml_overfit = {}, {}, {}
    strat_mc, strat_overfit = {}, {}
    n_features = len(ml_engine.FEATURE_NAMES)
    ml_params = {"logreg": 2 + n_features, "random_forest": 4 + n_features,
                 "grad_boost": 4 + n_features}
    for name, m in ml["models"].items():
        ho_net = [g - RTC for g in m["ho_gross"]]
        wf_net = [g - RTC for g in m["wf_gross"]]
        ml_mc[name] = {"holdout": mc_bootstrap(ho_net),
                       "walk_forward": mc_bootstrap(wf_net)}
        ml_costs[name] = {}
        for mult in COST_MULTIPLIERS:
            vals = [g - mult * RTC for g in m["ho_gross"]]
            ml_costs[name][f"x{mult}"] = {
                "trades": len(vals),
                "pnl_per_trade": float(np.mean(vals)) if vals else 0.0,
                "pnl_total": float(np.sum(vals)) if vals else 0.0}
        is_ppt = float(np.mean(wf_net)) if wf_net else 0.0
        oos_ppt = float(np.mean(ho_net)) if ho_net else 0.0
        ml_overfit[name] = {
            "in_sample_walk_forward": {
                "auc_oos_folds": m["wf_auc"], "auc_train": m["wf_auc_train"],
                "trades": len(wf_net), "pnl_per_trade": is_ppt},
            "out_of_sample_holdout": {
                "auc": m["ho_auc"], "trades": len(ho_net),
                "pnl_per_trade": oos_ppt},
            "degradation_pnl_per_trade_pct": (
                (abs(is_ppt) - abs(oos_ppt)) / abs(is_ppt) * 100
                if is_ppt else None),
            "auc_gap_train_minus_oos": (m["wf_auc_train"] - m["ho_auc"])
            if m["wf_auc_train"] is not None else None,
            "n_params_approx": ml_params.get(name),
            "params_per_oos_trade": (ml_params.get(name) / len(ho_net))
            if ho_net else None,
        }
    for code in STRATEGY_FAMILIES:
        oos_pnls = strat_oos[code]["trade_pnls"]
        is_pnls = strat_is[code]["trade_pnls"]
        strat_mc[code] = {"holdout": mc_bootstrap(oos_pnls)}
        is_ppt = float(np.mean(is_pnls)) if is_pnls else 0.0
        oos_ppt = float(np.mean(oos_pnls)) if oos_pnls else 0.0
        n_par = len([k for k in strat_oos[code]["params"]
                     if k != "symbol_pool"])
        strat_overfit[code] = {
            "in_sample_pre_holdout": {
                "total_net_pnl": strat_is[code]["total_net_pnl"],
                "closed_trades": len(is_pnls), "pnl_per_trade": is_ppt},
            "out_of_sample_holdout": {
                "total_net_pnl": strat_oos[code]["total_net_pnl"],
                "closed_trades": len(oos_pnls), "pnl_per_trade": oos_ppt},
            "degradation_pnl_per_trade_pct": (
                (abs(is_ppt) - abs(oos_ppt)) / abs(is_ppt) * 100
                if is_ppt else None),
            "n_params": n_par,
            "params_per_oos_trade": (n_par / len(oos_pnls)) if oos_pnls else None,
        }

    # ---------- nowe dane ----------
    print("nowe dane: ML...", flush=True)
    ml_new = ml_on_new(ml, new_frames) if new_frames else {}
    print("nowe dane: strategie...", flush=True)
    strat_new = {}
    if new_frames:
        new_seg = {s: new_frames[s] for s in STRATEGY_SYMBOLS}
        sn = strat_collect(new_frames, new_seg)
        strat_new = {c: {"total_net_pnl": sn[c]["total_net_pnl"],
                         "closed_trades": sn[c]["closed_trades"],
                         "pnl_per_trade_closed": (
                             float(np.mean(sn[c]["trade_pnls"]))
                             if sn[c]["trade_pnls"] else None),
                         "per_symbol": sn[c]["per_symbol"]}
                     for c in STRATEGY_FAMILIES}

    # ---------- ablacja (holdout v5, koszty bazowe) ----------
    print("ablacja...", flush=True)
    elements = {
        "trailing_stop": {"trailing": False},
        "exposure_limit": {"exposure_limit": False},
        "rsi_filter": {"rsi_filter": False},
        "trend_filter": {"trend_filter": False},
        "stop_loss": {},  # silnik go nie stosuje: wariant identyczny z baza
    }
    applies = {  # czy element w ogole wystepuje w rodzinie
        "trailing_stop": set(STRATEGY_FAMILIES),
        "exposure_limit": set(STRATEGY_FAMILIES),
        "rsi_filter": {"MOM", "MRV"},
        "trend_filter": {"TRD", "DPM"},
        "stop_loss": set(),  # niezaimplementowany w backtest.run_backtest
    }
    ablation = {}
    for code in STRATEGY_FAMILIES:
        params = strategies._variant_params(code, 4)
        base_pnls = strat_oos[code]["trade_pnls"]
        row = {"base": {"total_net_pnl": strat_oos[code]["total_net_pnl"],
                        "closed_trades": len(base_pnls),
                        "pnl_per_trade_closed": (float(np.mean(base_pnls))
                                                 if base_pnls else None)},
               "variants": {}}
        for el, kw in elements.items():
            if el == "stop_loss":
                row["variants"][el] = {
                    "applies": False,
                    "note": "backtest.run_backtest nie stosuje "
                            "BASE_RISK['stop_loss_pct']; wylaczenie "
                            "nieistniejacego elementu = wyniki bazy",
                    "total_net_pnl": row["base"]["total_net_pnl"],
                    "closed_trades": row["base"]["closed_trades"]}
                continue
            tot, pnls = 0.0, []
            for sym, df in hold.items():
                r = run_bt(df, code, params, **kw)
                tot += r["net_pnl"]; pnls.extend(r["trade_pnls"])
            row["variants"][el] = {
                "applies": code in applies[el],
                "total_net_pnl": tot, "closed_trades": len(pnls),
                "pnl_per_trade_closed": (float(np.mean(pnls)) if pnls else None),
                "delta_vs_base": tot - row["base"]["total_net_pnl"]}
        # wariant informacyjny: baza + DODANY stop-loss 8%
        tot, pnls = 0.0, []
        for sym, df in hold.items():
            r = run_bt(df, code, params, stop_loss=True)
            tot += r["net_pnl"]; pnls.extend(r["trade_pnls"])
        row["with_added_stop_loss_8pct"] = {
            "total_net_pnl": tot, "closed_trades": len(pnls),
            "delta_vs_base": tot - row["base"]["total_net_pnl"]}
        ablation[code] = row
        print("ablacja", code, "ok", flush=True)

    # ---------- zapis ----------
    def strip(obj):
        return {k: v for k, v in obj.items() if k != "trade_pnls"}

    out_main = {
        "audit": "v6", "generated_at": int(time.time()),
        "git_head_at_run": git_head, "run_config": run_config,
        "engine_parity_vs_backtest_run_backtest": parity,
        "mc_bootstrap": {"ml": ml_mc, "strategies": strat_mc},
        "cost_sensitivity": {"ml_holdout": ml_costs,
                             "strategies_holdout": strat_costs},
        "overfitting": {"ml": ml_overfit, "strategies": strat_overfit},
        "strategies_is_oos_detail": {
            "in_sample": {c: strip(strat_is[c]) for c in STRATEGY_FAMILIES},
            "holdout": {c: strip(strat_oos[c]) for c in STRATEGY_FAMILIES}},
        "elapsed_sec": round(time.time() - t_start, 1),
    }
    out_new = {"audit": "v6",
               "ml_new_data": {k: {kk: vv for kk, vv in v.items()
                                   if kk != "gross_rets"}
                               for k, v in ml_new.items()},
               "strategies_new_data": strat_new}
    out_abl = {"audit": "v6", "ablation_holdout": ablation,
               "note": "Wariant bazowy = pelna konfiguracja silnika "
                       "backtest (v5). Element stop_loss nie jest "
                       "zaimplementowany w backtest.run_backtest."}
    files = {"edge_results_v6.json": out_main,
             "new_data_v6.json": out_new,
             "ablation_v6.json": out_abl,
             "run_config_v6.json": run_config}
    for fn, obj in files.items():
        with open(os.path.join(args.out, fn), "w") as fh:
            json.dump(obj, fh, indent=1, default=str)
    sums = {"old_data/history": checksums(HISTORY_DIR),
            "new_data/history_new": checksums(NEW_DIR)}
    with open(os.path.join(args.out, "input_checksums.sha256"), "w") as fh:
        for sec, d in sums.items():
            fh.write(f"# {sec}\n")
            for fn, h in d.items():
                fh.write(f"{h}  {fn}\n")
    print("zapisano do", args.out, "w", round(time.time() - t_start, 1), "s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
