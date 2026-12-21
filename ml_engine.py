"""RZECZYWISTE MACHINE LEARNING (Etap 7 audytu).

Zastępuje pojedynczą regresję logistyczną systemem porównawczym:
- Modele: Logistic Regression, Random Forest, Gradient Boosting (sklearn)
  oraz XGBoost / LightGBM / CatBoost, gdy biblioteki są zainstalowane
  (rejestr uczciwie pokazuje, które modele realnie wzięły udział).
- Cel: zwrot NETTO po kosztach (prowizja+poślizg w obie strony) na horyzoncie H.
- Kontrola leakage (audyt v2, P0-8): cechy wyłącznie z danych <= t
  (wskaźniki przyczynowe); podział walk-forward na UNIKALNYCH timestampach
  (próbki z tego samego momentu nigdy nie trafiają jednocześnie do train
  i test), PURGE próbek treningowych, których okno etykiety [ts, ts+H świec]
  nachodzi na okres testowy, oraz embargo >= H świec po purge; kalibracja
  chronologiczna (fit na pierwszych 80% czasu, kalibracja na ostatnich 20%);
  niezależny holdout = ostatnie 15% czasu, nieużywany w walk-forward ani
  przy wyborze championa.
- Walk-forward validation (okno rosnące), kalibracja prawdopodobieństw,
  wykrywanie overfittingu (luka train vs OOS), concept drift (PSI cech).
- Champion/challenger: najlepszy kandydat wg walk-forward PnL netto zostaje
  challengerem; awans na championa tylko przy przewadze nad championem;
  rollback przywraca poprzedniego championa przy degradacji/dryfie.
- Decyzja może być ABSTAIN (brak transakcji) — próg pewności.
Artefakty modeli: data/models/<version>.pkl; rejestr: tabela ml_models.
"""
import json
import os
import pickle
import re
import time

import numpy as np
import pandas as pd

import config
import db
import indicators

MODELS_DIR = os.path.join(config.DATA_DIR, "models")
HORIZON = 4                      # świece (1h) — zgodne z dotychczasowym MLX
ROUND_TRIP_COST = 2 * (config.FEE_RATE + config.SLIPPAGE_RATE)  # 0,003
ABSTAIN_MARGIN = 0.08            # |p-0.5| < margin => ABSTAIN
MIN_ROWS = 240                   # min. próbek treningowych
FEATURE_NAMES = ["rsi_n", "macd_n", "ema50_dev", "bb_pos", "vol_n", "ret_1",
                 "ret_4", "ret_12", "vol_ratio", "atr_n", "ema_cross", "dc_pos"]


# ------------------------------------------------------- czas / foldy (P0-8)
def candle_seconds(interval=None):
    """Długość świecy w sekundach z config.CANDLE_INTERVAL ('1h' -> 3600).
    Obsługuje sufiksy m/h/d; nieznany format -> 3600 (dotychczasowe 1h)."""
    interval = interval or getattr(config, "CANDLE_INTERVAL", "1h")
    m = re.match(r"^\s*(\d+)\s*([mhd])\s*$", str(interval))
    if not m:
        return 3600
    return int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]


def _time_folds(metas, folds=4, horizon=HORIZON):
    """Foldy walk-forward na UNIKALNYCH timestampach (nie na wierszach).

    Dla foldu k: test = k-ty blok unikalnych timestampów; train = próbki
    wcześniejsze, po PURGE i EMBARGO: zostają tylko próbki spełniające
        ts + horizon*świeca (koniec okna etykiety) + horizon*świeca (embargo)
            < pierwszy timestamp testu,
    więc okno etykiety żadnej próbki treningowej nie nachodzi na test,
    a przerwa między ostatnim treningiem a pierwszym testem wynosi
    > 2*horizon świec. Wszystkie próbki o wspólnym timestampie trafiają
    zawsze do tego samego zbioru. Zwraca listę dictów z indeksami wierszy
    oraz listami timestampów train/test."""
    ts_arr = np.array([m[0] for m in metas], dtype=int)
    uniq = np.unique(ts_arr)
    block = len(uniq) // (folds + 1)
    if block < 1:
        return []
    candle = candle_seconds()
    out = []
    for k in range(1, folds + 1):
        test_ts = uniq[block * k: min(block * (k + 1), len(uniq))]
        if not len(test_ts):
            continue
        test_start = int(test_ts[0])
        train_idx = np.where(
            ts_arr + 2 * horizon * candle < test_start)[0]
        test_idx = np.where(np.isin(ts_arr, test_ts))[0]
        out.append({"train_idx": train_idx, "test_idx": test_idx,
                    "train_ts": sorted({int(ts_arr[i]) for i in train_idx}),
                    "test_ts": [int(t) for t in test_ts]})
    return out


