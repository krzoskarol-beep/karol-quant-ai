"""WERYFIKACJA PRZEWAGI (Audyt v5, zad. 6) — przeliczenie po poprawkach v5.

Te same dane i warunki kosztowe co w v4 (historia 1h z backfill_history.py,
data/history/), ale na kodzie po poprawkach Audytu v5:
- backtest.py: win_rate od zamknietych transakcji, PnL netto z prowizja
  wejsciowa, profit_factor na PnL netto, wycena koncowa po kosztach
  likwidacji, sizing = limit ekspozycji brokera (bez mnoznika x2).
- ml_engine.py: bramka promocji FAIL-CLOSED — decyzja wylacznie na
  holdoucie; brak/blad holdoutu = brak promocji (bez fallbacku na
  walk-forward). Kryteria bramki v3 BEZ ZMIAN.

Holdout (ostatnie 15% czasu) pozostaje holdoutem — zadnego dostrajania
parametrow pod wynik. Raport JSON zawiera: surowe wyniki, konfiguracje
przebiegu oraz sumy kontrolne SHA-256 plikow wejsciowych, aby niezalezny
audytor mogl odtworzyc wyniki 1:1.

Uzycie: python verify_edge_v5.py [--part ml|strategies|all] [--out path]
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

import pandas as pd

import benchmarks
import config

HISTORY_DIR = os.path.join(config.DATA_DIR, "history")
STRATEGY_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
STRATEGY_FAMILIES = ["MOM", "TRD", "MRV", "BRK", "DPM"]
DEFAULT_OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "results", "audit_v5", "edge_results_v5.json")


def load_frames(symbols=None):
    frames = {}
    for sym in symbols or config.CRYPTO_SYMBOLS:
        path = os.path.join(HISTORY_DIR, f"{sym}_1h.csv")
        if os.path.exists(path):
            frames[sym] = pd.read_csv(path)
    return frames


def input_checksums():
    out = {}
    for fn in sorted(os.listdir(HISTORY_DIR)):
        if fn.endswith("_1h.csv"):
            h = hashlib.sha256()
            with open(os.path.join(HISTORY_DIR, fn), "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            out[fn] = h.hexdigest()
    return out


def part_ml(frames):
    import ml_engine
    out = {}
    ctors = ml_engine.candidate_models()
    for name in ("logreg", "random_forest", "grad_boost"):
        if name not in ctors:
            continue
        t0 = time.time()
        wf = ml_engine.walk_forward_pnl(frames, ctors[name])
        ho = None
        ho_error = None
        try:
            ho = ml_engine.evaluate_holdout(frames, ctors[name])
        except Exception as exc:  # raportujemy; bramka nizej fail-closed
            ho_error = f"{type(exc).__name__}: {exc}"
        if ho is not None:
            promote, reason = ml_engine._promotion_decision(None, ho)
            source = "holdout"
        else:
            promote = False
            reason = ("fail-closed (Audyt v5): brak poprawnego holdoutu "
                      f"(blad: {ho_error}); promocja zablokowana, bez "
                      "fallbacku na walk-forward")
            source = "none_fail_closed"
        out[name] = {"walk_forward": wf, "holdout": ho,
                     "holdout_error": ho_error,
                     "promotion_gate_pass": promote,
                     "promotion_gate_reason": reason,
                     "promotion_source": source,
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
                                       "win_rate", "profit_factor",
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
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args(argv)
    frames = load_frames()
    if not frames:
        print("BRAK danych historycznych w", HISTORY_DIR)
        return 1
    try:
        git_head = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True,
            cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip()
    except Exception:
        git_head = None
    report = {
        "audit": "v5",
        "generated_at": int(time.time()),
        "git_head_at_run": git_head,
        "run_config": {
            "fee_rate": config.FEE_RATE,
            "slippage_rate": config.SLIPPAGE_RATE,
            "per_side_cost_rate": benchmarks.per_side_cost_rate(),
            "round_trip_cost": 2 * benchmarks.per_side_cost_rate(),
            "max_position_pct": config.MAX_POSITION_PCT,
            "strategy_symbols": STRATEGY_SYMBOLS,
            "strategy_families": STRATEGY_FAMILIES,
            "strategy_params_variant_idx": 4,
            "holdout_fraction": 0.15,
            "promotion_gate": ">=10 transakcji OOS, AUC OOS >= 0.52, "
                              "PnL/trade > 0 po kosztach (bez zmian od v3)",
        },
        "input_checksums_sha256": input_checksums(),
        "symbols": {s: {"candles": int(len(d)),
                        "from_ts": int(d["open_time"].min()),
                        "to_ts": int(d["open_time"].max())}
                    for s, d in frames.items()},
    }
    if args.part in ("ml", "all"):
        report["ml"] = part_ml(frames)
    if args.part in ("strategies", "all"):
        report["strategies"] = part_strategies(frames)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as fh:
        json.dump(report, fh, indent=1, default=str)
    print("zapisano:", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
