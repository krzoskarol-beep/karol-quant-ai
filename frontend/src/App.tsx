import { useCallback, useEffect, useMemo, useState } from "react";

type AnyRow = Record<string, any>;

const token = () => localStorage.getItem("quant_token") || "";
async function api(path: string, opts: RequestInit = {}): Promise<any> {
  const r = await fetch(path, {
    ...opts,
    headers: { "X-API-Token": token(), ...(opts.headers || {}) },
  });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}

function EquityChart({ data }: { data: AnyRow[] }) {
  const pts = useMemo(() => {
    if (!data || data.length < 2) return "";
    const vals = data.map((d) => d.equity as number);
    const min = Math.min(...vals), max = Math.max(...vals);
    const span = max - min || 1;
    return data
      .map((d, i) => `${(i / (data.length - 1)) * 700},${110 - ((d.equity - min) / span) * 100}`)
      .join(" ");
  }, [data]);
  if (!data || data.length < 2) return <p>Brak danych krzywej kapitału.</p>;
  return (
    <svg viewBox="0 0 700 120" width="100%" height="120" role="img" aria-label="Krzywa kapitału">
      <polyline points={pts} fill="none" stroke="#f0b90b" strokeWidth="2" />
    </svg>
  );
}

export default function App() {
  const [tab, setTab] = useState("portfolios");
  const [theme, setTheme] = useState(localStorage.getItem("quant_theme") || "dark");
  const [summary, setSummary] = useState<AnyRow | null>(null);
  const [portfolios, setPortfolios] = useState<AnyRow[]>([]);
  const [ranking, setRanking] = useState<AnyRow[]>([]);
  const [trades, setTrades] = useState<AnyRow[]>([]);
  const [positions, setPositions] = useState<AnyRow[]>([]);
  const [ml, setMl] = useState<AnyRow[]>([]);
  const [services, setServices] = useState<AnyRow | null>(null);
  const [risk, setRisk] = useState<AnyRow | null>(null);
  const [investors, setInvestors] = useState<AnyRow>({ investors: [], trades: [] });
  const [curve, setCurve] = useState<AnyRow[]>([]);
  const [curvePid, setCurvePid] = useState("main_core");
  const [filter, setFilter] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("quant_theme", theme);
  }, [theme]);

  const load = useCallback(async () => {
    try {
      setError("");
      const [s, p, r, t, pos, m, sv, rk, inv] = await Promise.all([
        api("/api/summary"), api("/api/portfolios"), api("/api/ranking"),
        api("/api/trades?limit=100"), api("/api/positions"), api("/api/ml"),
        api("/api/services"), api("/api/risk"), api("/api/investors"),
      ]);
      setSummary(s); setPortfolios(p); setRanking(r); setTrades(t);
      setPositions(pos); setMl(m.models || []); setServices(sv);
      setRisk(rk); setInvestors(inv);
    } catch (e: any) {
      setError(String(e.message || e));
    }
  }, []);

  useEffect(() => { load(); const id = setInterval(load, 60000); return () => clearInterval(id); }, [load]);
  useEffect(() => { api(`/api/equity-curve?portfolio_id=${curvePid}`).then(setCurve).catch(() => {}); }, [curvePid]);

  const stop = async (on: boolean) => {
    if (!confirm(on ? "Włączyć GLOBALNY STOP handlu?" : "Wznowić handel?")) return;
    await api(on ? "/api/emergency-stop" : "/api/emergency-resume", { method: "POST" });
    load();
  };

  const filtered = portfolios.filter((p) =>
    !filter || `${p.id} ${p.family} ${p.name}`.toLowerCase().includes(filter.toLowerCase()));

  const fmt = (n: any, d = 2) =>
    n === null || n === undefined ? "—" : Number(n).toLocaleString("pl-PL", { maximumFractionDigits: d });

  return (
    <div>
      <header>
        <h1>Karol Quant AI</h1>
        <span style={{ color: "var(--muted)", fontSize: 12 }}>PAPER TRADING</span>
        {["portfolios", "ranking", "positions", "trades", "ml", "copy", "risk", "services"].map((t) => (
          <button key={t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>
            {t === "ml" ? "ML" : t[0].toUpperCase() + t.slice(1)}
          </button>
        ))}
        <span style={{ flex: 1 }} />
        <input placeholder="Token API" type="password" defaultValue={token()}
          onChange={(e) => localStorage.setItem("quant_token", e.target.value)} style={{ width: 130 }} />
        <button onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>
          {theme === "dark" ? "Jasny" : "Ciemny"}
        </button>
        <button onClick={load}>Odśwież</button>
      </header>
      <main>
        {error && <div className="stop-banner">Błąd API: {error}</div>}
        {summary?.global_stop && <div className="stop-banner">GLOBAL STOP AKTYWNY — handel wstrzymany</div>}
        {summary && (
          <div className="cards">
            <div className="card"><div className="v">{fmt(summary.total_equity, 0)} $</div><div className="k">Kapitał łączny</div></div>
            <div className="card"><div className="v">{summary.portfolios}</div><div className="k">Portfele</div></div>
            <div className="card"><div className="v">{summary.open_positions}</div><div className="k">Otwarte pozycje</div></div>
            <div className="card"><div className="v">{summary.trades}</div><div className="k">Transakcje</div></div>
            <div className="card"><div className="v">{summary.decisions}</div><div className="k">Decyzje</div></div>
          </div>
        )}

        <div className="panel">
          <h2>Krzywa kapitału</h2>
          <div className="row">
            <select value={curvePid} onChange={(e) => setCurvePid(e.target.value)}>
              {portfolios.slice(0, 200).map((p) => <option key={p.id} value={p.id}>{p.id}</option>)}
            </select>
            <a href="/api/export/trades?fmt=csv" download>Eksport transakcji CSV</a>
            <a href="/api/export/portfolios?fmt=json" download>Eksport portfeli JSON</a>
          </div>
          <EquityChart data={curve} />
        </div>

        {tab === "portfolios" && (
          <div className="panel">
            <h2>Portfele ({filtered.length})</h2>
            <div className="row"><input placeholder="Filtruj…" value={filter}
              onChange={(e) => setFilter(e.target.value)} /></div>
            <table><thead><tr><th>ID</th><th>Rodzina</th><th>Kapitał</th><th>Zwrot %</th><th>Pozycje</th></tr></thead>
              <tbody>{filtered.map((p) => (
                <tr key={p.id}><td>{p.id}</td><td>{p.family}</td><td>{fmt(p.equity)} $</td>
                  <td className={(p.return_pct ?? 0) >= 0 ? "pos" : "neg"}>{fmt(p.return_pct, 3)}</td>
                  <td>{p.open_pos}</td></tr>))}</tbody></table>
          </div>
        )}

        {tab === "ranking" && (
          <div className="panel"><h2>Ranking 112 portfeli</h2>
            <table><thead><tr><th>#</th><th>ID</th><th>Rodzina</th><th>Zwrot %</th><th>Transakcje</th></tr></thead>
              <tbody>{ranking.map((p) => (
                <tr key={p.id}><td>{p.rank}</td><td>{p.id}</td><td>{p.family}</td>
                  <td className={p.return_pct >= 0 ? "pos" : "neg"}>{fmt(p.return_pct, 3)}</td>
                  <td>{p.trades}</td></tr>))}</tbody></table>
          </div>
        )}

        {tab === "positions" && (
          <div className="panel"><h2>Otwarte pozycje ({positions.length})</h2>
            <table><thead><tr><th>Portfel</th><th>Symbol</th><th>Ilość</th><th>Śr. cena</th></tr></thead>
              <tbody>{positions.map((p, i) => (
                <tr key={i}><td>{p.portfolio_id}</td><td>{p.symbol}</td><td>{fmt(p.qty, 6)}</td>
                  <td>{fmt(p.avg_price)}</td></tr>))}</tbody></table>
          </div>
        )}

        {tab === "trades" && (
          <div className="panel"><h2>Ostatnie transakcje</h2>
            <table><thead><tr><th>Czas</th><th>Portfel</th><th>Symbol</th><th>Strona</th><th>Ilość</th><th>Cena</th><th>Wartość $</th><th>Prowizja</th></tr></thead>
              <tbody>{trades.map((t) => (
                <tr key={t.id}><td>{new Date(t.ts * 1000).toLocaleString("pl-PL")}</td>
                  <td>{t.portfolio_id}</td><td>{t.symbol}</td><td>{t.side}</td>
                  <td>{fmt(t.qty, 6)}</td><td>{fmt(t.price)}</td>
                  <td>{fmt(t.gross)}</td><td>{fmt(t.fee)}</td></tr>))}</tbody></table>
          </div>
        )}

        {tab === "ml" && (
          <div className="panel"><h2>Modele ML (rejestr)</h2>
            <table><thead><tr><th>Wersja</th><th>Model</th><th>Rola</th><th>AUC OOS</th><th>PnL/trade</th><th>Dryf</th></tr></thead>
              <tbody>{ml.map((m) => (
                <tr key={m.version}><td>{m.version}</td><td>{m.model_type}</td><td>{m.status}</td>
                  <td>{fmt(m.metrics?.oos_auc, 3)}</td><td>{fmt(m.metrics?.oos_mean_pnl_pct, 3)}%</td>
                  <td>{fmt(m.metrics?.max_psi, 2)}</td></tr>))}</tbody></table>
          </div>
        )}

        {tab === "copy" && (
          <div className="panel"><h2>Inwestorzy (copy trading)</h2>
            <table><thead><tr><th>Nazwa</th><th>Źródło</th><th>Transakcje</th><th>PnL $</th></tr></thead>
              <tbody>{(investors.investors || []).map((i: AnyRow) => (
                <tr key={i.id}><td>{i.name}</td><td>{i.kind}</td><td>{i.trades_count}</td>
                  <td className={(i.total_pnl ?? 0) >= 0 ? "pos" : "neg"}>{fmt(i.total_pnl)}</td></tr>))}</tbody></table>
          </div>
        )}

        {tab === "risk" && (
          <div className="panel"><h2>Ryzyko i ochrona</h2>
            <div className="row">
              <button className="danger" onClick={() => stop(true)}>EMERGENCY STOP</button>
              <button onClick={() => stop(false)}>Wznów handel</button>
            </div>
            <table><thead><tr><th>Portfel</th><th>Stan</th><th>Szczyt $</th><th>Bieżący $</th><th>DD %</th></tr></thead>
              <tbody>{(risk?.protection || []).map((p: AnyRow) => (
                <tr key={p.portfolio_id}><td>{p.portfolio_id}</td><td>{p.state}</td>
                  <td>{fmt(p.peak_equity)}</td><td>{fmt(p.current_equity)}</td>
                  <td>{fmt(p.drawdown_pct)}</td></tr>))}</tbody></table>
          </div>
        )}

        {tab === "services" && (
          <div className="panel"><h2>Stan usług</h2>
            <table><thead><tr><th>Usługa</th><th>Ostatni przebieg (min temu)</th></tr></thead>
              <tbody>{Object.entries(services?.services || {}).map(([k, v]: any) => (
                <tr key={k}><td>{k}</td><td>{v.age_min ?? "—"}</td></tr>))}</tbody></table>
            <p>CPU: {fmt(services?.diagnostics?.cpu_percent, 1)}% · RAM: {fmt(services?.diagnostics?.ram_percent, 1)}% ·
              Dysk wolny: {fmt(services?.diagnostics?.disk_free_gb, 1)} GB · Backup: {services?.diagnostics?.backup_ok ? "OK" : "BŁĄD"}</p>
          </div>
        )}
      </main>
    </div>
  );
}