def _returns_for_metas(frames, metas, horizon=HORIZON):
    """Zwrot brutto per próbka (z cen frames, wg (ts, symbol) z metas)."""
    ret_map = {}
    for sym, df in frames.items():
        if df is None or len(df) < 80:
            continue
        fut = (df["close"].shift(-horizon) / df["close"] - 1.0).values
        for i, t in enumerate(df["open_time"].values):
            ret_map[(int(t), sym)] = fut[i]
    return np.array([ret_map.get(m, np.nan) for m in metas])


# ------------------------------------------------------------------ cechy i dane
def build_features(df):
    """Macierz cech X i indeksy wierszy. Cechy przyczynowe (tylko dane <= t)."""
    d = indicators.add_indicators(df)
    close = d["close"]
    X = pd.DataFrame({
        "rsi_n": d["rsi"] / 100.0,
        "macd_n": np.tanh(d["macd_hist"] / (close * 0.01 + 1e-9)),
        "ema50_dev": (close - d["ema_50"]) / (close + 1e-9) * 10,
        "bb_pos": (close - d["bb_mid"]) / ((d["bb_up"] - d["bb_low"]) + 1e-9),
        "vol_n": d["volatility"].fillna(0.01) * 100,
        "ret_1": d["ret_1"].fillna(0) * 100,
        "ret_4": close.pct_change(4).fillna(0) * 100,
        "ret_12": close.pct_change(12).fillna(0) * 100,
        "vol_ratio": (d["volume"] / (d["vol_sma"] + 1e-9)).fillna(1.0),
        "atr_n": (d["atr"] / (close + 1e-9) * 100).fillna(0),
        "ema_cross": np.sign(d["ema_fast"] - d["ema_slow"]),
        "dc_pos": (close - d["dc_low"]) / ((d["dc_up"] - d["dc_low"]) + 1e-9),
    })
    return X.replace([np.inf, -np.inf], np.nan)


def build_dataset(frames, horizon=HORIZON):
    """frames: {symbol: df świec}. Etykieta: 1 gdy zwrot netto po kosztach
    na horyzoncie > 0. Zwraca (X, y, meta[ts,symbol]) posortowane czasem."""
    Xs, ys, metas = [], [], []
    for sym, df in frames.items():
        if df is None or len(df) < 80:
            continue
        X = build_features(df)
        fut = df["close"].shift(-horizon) / df["close"] - 1.0
        y = (fut - ROUND_TRIP_COST > 0).astype(float)
        valid = X.notna().all(axis=1) & fut.notna()
        idx = np.where(valid.values)[0]
        idx = idx[idx >= 60]  # rozgrzewka wskaźników
        if not len(idx):
            continue
        Xs.append(X.iloc[idx].values)
        ys.append(y.iloc[idx].values)
        metas.extend([(int(df["open_time"].iloc[i]), sym) for i in idx])
    if not Xs:
        return np.empty((0, len(FEATURE_NAMES))), np.empty(0), []
    X = np.vstack(Xs)
    y = np.concatenate(ys)
    order = np.argsort([m[0] for m in metas])
    return X[order], y[order], [metas[i] for i in order]


def feature_row(df):
    """Wektor cech ostatniej świecy (do predykcji na żywo)."""
    X = build_features(df)
    row = X.iloc[-1]
    if row.isna().any():
        return None
    return row.values.reshape(1, -1)


