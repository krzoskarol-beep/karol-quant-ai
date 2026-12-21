"""AI CAPITAL PROTECTION (rozdz. 25) — centralna ochrona wypracowanego zysku.

Warianty: A=50%, B=60%, C=70%, D=80%, E=90% zachowania peak profit,
F = dynamiczna wg ATR, G = dynamiczna wg zmienności, H = model ryzyka (crash score).
Wzór ze specyfikacji:
  peak_profit      = max(previous_peak_profit, current_equity - initial_capital)
  protected_profit = peak_profit * protection_ratio
  exit_threshold   = initial_capital + protected_profit
Ochrona aktywna dopiero po minimalnym zysku; próg NIGDY nie obniżany w cyklu.
"""
import json

import db

MIN_PROFIT_ACTIVATION = 0.02  # aktywacja po zysku >= 2% kapitału początkowego
VARIANTS = {"A": 0.50, "B": 0.60, "C": 0.70, "D": 0.80, "E": 0.90,
            "F": None, "G": None, "H": None}  # None = dynamiczne

_state = {}  # pid -> {variant, peak_profit, exit_threshold, active}


def set_variant(pid, variant):
    _state.setdefault(pid, {})["variant"] = variant


def _ratio(variant, ctx):
    if variant in ("A", "B", "C", "D", "E"):
        return VARIANTS[variant]
    if variant == "F":  # ATR: im większy ATR względem ceny, tym luźniejsza ochrona
        atr_rel = ctx.get("atr_rel", 0.01)
        return max(0.40, min(0.90, 0.90 - atr_rel * 8))
    if variant == "G":  # zmienność portfela/rynku
        vol = ctx.get("volatility", 0.01)
        return max(0.40, min(0.92, 0.92 - vol * 6))
    if variant == "H":  # model ryzyka: crash score podnosi ochronę
        crash = ctx.get("crash_score", 20)
        return max(0.50, min(0.97, 0.55 + crash / 200.0))
    return 0.70


def update(conn, pid, equity, initial_capital, variant="C", ctx=None):
    """Aktualizuje stan ochrony po każdej aktualizacji rynku.

    Zwraca dict stanu; gdy equity <= exit_threshold i ochrona aktywna —
    'triggered': True (cykl powinien zamknąć pozycje i zablokować nowe zakupy).
    """
    ctx = ctx or {}
    st = _state.setdefault(pid, {"variant": variant, "peak_profit": 0.0,
                                 "exit_threshold": None, "active": False})
    st["variant"] = variant
    profit = equity - initial_capital
    st["peak_profit"] = max(st["peak_profit"], profit)
    if st["peak_profit"] >= MIN_PROFIT_ACTIVATION * initial_capital:
        st["active"] = True
    triggered = False
    if st["active"]:
        ratio = _ratio(variant, ctx)
        protected = st["peak_profit"] * ratio
        new_threshold = initial_capital + protected
        # próg nigdy nie obniżany podczas aktywnego cyklu
        if st["exit_threshold"] is None or new_threshold > st["exit_threshold"]:
            st["exit_threshold"] = new_threshold
        if equity <= st["exit_threshold"]:
            triggered = True
            db.log_audit(conn, "protection", True,
                         {"portfolio": pid, "variant": variant, "equity": equity,
                          "threshold": st["exit_threshold"], "triggered": True})
            # po triggerze cykl się zamyka — reset stanu ochrony
            st["peak_profit"] = 0.0
            st["exit_threshold"] = None
            st["active"] = False
    st["current_profit"] = profit
    st["drawdown_from_peak"] = (st["peak_profit"] - profit)
    conn.commit()
    return {**st, "triggered": triggered}


def state(pid):
    return _state.get(pid, {})
