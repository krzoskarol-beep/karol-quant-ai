"""Wskaźniki techniczne (czysty pandas/numpy) + cechy do ML i pamięci historycznej."""
import numpy as np
import pandas as pd


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def sma(s, n):
    return s.rolling(n).mean()


def rsi(close, n=14):
    d = close.diff()
    gain = d.clip(lower=0).rolling(n).mean()
    loss = (-d.clip(upper=0)).rolling(n).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50.0)


def macd(close, fast=12, slow=26, signal=9):
    m = ema(close, fast) - ema(close, slow)
    return m, ema(m, signal), m - ema(m, signal)


def bollinger(close, n=20, k=2.0):
    mid = sma(close, n)
    sd = close.rolling(n).std()
    return mid + k * sd, mid, mid - k * sd


def atr(df, n=14):
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - df["close"].shift()).abs(),
                    (df["low"] - df["close"].shift()).abs()], axis=1).max(axis=1)
    return tr.rolling(n).mean()


def donchian(df, n=20):
    return df["high"].rolling(n).max(), df["low"].rolling(n).min()


def add_indicators(df):
    """Zwraca kopię df z kolumnami wskaźników (używane przez strategie i agentów)."""
    d = df.copy()
    c = d["close"]
    d["ema_fast"] = ema(c, 9)
    d["ema_slow"] = ema(c, 21)
    d["ema_50"] = ema(c, 50)
    d["ema_200"] = ema(c, 200) if len(d) >= 200 else ema(c, max(10, len(d) // 2))
    d["rsi"] = rsi(c)
    m, s, h = macd(c)
    d["macd"], d["macd_signal"], d["macd_hist"] = m, s, h
    up, mid, low = bollinger(c)
    d["bb_up"], d["bb_mid"], d["bb_low"] = up, mid, low
    d["atr"] = atr(d)
    d["dc_up"], d["dc_low"] = donchian(d)
    d["vol_sma"] = sma(d["volume"], 20)
    d["ret_1"] = c.pct_change()
    d["volatility"] = d["ret_1"].rolling(24).std()
    return d


def feature_vector(row):
    """Wektor cech sytuacji rynkowej — do wyszukiwania podobnych sytuacji (rozdz. 36)."""
    def g(k, default=0.0):
        v = row.get(k, default)
        return float(v) if v is not None and not (isinstance(v, float) and np.isnan(v)) else default
    return np.array([
        g("rsi") / 100.0,
        np.tanh(g("macd_hist") / (g("close", 1.0) * 0.01 + 1e-9)),
        (g("close") - g("ema_50")) / (g("close", 1.0) + 1e-9) * 10,
        (g("close") - g("bb_mid")) / ((g("bb_up") - g("bb_low")) + 1e-9),
        g("volatility", 0.01) * 100,
        g("ret_1") * 100,
    ])


class NumpyLogistic:
    """Własna regresja logistyczna na numpy (fallback, gdy brak sklearn) — rozdz. 23/71-80."""

    def __init__(self, lr=0.1, epochs=300, l2=0.01):
        self.lr, self.epochs, self.l2 = lr, epochs, l2
        self.w = None
        self.mu = None
        self.sd = None

    def fit(self, X, y):
        X = np.asarray(X, float)
        y = np.asarray(y, float)
        self.mu, self.sd = X.mean(axis=0), X.std(axis=0) + 1e-9
        Xn = (X - self.mu) / self.sd
        self.w = np.zeros(Xn.shape[1] + 1)
        Xb = np.c_[np.ones(len(Xn)), Xn]
        for _ in range(self.epochs):
            p = 1 / (1 + np.exp(-Xb @ self.w))
            grad = Xb.T @ (p - y) / len(y) + self.l2 * np.r_[0, self.w[1:]]
            self.w -= self.lr * grad
        return self

    def predict_proba(self, X):
        X = np.asarray(X, float)
        Xn = (X - self.mu) / self.sd
        Xb = np.c_[np.ones(len(Xn)), Xn]
        return 1 / (1 + np.exp(-Xb @ self.w))