# ------------------------------------------------------------------ modele
def candidate_models():
    """Zwraca {nazwa: konstruktor}. Modele niedostępnych bibliotek są POMIJANE
    (rejestr treningu pokazuje faktycznych uczestników)."""
    from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    models = {
        "logreg": lambda: LogisticRegression(max_iter=1000, C=1.0),
        "random_forest": lambda: RandomForestClassifier(
            n_estimators=200, max_depth=6, min_samples_leaf=20, n_jobs=-1,
            random_state=42),
        "grad_boost": lambda: GradientBoostingClassifier(
            n_estimators=150, max_depth=3, learning_rate=0.06, random_state=42),
    }
    try:
        from xgboost import XGBClassifier
        models["xgboost"] = lambda: XGBClassifier(
            n_estimators=200, max_depth=4, learning_rate=0.05,
            subsample=0.9, colsample_bytree=0.9, eval_metric="logloss",
            random_state=42)
    except Exception:
        pass
    try:
        from lightgbm import LGBMClassifier
        models["lightgbm"] = lambda: LGBMClassifier(
            n_estimators=200, max_depth=4, learning_rate=0.05,
            random_state=42, verbose=-1)
    except Exception:
        pass
    try:
        from catboost import CatBoostClassifier
        models["catboost"] = lambda: CatBoostClassifier(
            iterations=200, depth=4, learning_rate=0.05,
            random_seed=42, verbose=0)
    except Exception:
        pass
    return models


class EnsembleModel:
    """Soft-voting: średnia prawdopodobieństw modeli bazowych.
    Przyjmuje konstruktory członków; fit() trenuje każdego (z kalibracją)."""

    def __init__(self, member_ctors):
        self.member_ctors = member_ctors  # lista (nazwa, konstruktor)
        self.members = []

    def fit(self, X, y):
        self.members = [(name, _calibrate(ctor(), X, y))
                        for name, ctor in self.member_ctors]
        self.member_ctors = []  # lambdy konstruktorów nie są picklowalne — po fit zbędne
        return self

    def predict_proba(self, X):
        ps = [m.predict_proba(X)[:, 1] for _, m in self.members]
        p = np.mean(ps, axis=0)
        return np.c_[1 - p, p]


def _calibrate(model, X, y):
    """Kalibracja sigmoid (Platt) CHRONOLOGICZNA (audyt v2, P0-8).

    Wcześniej CalibratedClassifierCV(cv=3) — losowe foldy CV mieszały
    przyszłość z przeszłością. Teraz: model bazowy trenowany na pierwszych
    80% wierszy, kalibracja cv='prefit' na ostatnich 20%. Wywołujący MUSI
    podawać wiersze w kolejności czasowej (build_dataset sortuje po czasie,
    a walk-forward bierze prefiksy czasowe — warunek spełniony).
    Przy małej próbce / jednej klasie w segmencie — model surowy na całości."""
    from sklearn.calibration import CalibratedClassifierCV
    if isinstance(model, EnsembleModel):
        return model.fit(X, y)  # ensemble kalibruje członków wewnętrznie
    X, y = np.asarray(X), np.asarray(y)
    if len(y) >= 300 and len(np.unique(y)) == 2:
        split = int(len(y) * 0.8)
        if len(np.unique(y[:split])) == 2 and len(np.unique(y[split:])) == 2:
            try:
                model.fit(X[:split], y[:split])
                cal = CalibratedClassifierCV(model, method="sigmoid",
                                             cv="prefit")
                cal.fit(X[split:], y[split:])
                return cal
            except Exception:
                pass
    model.fit(X, y)
    return model


def _auc(y, p):
    from sklearn.metrics import roc_auc_score
    if len(np.unique(y)) < 2:
        return 0.5
    return float(roc_auc_score(y, p))


def _psi(expected, actual, bins=10):
    """Population Stability Index jednej cechy (dryf rozkładu)."""
    qs = np.unique(np.quantile(expected, np.linspace(0, 1, bins + 1)))
    if len(qs) < 4:
        return 0.0  # za mało odrębnych krawędzi — PSI niewiarygodne, pomijamy
    qs[0], qs[-1] = -np.inf, np.inf
    e = np.histogram(expected, qs)[0] / max(len(expected), 1)
    a = np.histogram(actual, qs)[0] / max(len(actual), 1)
    e = np.clip(e, 1e-4, None)
    a = np.clip(a, 1e-4, None)
    return float(np.sum((a - e) * np.log(a / e)))


