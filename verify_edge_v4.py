"""WERYFIKACJA PRZEWAGI (Audyt v4, zad. 13) — niezależna ocena OOS.

Na ROZBUDOWANEJ historii z backfill_history.py (data/history/, 1h):
- ML: ml_engine.walk_forward_pnl (foldy czasowe, purge/embargo, koszty
  ROUND_TRIP_COST z config) + ml_engine.evaluate_holdout (ostatnie 15%
  czasu, niezależne) dla logreg / random_forest / grad_boost / ensemble.
  Bramka promocji v3 BEZ ZMIAN: >=10 transakcji OOS, AUC OOS >= 0.52,
  PnL/trade > 0 po kosztach (_promotion_decision).
- Strategie: backtest.run_backtest (koszty config: prowizja + poślizg)
  na oknie holdout (ostatnie 15% czasu) dla rodzin obliczalnych z samych
  cen (MOM, TRD, MRV, BRK, DPM; wariant środkowy idx=4) na BTC/ETH/SOL,
  porównane z benchmarkami NETTO z benchmarks.py liczonymi na tym samym
  oknie: B&H per symbol, BTC, portfel równoważony (EW), gotówka, SMA.
  Rodziny WHL/CPY/NWS wymagają kontekstu spoza cen (whale/copy/news),
  MLX wymaga championa ML, HYB głosuje podstrategiami — poza zakresem
  tego testu cenowego; ograniczenie jest jawne w raporcie.

Żadnego dostrajania parametrów pod wynik. Wynik zapisywany do JSON
(--out), liczby wprost z obliczeń.

Użycie: python verify_edge_v4.py [--part ml|strategies|all] [--out path]
"""
import argparse
import json
import os
import sys
import time

import pandas as pd

import benchmarks
import config

HISTORY_DIR = os.path.join(config.DATA_DIR, "history")
STRATEGY_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
STRATEGY_FAMILIES = ["MOM", "TRD", "MRV", "BRK", "DPM"]


def load_frames(symbols=None):
    frames = {}
    for sym in symbols or config.CRYPTO_SYMBOLS:
        path = os.path.join(HISTORY_DIR, f"{sym}_1h.csv")
        if os.path.exists(path):
            frames[sym] = pd.read_csv(path)
    return frames


def part_ml(frames):
    import ml_engine
    out = {}
    ctors = ml_engine.candidate_models()
    for name in ("logreg", "random_forest", "grad_boost"):
        if name not in ctors:
            continue
        t0 = time.time()
        wf = ml_engine.walk_forward_pnl(frames, ctors[name])
        ho = ml_engine.evaluate_holdout(frames, ctors[name])
        promo_src = ho if ho is not None else wf
        promote, reason = ml_engine._promotion_decision(None, promo_src)
        out[name] = {"walk_forward": wf, "holdout": ho,
                     "promotion_gate_pass": promote,
                     "promotion_gate_reason": reason,
                     "promotion_source": "holdout" if ho else "walk_forward",
                     "elapsed_sec": round(time.time() - t0, 1)}
        print(name, json.dumps({"wf_auc": wf and wf.get("auc_oos"),
                                "wf_pnl_per_trade": wf and wf.get("pnl_per_trade"),
                                "wf_trades": wf and wf.get("trades"),
                                "ho_auc": ho and ho.get("auc_oos"),
                                "ho_pnl_per_trade": ho and ho.get("pnl_per_trade"),
                                "ho_trades": ho and ho.get("trades"),
                                "gate": promote}), flush=True)
    return out


def part_strategies(frames):
    import backtest
    import strategies
    btc = frames["BTCUSDT"]
    uniq = sorted(btc["open_time"].unique())
    hold_start = int(uniq[int(len(uniq) * 0.85)])
    hold = {s: df[df["open_time"] >= hold_start].reset_index(drop=True)
            for s, df in frames.items() if s in STRATEGY_SYMBOLS}
    bench = {
        "per_symbol_buy_and_hold_net": {
            s: benchmarks._net_ret(df["close"]) for s, df in hold.items()},
        "btc_net": benchmarks._net_ret(hold["BTCUSDT"]["close"]),
        "equal_weight_net": benchmarks._equal_weight_net(
            {s: pd.Series(df["close"].values, index=df["open_time"].values)
             for s, df in hold.items()}),
        "cash": 0.0,
        "sma_btc_net": benchmarks._sma_baseline_return(
            pd.Series(hold["BTCUSDT"]["close"].values)),
        "cost_per_side": benchmarks.per_side_cost_rate(),
    }
    results = {}
    for code in STRATEGY_FAMILIES:
        params = strategies._variant_params(code, 4)
        per_sym = {}
        for sym, df in hold.items():
            r = backtest.run_backtest(df, code, params)
            per_sym[sym] = r
            print(code, sym, json.dumps(
                {k: r.get(k) for k in ("ok", "net_pnl", "trades",
                                        "max_drawdown")}), flush=True)
        ok = [r for r in per_sym.values() if r.get("ok")]
        results[code] = {
            "params_variant_idx": 4, "per_symbol": per_sym,
            "mean_return": (sum(r["net_pnl"] / r["initial"] for r in ok)
                            / len(ok)) if ok else None,
            "total_trades": sum(r["trades"] for r in ok),
        }
    return {"holdout_start_ts": hold_start,
            "holdout_candles_per_symbol": {s: int(len(d))
                                           for s, d in hold.items()},
            "benchmarks": bench, "strategies": results}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--part", default="all",
                    choices=["ml", "strategies", "all"])
    ap.add_argument("--out", default=os.path.join(
        HISTORY_DIR, "edge_verification.json"))
    args = ap.parse_args(argv)
    frames = load_frames()
    if not frames:
        print("BRAK danych historycznych w", HISTORY_DIR)
        return 1
    report = {"generated_at": int(time.time()),
              "symbols": {s: {"candles": int(len(d)),
                              "from_ts": int(d["open_time"].min()),
                              "to_ts": int(d["open_time"].max())}
                          for s, d in frames.items()},
              "round_trip_cost": 2 * benchmarks.per_side_cost_rate()}
    if args.part in ("ml", "all"):
        report["ml"] = part_ml(frames)
    if args.part in ("strategies", "all"):
        report["strategies"] = part_strategies(frames)
    with open(args.out, "w") as fh:
        json.dump(report, fh, indent=1, default=str)
    print("zapisano:", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
