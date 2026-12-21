"""INTELIGENTNA ALOKACJA KAPITAŁU (rozdz. 32).

Metody: Equal Weight, Risk Parity, Inverse Volatility, Minimum Variance,
Hierarchical Risk Parity (HRP), ograniczony Fractional Kelly, dynamiczna
wg jakości sygnałów. Uwzględnia korelacje — silnie skorelowane aktywa nie są
traktowane jako niezależne inwestycje. Gotówka 0-100%. Realokacja tylko,
gdy przewaga po kosztach przekracza próg.
"""
import numpy as np

METHODS = ["equal_weight", "risk_parity", "inverse_volatility", "minimum_variance",
           "hrp", "fractional_kelly", "signal_quality"]
REALLOC_MIN_EDGE = 0.01  # min. przewaga po kosztach (1%)


def _cov(returns):
    R = np.array(returns, float)
    if R.ndim == 1:
        R = R.reshape(1, -1)
    return np.cov(R), R


def equal_weight(n):
    return np.ones(n) / n


def inverse_volatility(returns):
    cov, _ = _cov(returns)
    vol = np.sqrt(np.diag(cov)) + 1e-12
    w = (1 / vol)
    return w / w.sum()


def risk_parity(returns, iters=200):
    """Risk Parity przez scipy SLSQP: równe wkłady ryzyka (z fallbackiem na inv-vol)."""
    cov, _ = _cov(returns)
    n = cov.shape[0]
    try:
        from scipy.optimize import minimize

        def objective(w):
            port_var = w @ cov @ w
            if port_var <= 0:
                return 1e6
            rc = w * (cov @ w) / port_var
            return float(np.sum((rc - 1.0 / n) ** 2))

        res = minimize(objective, np.ones(n) / n, method="SLSQP",
                       bounds=[(0.0, 1.0)] * n,
                       constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}])
        if res.success or res.fun < 0.01:
            w = np.maximum(res.x, 0)
            return w / w.sum()
    except Exception:
        pass
    return inverse_volatility(returns)


def minimum_variance(returns, iters=300, lr=0.05):
    """Minimum Variance przez scipy SLSQP (fallback: gradient projekcyjny)."""
    cov, _ = _cov(returns)
    n = cov.shape[0]
    try:
        from scipy.optimize import minimize
        res = minimize(lambda w: float(w @ cov @ w), np.ones(n) / n, method="SLSQP",
                       bounds=[(0.0, 1.0)] * n,
                       constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}])
        if res.success:
            w = np.maximum(res.x, 0)
            return w / w.sum()
    except Exception:
        pass
    w = np.ones(n) / n
    for _ in range(iters):
        grad = 2 * cov @ w
        w = np.maximum(w - lr * grad, 0)
        s = w.sum()
        w = w / s if s > 0 else np.ones(n) / n
    return w


def hrp(returns):
    """Uproszczone HRP: grupowanie wg korelacji + inverse-vol wewnątrz/na zewnątrz klastrów."""
    cov, R = _cov(returns)
    n = cov.shape[0]
    if n == 1:
        return np.ones(1)
    corr = np.corrcoef(R)
    # klastry: aktywa o korelacji > 0.8 z pierwszym elementem klastra
    clusters, used = [], set()
    for i in range(n):
        if i in used:
            continue
        cl = [i]
        used.add(i)
        for j in range(i + 1, n):
            if j not in used and corr[i, j] > 0.8:
                cl.append(j)
                used.add(j)
        clusters.append(cl)
    vol = np.sqrt(np.diag(cov)) + 1e-12
    cluster_w = []
    for cl in clusters:
        iv = (1 / vol[cl])
        cluster_w.append(iv / iv.sum())
    # waga klastra ~ odwrotność wariancji reprezentanta (średnia zwrotów klastra)
    reps = np.array([R[cl].mean(axis=0) for cl in clusters])
    rep_vol = reps.std(axis=1) + 1e-12
    cw = (1 / rep_vol)
    cw = cw / cw.sum()
    w = np.zeros(n)
    for k, cl in enumerate(clusters):
        for idx, j in enumerate(cl):
            w[j] = cw[k] * cluster_w[k][idx]
    return w / w.sum()


def fractional_kelly(returns, fraction=0.25, cap=0.30):
    """Kelly ograniczony: w_i = fraction * mu_i/var_i, przycięte do [0, cap]."""
    cov, R = _cov(returns)
    mu = R.mean(axis=1)
    var = np.diag(cov) + 1e-12
    w = np.clip(fraction * mu / var, 0, cap)
    s = w.sum()
    return w / s if s > 1 else w  # reszta = gotówka


def signal_quality(signals):
    """signals: {symbol: score 0..1}; wagi proporcjonalne do jakości sygnału."""
    keys = list(signals)
    v = np.array([max(0.0, signals[k]) for k in keys])
    s = v.sum()
    return v / s if s > 0 else np.ones(len(keys)) / len(keys)


def allocate(method_idx, returns_by_symbol, signals=None):
    """Zwraca {symbol: waga} dla metody o indeksie (0-6) + udział gotówki."""
    symbols = list(returns_by_symbol)
    returns = [returns_by_symbol[s] for s in symbols]
    idx = method_idx % len(METHODS)
    method = METHODS[idx]
    if method == "equal_weight":
        w = equal_weight(len(symbols))
    elif method == "risk_parity":
        w = risk_parity(returns)
    elif method == "inverse_volatility":
        w = inverse_volatility(returns)
    elif method == "minimum_variance":
        w = minimum_variance(returns)
    elif method == "hrp":
        w = hrp(returns)
    elif method == "fractional_kelly":
        w = fractional_kelly(returns)
    else:
        w = signal_quality(signals or {s: 0.5 for s in symbols})
    cash = max(0.0, 1.0 - float(w.sum()))
    return {"weights": {s: round(float(w[i]), 4) for i, s in enumerate(symbols)},
            "cash_pct": round(cash, 4), "method": method}


def should_reallocate(current, target, cost_rate=0.001):
    """Realokacja tylko przy przewadze po kosztach powyżej progu (rozdz. 32)."""
    turnover = sum(abs(target.get(k, 0) - current.get(k, 0)) for k in
                   set(current) | set(target)) / 2
    cost = turnover * cost_rate
    return {"turnover": round(turnover, 4), "est_cost": round(cost, 5),
            "go": turnover > REALLOC_MIN_EDGE and cost < turnover * 0.1}