def walk_forward(X, y, metas, make_model, folds=4, horizon=HORIZON):
    """Walk-forward czasowy (P0-8): granice foldów na unikalnych
    timestampach, purge + embargo w czasie (patrz _time_folds). Zwraca
    metryki OOS oraz 'fold_test_ts'/'fold_train_ts' — listy timestampów
    per fold (dowód braku leakage, klucz dodany wstecznie zgodnie)."""
    n = len(y)
    if n < MIN_ROWS:
        return None
    oos_p, oos_y = [], []
    train_aucs = []
    fold_test_ts, fold_train_ts = [], []
    for f in _time_folds(metas, folds, horizon):
        tr, te = f["train_idx"], f["test_idx"]
        if len(tr) < 100 or len(te) < 20:
            continue
        model = _calibrate(make_model(), X[tr], y[tr])
        p = model.predict_proba(X[te])[:, 1]
        oos_p.extend(p)
        oos_y.extend(y[te])
        fold_test_ts.append(f["test_ts"])
        fold_train_ts.append(f["train_ts"])
        try:
            train_aucs.append(_auc(y[tr], model.predict_proba(X[tr])[:, 1]))
        except Exception:
            pass
    if not oos_p:
        return None
    oos_p, oos_y = np.array(oos_p), np.array(oos_y)
    return {"auc_oos": _auc(oos_y, oos_p),
            "auc_train": float(np.mean(train_aucs)) if train_aucs else None,
            "accuracy": float(np.mean((oos_p >= 0.5) == (oos_y >= 0.5))),
            "n_oos": int(len(oos_y)), "base_rate": float(np.mean(oos_y)),
            "fold_test_ts": fold_test_ts, "fold_train_ts": fold_train_ts}


def walk_forward_pnl(frames, make_model, folds=4, horizon=HORIZON):
    """Pełny walk-forward z PRAWDZIWYM PnL netto: wymaga cen — liczy zwroty
    z frames. Zwraca metryki + pnl_per_trade i liczbę transakcji."""
    X, y, metas = build_dataset(frames, horizon)
    if len(y) < MIN_ROWS:
        return None
    # zwrot brutto per próbka (do PnL): odtwórz z frames wg metas
    rets = _returns_for_metas(frames, metas, horizon)
    ok = ~np.isnan(rets)
    X, y, rets = X[ok], y[ok], rets[ok]
    metas = [m for m, o in zip(metas, ok) if o]
    trades, pnls, oos_p, oos_y = 0, [], [], []
    train_aucs = []
    fold_test_ts, fold_train_ts = [], []
    for f in _time_folds(metas, folds, horizon):
        tr, te = f["train_idx"], f["test_idx"]
        if len(tr) < 100 or len(te) < 20:
            continue
        model = _calibrate(make_model(), X[tr], y[tr])
        p = model.predict_proba(X[te])[:, 1]
        oos_p.extend(p)
        oos_y.extend(y[te])
        fold_test_ts.append(f["test_ts"])
        fold_train_ts.append(f["train_ts"])
        train_aucs.append(_auc(y[tr], model.predict_proba(X[tr])[:, 1]))
        for j, pj in enumerate(p):
            if pj >= 0.6:  # wejście long; ABSTAIN poniżej progu
                trades += 1
                pnls.append(rets[te[j]] - ROUND_TRIP_COST)
    folds_info = {"fold_test_ts": fold_test_ts, "fold_train_ts": fold_train_ts}
    if not trades:
        return {"auc_oos": _auc(np.array(oos_y), np.array(oos_p)) if oos_y else 0.5,
                "auc_train": float(np.mean(train_aucs)) if train_aucs else None,
                "trades": 0, "pnl_total": 0.0, "pnl_per_trade": 0.0,
                "n_oos": int(len(oos_y)), "base_rate": float(np.mean(oos_y)),
                **folds_info}
    return {"auc_oos": _auc(np.array(oos_y), np.array(oos_p)),
            "auc_train": float(np.mean(train_aucs)) if train_aucs else None,
            "trades": trades, "pnl_total": float(np.sum(pnls)),
            "pnl_per_trade": float(np.mean(pnls)),
            "win_rate": float(np.mean(np.array(pnls) > 0)),
            "n_oos": int(len(oos_y)), "base_rate": float(np.mean(oos_y)),
            **folds_info}


