"""Dashboard: statyczny, mobile-friendly HTML generowany z danych SQLite.

Pokazuje: portfele główne, ranking labu, crash risk, okazje, manipulacje.
Użycie: python3 dashboard.py  -> dashboard.html w katalogu projektu.
"""
import html
import json
import os

import config
import db
import market_data


def generate(conn, path=None):
    path = path or os.path.join(config.BASE_DIR, "dashboard.html")
    # Audyt v2 (P1-15): status danych na dashboardzie — świeżość cen per
    # symbol z tego samego mechanizmu jakości co API i broker.
    prices, quality = market_data.latest_prices_with_quality(conn)
    fresh_n = sum(1 for q in quality.values() if q.ok)
    problems = [f"{s}: {q.reason}" for s, q in quality.items() if not q.ok]
    data_status_txt = (f"{fresh_n}/{len(quality)} symboli świeżych; "
                       f"tryb wykonania: {config.EXECUTION_MODE}"
                       + (f"; PROBLEMY: {'; '.join(problems)}" if problems else ""))
    from broker import PaperBroker
    broker = PaperBroker(conn)
    main, lab = [], []
    for pf in conn.execute("SELECT * FROM portfolios ORDER BY kind, id").fetchall():
        val = broker.equity(pf["id"], prices)  # bez fallbacku do avg_price (Etap 1.2)
        eq = val["equity"]  # audyt v6: None przy niekompletnej wycenie
        row = (pf, eq, (eq / pf["initial_capital"] - 1) * 100
               if eq is not None and pf["initial_capital"] else None)
        (main if pf["kind"] == "main" else lab).append(row)
    lab.sort(key=lambda x: x[1] if x[1] is not None else float("-inf"),
             reverse=True)
    crash = conn.execute("SELECT payload FROM signals WHERE source='crash' ORDER BY ts DESC LIMIT 1").fetchone()
    crash_txt = "brak danych"
    if crash:
        p = json.loads(crash["payload"])
        crash_txt = f"{p['score']}/100 — {p['band']}"
    opps = conn.execute("SELECT symbol, score FROM signals WHERE source='opportunity' "
                        "AND ts=(SELECT MAX(ts) FROM signals) GROUP BY symbol ORDER BY score DESC LIMIT 8").fetchall()

    def table(rows, limit=None):
        out = []
        for pf, eq, pct in (rows[:limit] if limit else rows):
            if eq is None or pct is None:
                # audyt v6: niekompletna wycena jawnie, nie fikcyjna liczba
                out.append(f"<tr><td>{html.escape(pf['name'])}</td>"
                           f"<td>brak wyceny (niekompletna)</td><td>—</td>"
                           f"<td>L{pf['readiness_level']}</td></tr>")
                continue
            color = "#1a7f37" if pct >= 0 else "#b42318"
            out.append(f"<tr><td>{html.escape(pf['name'])}</td><td>{eq:,.2f}</td>"
                       f"<td style='color:{color}'>{pct:+.2f}%</td><td>L{pf['readiness_level']}</td></tr>")
        return "\n".join(out)

    opp_html = "\n".join(f"<li>{html.escape(o['symbol'])}: {o['score']}/100</li>" for o in opps) or "<li>brak</li>"
    doc = f"""<!DOCTYPE html><html lang="pl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>KAROL QUANT AI — Dashboard</title>
<style>body{{font-family:system-ui,sans-serif;margin:16px;max-width:900px}}
table{{border-collapse:collapse;width:100%;margin-bottom:24px}}
td,th{{border:1px solid #ccc;padding:6px 8px;text-align:left;font-size:14px}}
.card{{background:#f4f4f5;border-radius:10px;padding:12px 16px;margin-bottom:16px}}</style></head>
<body><h1>KAROL QUANT AI</h1><p>Paper trading — kapitał wyłącznie symulacyjny.</p>
<div class="card"><h2>Status danych</h2><p>{html.escape(data_status_txt)}</p></div>
<div class="card"><h2>Crash Risk</h2><p style="font-size:22px">{html.escape(crash_txt)}</p></div>
<h2>Portfele główne (12)</h2><table><tr><th>Nazwa</th><th>Equity USD</th><th>Wynik</th><th>Readiness</th></tr>
{table(main)}</table>
<h2>AI QUANT LAB — TOP 15 ze 100</h2><table><tr><th>Wariant</th><th>Equity USD</th><th>Wynik</th><th>Readiness</th></tr>
{table(lab, 15)}</table>
<div class="card"><h2>Okazje (Opportunity Score)</h2><ul>{opp_html}</ul></div>
<p>Ceny: BTC {prices.get('BTCUSDT', 0):,.0f} / ETH {prices.get('ETHUSDT', 0):,.0f} USD</p>
</body></html>"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    return path


if __name__ == "__main__":
    conn = db.connect()
    db.init_db(conn)
    print(generate(conn))
    conn.close()
