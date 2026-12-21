"""Tygodniowy ranking ewolucji strategii (rozdz. 24).

Użycie: python3 run_evolution.py
Liczy ranking labu wg wag z evolution.WEIGHTS, dzieli populację
20/30/30/20 (zachowaj/optymalizuj/kombinuj/eksploruj), aktualizuje
poziomy readiness (rozdz. 37), zapisuje raport JSON do reports/
i wpis 'evolution' w audit_log. Nie kasuje historii, nie promuje
strategii na podstawie pojedynczego wyniku; nowe wersje (nowe ID)
tworzy wyłącznie evolution.spawn_new_version.
"""
import json
import os
from datetime import datetime, timezone

import db
import evolution


def main():
    conn = db.connect()
    db.init_db(conn)
    ranking = evolution.rank_strategies(conn)
    split = evolution.evolution_split(ranking)
    levels = {}
    for row in ranking:
        levels[row["portfolio"]] = evolution.readiness_level(conn, row["portfolio"])
    eligible = [r for r in ranking if r["score"] >= 0]
    result = {
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "lab_strategies": len(ranking),
        "eligible_min_sample": len(eligible),
        "weights": evolution.WEIGHTS,
        "split_counts": {k: len(v) for k, v in split.items()},
        "split": {k: [r["portfolio"] for r in v] for k, v in split.items()},
        "top10": ranking[:10],
        "bottom10": ranking[-10:],
        "readiness_levels": levels,
    }
    os.makedirs("reports", exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    path = os.path.join("reports", f"evolution_{stamp}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    db.log_audit(conn, "evolution", True, {
        "report": path,
        "lab_strategies": len(ranking),
        "eligible_min_sample": len(eligible),
        "split_counts": result["split_counts"],
        "top1": ranking[0]["portfolio"] if ranking else None,
    })
    conn.commit()
    conn.close()
    print(f"Ranking ewolucji: {len(ranking)} strategii labu, "
          f"{len(eligible)} z minimalną próbą (>= {evolution.MIN_TRADES} transakcji).")
    print(f"Podział 20/30/30/20: {result['split_counts']}")
    if ranking:
        top = ranking[0]
        print(f"Top 1: {top['portfolio']} score={top['score']} "
              f"net={top['net_pnl']} USD, transakcji={top['trades']}")
    print(f"[Zapisano: {path}]")


if __name__ == "__main__":
    main()