def evaluate_holdout(frames, model_ctor, holdout_frac=0.15, horizon=HORIZON):
    """Niezależny holdout (P0-8 pkt 6): ostatnie `holdout_frac` CZASU to
    zbiór testowy; model trenuje wyłącznie na wcześniejszych próbkach,
    z tym samym purge+embargo co foldy walk-forward. Holdout nie bierze
    udziału w walk-forward ani w wyborze championa (train_candidates
    przycina frames do czasu < początek holdoutu przed walk-forward)."""
    X, y, metas = build_dataset(frames, horizon)
    if len(y) < MIN_ROWS:
        return None
    uniq = sorted({m[0] for m in metas})
    if len(uniq) < 40:
        return None
    hold_start = int(uniq[int(len(uniq) * (1 - holdout_frac))])
    candle = candle_seconds()
    train_idx = np.array([i for i, m in enumerate(metas)
                          if m[0] + 2 * horizon * candle < hold_start])
    hold_idx = np.array([i for i, m in enumerate(metas)
                         if m[0] >= hold_start])
    if len(train_idx) < 100 or len(hold_idx) < 20:
        return None
    model = _calibrate(model_ctor(), X[train_idx], y[train_idx])
    p = model.predict_proba(X[hold_idx])[:, 1]
    rets = _returns_for_metas(frames, metas, horizon)
    pnls = [rets[hold_idx[j]] - ROUND_TRIP_COST
            for j, pj in enumerate(p)
            if pj >= 0.6 and not np.isnan(rets[hold_idx[j]])]
    return {"auc_oos": _auc(y[hold_idx], p),
            "accuracy": float(np.mean((p >= 0.5) == (y[hold_idx] >= 0.5))),
            "n_holdout": int(len(hold_idx)), "n_train": int(len(train_idx)),
            "holdout_start_ts": hold_start,
            "train_max_ts": int(max(metas[i][0] for i in train_idx)),
            "trades": int(len(pnls)),
            "pnl_per_trade": float(np.mean(pnls)) if pnls else 0.0,
            "base_rate": float(np.mean(y[hold_idx]))}


def _promotion_decision(champ_metrics, challenger_metrics):
    """Awans championa (audyt v2, P2-20): challenger musi mieć (a) >= 10
    transakcji, (b) pnl_per_trade > championa (po kosztach — PnL jest netto),
    ORAZ (c) auc_oos >= auc_oos championa - 0.02. Zwraca (bool, powód)."""
    trades = challenger_metrics.get("trades", 0) or 0
    if trades < 10:
        return False, (f"odrzucony: za mało transakcji challengera "
                       f"({trades} < 10)")
    c_pnl = challenger_metrics.get("pnl_per_trade", 0.0) or 0.0
    h_pnl = champ_metrics.get("pnl_per_trade", 0.0) or 0.0
    if not c_pnl > h_pnl:
        return False, (f"odrzucony: brak przewagi PnL/trade nad championem "
                       f"({c_pnl:.6f} <= {h_pnl:.6f}, po kosztach)")
    c_auc = challenger_metrics.get("auc_oos", 0.5)
    h_auc = champ_metrics.get("auc_oos", 0.5)
    if c_auc is None:
        c_auc = 0.5
    if h_auc is None:
        h_auc = 0.5
    if c_auc < h_auc - 0.02:
        return False, (f"odrzucony: auc_oos challengera {c_auc:.3f} < "
                       f"auc_oos championa {h_auc:.3f} - 0.02 (P2-20)")
    return True, ("przewaga PnL nad championem przy auc_oos w tolerancji "
                  "0.02 (P2-20)")


# ------------------------------------------------------------------ trening i rejestr
def _save_artifact(version, model):
    os.makedirs(MODELS_DIR, exist_ok=True)
    path = os.path.join(MODELS_DIR, f"{version}.pkl")
    with open(path, "wb") as fh:
        pickle.dump(model, fh)
    return path


def _register(conn, version, mtype, status, metrics, rows, artifact):
    conn.execute(
        "INSERT OR REPLACE INTO ml_models(version, model_type, status, metrics,"
        " params, trained_at, train_rows, artifact_path) VALUES (?,?,?,?,?,?,?,?)",
        (version, mtype, status, json.dumps(metrics), json.dumps({"horizon": HORIZON}),
         db.now(), rows, artifact))
    conn.commit()


def current_champion(conn):
    row = conn.execute("SELECT * FROM ml_models WHERE status='champion' "
                       "ORDER BY trained_at DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def train_candidates(conn, frames, force=False):
    """Trenuje kandydatów na pooled danych wszystkich symboli, ocenia
    walk-forward, wybiera challengera i ewentualnie awansuje na championa.
    Zwraca raport treningu (uczciwy: także gdy brak awansu)."""
    X, y, metas = build_dataset(frames)
    if len(y) < MIN_ROWS:
        return {"trained": False, "reason": f"za mało danych ({len(y)} < {MIN_ROWS})"}
    # Holdout (P0-8 pkt 6): ostatnie 15% czasu NIE wchodzi do walk-forward
    # ani wyboru championa — walk-forward dostaje frames przycięte do
    # świec < początek holdoutu (etykiety przy granicy odpadają same,
    # bo przyszła świeca nie istnieje w przyciętych frames).
    uniq_ts = sorted({m[0] for m in metas})
    holdout_start = (int(uniq_ts[int(len(uniq_ts) * 0.85)])
                     if len(uniq_ts) >= 40 else None)
    if holdout_start is not None:
        wf_frames = {sym: df[df["open_time"] < holdout_start]
                     for sym, df in frames.items()
                     if df is not None and (df["open_time"] < holdout_start).any()}
    else:
        wf_frames = frames
    last = conn.execute("SELECT MAX(trained_at) m FROM ml_models").fetchone()["m"]
    newest_data = max(m[0] for m in metas)
    if not force and last and newest_data <= last:
        return {"trained": False, "reason": "brak nowych danych od ostatniego treningu"}
    models = candidate_models()
    results = {}
    fitted = {}
    for name, ctor in models.items():
        try:
            wf = walk_forward_pnl(wf_frames, ctor)
            if wf is None:
                continue
            # finalny fit na całości (predykcja na żywo) — dopuszczalny,
            # bo kalibracja wewnątrz _calibrate jest chronologiczna,
            # a ocena modelu pochodzi z walk-forward i holdoutu powyżej
            full = _calibrate(ctor(), X, y)
            results[name] = wf
            fitted[name] = full
        except Exception as e:
            results[name] = {"error": str(e)[:150]}
    ok_models = {k: v for k, v in results.items() if "error" not in v}
    if not ok_models:
        return {"trained": False, "reason": "wszystkie modele padły", "results": results}
    # ensemble z modeli, które przeszły walk-forward
    if len(ok_models) >= 2:
        try:
            ctors = [(k, candidate_models()[k]) for k in ok_models
                     if k in candidate_models()]
            wf_ens = walk_forward_pnl(wf_frames, lambda: EnsembleModel(ctors))
            if wf_ens:
                results["ensemble"] = wf_ens
                ens = EnsembleModel(ctors)
                ens.fit(X, y)
                fitted["ensemble"] = ens
                ok_models["ensemble"] = wf_ens
        except Exception as e:
            results["ensemble"] = {"error": str(e)[:150]}
    # dryf cech: ostatnie 20% vs pierwsze 50% próbek; PSI tylko dla cech
    # ciągłych (>=5 unikalnych wartości — dla dyskretnych kosze kwantylowe
    # degenerują się i zawyżają PSI)
    split = len(X) // 2
    recent = X[int(len(X) * 0.8):]
    psi_vals = [_psi(X[:split, j], recent[:, j]) for j in range(X.shape[1])
                if len(np.unique(X[:split, j])) >= 5]
    drift = {"psi_max": float(np.max(psi_vals)), "psi_mean": float(np.mean(psi_vals)),
             "drift_alert": bool(np.max(psi_vals) > 0.25)}
    # wybór challengera: PnL netto per transakcja, potem AUC
    def score(name):
        r = ok_models[name]
        return (r.get("pnl_per_trade", 0.0), r.get("auc_oos", 0.5))
    best = max(ok_models, key=score)
    # metryki holdoutu per model (model holdoutowy trenuje tylko na danych
    # sprzed holdoutu — patrz evaluate_holdout); holdout NIE wpływa na wybór
    holdouts = {}
    for name in ok_models:
        try:
            if name == "ensemble":
                ectors = [(k, candidate_models()[k]) for k in ok_models
                          if k in candidate_models()]
                holdouts[name] = evaluate_holdout(
                    frames, lambda: EnsembleModel(ectors))
            else:
                holdouts[name] = evaluate_holdout(frames, candidate_models()[name])
        except Exception:
            holdouts[name] = None
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    champ = current_champion(conn)
    report = {"trained": True, "rows": int(len(y)), "models": results,
              "drift": drift, "challenger": best,
              "holdout": holdouts.get(best),
              "holdout_start_ts": holdout_start}
    for name, wf in ok_models.items():
        overfit = None
        if wf.get("auc_train") is not None:
            overfit = round(wf["auc_train"] - wf["auc_oos"], 3)
        metrics = {**wf, "overfit_gap": overfit, "drift": drift,
                   "holdout": holdouts.get(name)}
        version = f"ML-{stamp}-{name.upper()}"
        artifact = _save_artifact(version, fitted[name])
        status = "challenger" if name == best else "retired"
        _register(conn, version, name, status, metrics, int(len(y)), artifact)
        if name == best:
            report["challenger_version"] = version
    # awans: brak championa albo bramka P2-20 (PnL/trade + AUC w tolerancji
    # 0.02 + >= 10 transakcji); powód odrzucenia trafia do raportu treningu
    if champ is None:
        promote = True
        reason = "pierwszy champion"
    else:
        cm = json.loads(champ["metrics"] or "{}")
        promote, decision_reason = _promotion_decision(cm, ok_models[best])
        reason = decision_reason if promote else \
            f"champion utrzymany: {decision_reason}"
    if promote:
        conn.execute("UPDATE ml_models SET status='retired' WHERE status='champion'")
        conn.execute("UPDATE ml_models SET status='champion' WHERE version=?",
                     (report["challenger_version"],))
        conn.commit()
    report["promoted"] = promote
    report["promotion_reason"] = reason
    report["challenger_rejected_reason"] = None if promote else reason
    db.log_audit(conn, "ml_training", True, {"challenger": best, "promoted": promote,
                                             "rows": int(len(y)), "drift": drift})
    return report


def rollback(conn):
    """Przywraca poprzedniego championa (najnowszy retired z najlepszym PnL),
    gdy bieżący champion ma alert dryfu w metrykach. Zwraca info albo None."""
    champ = current_champion(conn)
    if not champ:
        return None
    metrics = json.loads(champ["metrics"] or "{}")
    if not (metrics.get("drift") or {}).get("drift_alert"):
        return {"rolled_back": False, "reason": "brak alertu dryfu u championa"}
    rows = conn.execute("SELECT * FROM ml_models WHERE status='retired' "
                        "ORDER BY trained_at DESC").fetchall()
    if not rows:
        return {"rolled_back": False, "reason": "brak poprzedniego modelu"}
    prev = dict(rows[0])
    conn.execute("UPDATE ml_models SET status='retired' WHERE version=?",
                 (champ["version"],))
    conn.execute("UPDATE ml_models SET status='champion' WHERE version=?",
                 (prev["version"],))
    conn.commit()
    db.log_audit(conn, "ml_rollback", True,
                 {"from": champ["version"], "to": prev["version"]})
    return {"rolled_back": True, "from": champ["version"], "to": prev["version"]}


# ------------------------------------------------------------------ predykcja
_champion_cache = {}


def load_champion_model(conn):
    champ = current_champion(conn)
    if not champ or not champ.get("artifact_path"):
        return None, None
    if _champion_cache.get("version") == champ["version"]:
        return _champion_cache["model"], champ
    try:
        with open(champ["artifact_path"], "rb") as fh:
            model = pickle.load(fh)
        _champion_cache.update({"version": champ["version"], "model": model})
        return model, champ
    except Exception:
        return None, champ


def predict_for_symbol(conn, df):
    """Predykcja championa dla ostatniej świecy. ABSTAIN przy niskiej pewności
    albo braku modelu — system MUSI umieć nie handlować."""
    model, champ = load_champion_model(conn)
    if model is None or df is None or len(df) < 80:
        return {"action": "ABSTAIN", "p_up": None, "model_version": None,
                "reason": "brak championa/danych"}
    row = feature_row(df)
    if row is None:
        return {"action": "ABSTAIN", "p_up": None,
                "model_version": champ["version"], "reason": "cechy niekompletne"}
    try:
        p = float(model.predict_proba(row)[0, 1])
    except Exception as e:
        return {"action": "ABSTAIN", "p_up": None,
                "model_version": champ["version"], "reason": f"błąd modelu: {e}"}
    if abs(p - 0.5) < ABSTAIN_MARGIN:
        action = "ABSTAIN"
    else:
        action = "BUY" if p > 0.5 else "SELL"
    return {"action": action, "p_up": round(p, 4),
            "model_version": champ["version"],
            "model_type": champ["model_type"]}
