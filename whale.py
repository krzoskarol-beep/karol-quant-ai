"""RZECZYWISTY WHALE TRACKING (Etap 6 audytu).

Obserwacja publicznych danych blockchain — bez płatnych kluczy:
- Bitcoin: mempool.space (publiczne API) — duże transfery z mempoola i bloków,
  statystyki sieci z Blockchair (free tier).
- Ethereum: publiczne RPC (kilka endpointów, fallback) — duże transfery ETH
  z ostatnich bloków + logi Transfer USDT/USDC (stablecoin flows).
- Solana: publiczne RPC mainnet-beta — duże transfery SOL z ostatniego bloku.

Zasady audytu:
- TRANSFER to nie zakup/sprzedaż. Klasyfikacja exchange_inflow/outflow tylko
  wtedy, gdy adres ma ETYKIETĘ giełdy z publicznych eksploratorów (mapa poniżej);
  w przeciwnym razie kind='large_transfer' i etykiety 'unknown'.
- Każdy sygnał: źródło, tx_id, czas zdarzenia i czas wykrycia (tabela whale_events).
- Źródło niedostępne = status 'unavailable'/'error' w raporcie odświeżenia.
  ZERO generowanych danych — brak odpowiedzi API oznacza brak zdarzeń.
"""
import time

import requests

import config
import db

_session = requests.Session()
_session.headers.update(config.HTTP_HEADERS)

MEMPOOL = "https://mempool.space"
BLOCKCHAIN_INFO = "https://blockchain.info"
BLOCKCHAIR = "https://api.blockchair.com"
ETH_RPCS = ["https://ethereum-rpc.publicnode.com", "https://cloudflare-eth.com",
            "https://eth.drpc.org", "https://eth.llamarpc.com"]
SOL_RPC = "https://api.mainnet-beta.solana.com"

# Etykiety giełd z publicznych eksploratorów (Etherscan labels). Tylko adresy
# o powszechnie udokumentowanej etykiecie; reszta = 'unknown'.
ETH_EXCHANGE_LABELS = {
    "0x28c6c06298d514db089934071355e5743bf21d60": "Binance 14",
    "0x21a31ee1afc51d94c2efcca209e59a175857fb9c": "Binance 15",
    "0xdfd5293d8e347dfe59e90efd55b2956a1343963d": "Binance 16",
    "0xa9d1e08c7793af67e9d92fe308d5697fb81d3e43": "Coinbase 1",
    "0x71660c4005ba85c37ccec55d0c4493e66fe775d3": "Coinbase 2",
    "0x503828976d22510aad0201ac7ec88293211d23da": "Coinbase 3",
    "0xddfabcdc4d8ffc6d5beaf154f18b778f892a0740": "Kraken 4",
    "0x2910543af39aba0cd09dbb1d50200bb67d29ac2a": "Kraken (old)",
}
USDT_CONTRACT = "0xdac17f958d2ee523a2206206994597c13d831ec7"
USDC_CONTRACT = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

BTC_MIN = 100.0            # BTC — próg dużego transferu
ETH_MIN = 400.0            # ETH — próg dużego transferu
SOL_MIN = 5000.0           # SOL — próg dużego transferu
STABLE_MIN_USD = 500_000.0  # stablecoin flow — próg


def _get(url, timeout=20):
    r = _session.get(url, timeout=timeout)
    r.raise_for_status()
    return r


def classify_flow(from_label, to_label):
    """Klasyfikacja kierunku względem giełd (etykiety albo None)."""
    if to_label and not from_label:
        return "exchange_inflow"
    if from_label and not to_label:
        return "exchange_outflow"
    return "large_transfer"


# ------------------------------------------------------------------ Bitcoin
def _btc_event(source, txid, amount_btc, ts):
    return {"source": source, "tx_id": txid, "chain": "bitcoin",
            "kind": "large_transfer", "symbol": "BTC", "amount": amount_btc,
            "amount_usd": None, "from_label": None, "to_label": None,
            "event_ts": ts or db.now()}


def _btc_from_mempool(min_btc):
    """mempool.space: mempool recent + pierwsza strona transakcji tip-bloku."""
    events = []
    recent = _get(f"{MEMPOOL}/api/mempool/recent").json()
    for tx in recent:
        btc = (tx.get("value") or 0) / 1e8
        if btc >= min_btc:
            events.append(_btc_event("mempool.space", tx.get("txid"), btc, db.now()))
    height = int(_get(f"{MEMPOOL}/api/v1/blocks/tip/height").text)
    blocks = _get(f"{MEMPOOL}/api/blocks/{height}").json()
    if blocks:
        txs = _get(f"{MEMPOOL}/api/block/{blocks[0]['id']}/txs/0").json()
        for tx in txs:
            total = sum((o.get("value") or 0) for o in tx.get("vout", [])) / 1e8
            if total >= min_btc:
                events.append(_btc_event("mempool.space", tx.get("txid"), total,
                                         blocks[0].get("timestamp")))
    return events


def _btc_from_blockchain_info(min_btc):
    """blockchain.info (fallback): transakcje najnowszego bloku (rawblock)."""
    latest = _get(f"{BLOCKCHAIN_INFO}/latestblock").json()
    block = _get(f"{BLOCKCHAIN_INFO}/rawblock/{latest['hash']}").json()
    events = []
    for tx in block.get("tx", []):
        total = sum((o.get("value") or 0) for o in tx.get("out", [])) / 1e8
        if total >= min_btc:
            events.append(_btc_event("blockchain.info", tx.get("hash"), total,
                                     block.get("time")))
    return events


def fetch_btc_whales(min_btc=BTC_MIN):
    """Duże transfery BTC. Źródła po kolei: mempool.space -> blockchain.info.
    Zwraca (events, status); status nazywa źródło, które realnie odpowiedziało."""
    errors = []
    for name, fn in (("mempool.space", _btc_from_mempool),
                     ("blockchain.info", _btc_from_blockchain_info)):
        try:
            events = fn(min_btc)
            return events, {"source": name, "status": "ok",
                            "detail": f"{len(events)} dużych transferów BTC (próbka bloku/mempoolu)"}
        except Exception as e:
            errors.append(f"{name}: {str(e)[:120]}")
    return [], {"source": "btc", "status": "error", "detail": " | ".join(errors)}


def fetch_btc_stats():
    """Statystyki sieci BTC z Blockchair (kontekst: opłaty, mempool)."""
    try:
        d = _get(f"{BLOCKCHAIR}/bitcoin/stats").json()["data"]
        return {"source": "blockchair", "status": "ok",
                "mempool_transactions": d.get("mempool_transactions"),
                "mempool_size_bytes": d.get("mempool_size"),
                "suggested_fee_sat_vb": (d.get("suggested_transaction_fee_per_byte_sat") or 0),
                "hashrate_24h": d.get("hashrate_24h")}
    except Exception as e:
        return {"source": "blockchair", "status": "error", "detail": str(e)[:200]}


# ------------------------------------------------------------------ Ethereum
def _eth_rpc(method, params):
    """Pierwszy działający publiczny endpoint RPC wygrywa; zwraca (result, url)."""
    last = None
    for url in ETH_RPCS:
        try:
            r = _session.post(url, json={"jsonrpc": "2.0", "id": 1,
                                         "method": method, "params": params},
                              timeout=20)
            r.raise_for_status()
            j = r.json()
            if "error" in j:
                last = RuntimeError(str(j["error"])[:150])
                continue
            return j["result"], url
        except Exception as e:
            last = e
    raise RuntimeError(f"ETH RPC niedostępne: {last}")


def _eth_label(addr):
    return ETH_EXCHANGE_LABELS.get((addr or "").lower())


def fetch_eth_whales(min_eth=ETH_MIN, blocks_back=3):
    """Duże transfery ETH z ostatnich bloków przez publiczne RPC."""
    events = []
    try:
        latest_hex, rpc_url = _eth_rpc("eth_blockNumber", [])
        latest = int(latest_hex, 16)
    except Exception as e:
        return [], {"source": "eth_rpc", "status": "unavailable", "detail": str(e)[:200]}
    for n in range(latest, latest - blocks_back, -1):
        try:
            block, _ = _eth_rpc("eth_getBlockByNumber", [hex(n), True])
        except Exception:
            continue
        if not block:
            continue
        bts = int(block["timestamp"], 16)
        for tx in block.get("transactions", []):
            val = int(tx.get("value", "0x0"), 16) / 1e18
            if val < min_eth:
                continue
            fl, tl = _eth_label(tx.get("from")), _eth_label(tx.get("to"))
            events.append({
                "source": "eth_rpc", "tx_id": tx["hash"], "chain": "ethereum",
                "kind": classify_flow(fl, tl), "symbol": "ETH", "amount": val,
                "amount_usd": None, "from_label": fl, "to_label": tl,
                "event_ts": bts})
    return events, {"source": "eth_rpc", "status": "ok", "rpc": rpc_url,
                    "detail": f"{len(events)} transferów ≥{min_eth} ETH z {blocks_back} bloków"}


def fetch_stablecoin_flows(min_usd=STABLE_MIN_USD, blocks_back=40):
    """Transfery USDT/USDC (logi Transfer) — stablecoin flows na/z giełd."""
    events = []
    try:
        latest_hex, rpc_url = _eth_rpc("eth_blockNumber", [])
        latest = int(latest_hex, 16)
    except Exception as e:
        return [], {"source": "eth_rpc_logs", "status": "unavailable",
                    "detail": str(e)[:200]}
    for contract, sym, decimals in ((USDT_CONTRACT, "USDT", 6), (USDC_CONTRACT, "USDC", 6)):
        try:
            logs, _ = _eth_rpc("eth_getLogs", [{
                "fromBlock": hex(latest - blocks_back), "toBlock": hex(latest),
                "address": contract, "topics": [TRANSFER_TOPIC]}])
        except Exception:
            logs = []
        for lg in logs or []:
            topics = lg.get("topics", [])
            if len(topics) < 3:
                continue
            frm = "0x" + topics[1][-40:]
            to = "0x" + topics[2][-40:]
            amount = int(lg.get("data", "0x0"), 16) / (10 ** decimals)
            if amount < min_usd:
                continue
            fl, tl = _eth_label(frm), _eth_label(to)
            kind = "stablecoin_flow" if (fl or tl) else "large_transfer"
            events.append({
                "source": "eth_rpc_logs", "tx_id": lg.get("transactionHash"),
                "chain": "ethereum", "kind": kind, "symbol": sym,
                "amount": amount, "amount_usd": amount,
                "from_label": fl, "to_label": tl,
                "event_ts": db.now()})  # dokładny czas bloku pomijamy — wykrycie = teraz
    return events, {"source": "eth_rpc_logs", "status": "ok", "rpc": rpc_url,
                    "detail": f"{len(events)} przepływów stablecoin ≥${min_usd:,.0f}"}


# ------------------------------------------------------------------ Solana
def fetch_sol_whales(min_sol=SOL_MIN):
    """Duże transfery SOL z najnowszego finalizowanego bloku (publiczne RPC)."""
    try:
        r = _session.post(SOL_RPC, json={"jsonrpc": "2.0", "id": 1,
                                         "method": "getSlot",
                                         "params": [{"commitment": "finalized"}]},
                          timeout=20)
        r.raise_for_status()
        slot = r.json()["result"]
        block = None
        for cand in range(slot, slot - 64, -8):  # sloty bywają pomijane — szukamy istniejącego bloku
            r = _session.post(SOL_RPC, json={
                "jsonrpc": "2.0", "id": 1, "method": "getBlock",
                "params": [cand, {"transactionDetails": "accounts", "rewards": False,
                                  "maxSupportedTransactionVersion": 0}]}, timeout=30)
            r.raise_for_status()
            block = r.json().get("result")
            if block:
                slot = cand
                break
    except Exception as e:
        return [], {"source": "solana_rpc", "status": "error", "detail": str(e)[:200]}
    if not block:
        return [], {"source": "solana_rpc", "status": "unavailable",
                    "detail": "brak bloku (slot pominięty)"}
    events = []
    bts = block.get("blockTime") or db.now()
    for tx in block.get("transactions", []):
        keys = [k["pubkey"] for k in tx.get("accountKeys", [])]
        pre = tx.get("preBalances", [])
        post = tx.get("postBalances", [])
        for i, (a, b) in enumerate(zip(pre, post)):
            delta = (a - b) / 1e9  # wypływ z konta i
            if delta >= min_sol and i < len(keys):
                events.append({
                    "source": "solana_rpc", "tx_id": (tx.get("signatures") or [None])[0],
                    "chain": "solana", "kind": "large_transfer", "symbol": "SOL",
                    "amount": delta, "amount_usd": None,
                    "from_label": None, "to_label": None, "event_ts": bts})
                break  # jeden rekord na transakcję (największy wypływ)
    return events, {"source": "solana_rpc", "status": "ok",
                    "detail": f"{len(events)} transferów ≥{min_sol} SOL w bloku {slot}"}


# ------------------------------------------------------------------ zapis i sygnały
def store_events(conn, events):
    n = 0
    for e in events:
        cur = conn.execute(
            "INSERT OR IGNORE INTO whale_events(source, tx_id, chain, kind, symbol,"
            " amount, amount_usd, from_label, to_label, event_ts, detected_ts)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (e["source"], e["tx_id"], e["chain"], e["kind"], e["symbol"],
             e["amount"], e.get("amount_usd"), e.get("from_label"),
             e.get("to_label"), e.get("event_ts") or db.now(), db.now()))
        n += cur.rowcount
    conn.commit()
    return n


def refresh_whale_events(conn):
    """Odświeża wszystkie źródła; zwraca status per źródło (uczciwie)."""
    out = {}
    all_events = []
    for name, fn in (("btc", fetch_btc_whales), ("eth", fetch_eth_whales),
                     ("stablecoins", fetch_stablecoin_flows), ("sol", fetch_sol_whales)):
        try:
            events, status = fn()
        except Exception as e:
            events, status = [], {"source": name, "status": "error",
                                  "detail": str(e)[:200]}
        out[name] = status
        all_events.extend(events)
    out["btc_stats"] = fetch_btc_stats()
    stored = store_events(conn, all_events)
    out["events_found"] = len(all_events)
    out["events_new"] = stored
    # koncentracja: udział największego odbiorcy w próbce stablecoin flows
    stable = [e for e in all_events if e["kind"] == "stablecoin_flow"]
    if stable:
        total = sum(e["amount"] for e in stable)
        top = max(stable, key=lambda e: e["amount"])
        db.log_signal(conn, "whale", "USDT", None, {
            "kind": "stablecoin_concentration",
            "top_share_pct": round(top["amount"] / total * 100, 1) if total else None,
            "flows": len(stable)})
    db.log_audit(conn, "whale_tracking", True,
                 {k: (v.get("status") if isinstance(v, dict) else v)
                  for k, v in out.items()})
    return out


def whale_signal_for_symbol(conn, symbol, hours=24):
    """Sygnał netto z whale_events (rozdz. 28/33): napływ na giełdy = presja
    podażowa (bearish), odpływ = akumulacja (bullish). Zwraca dict albo None,
    gdy brak danych — NIGDY nie wymyśla sygnału."""
    base = symbol.replace("USDT", "")
    since = db.now() - hours * 3600
    rows = conn.execute(
        "SELECT kind, SUM(amount) amt, COUNT(*) n FROM whale_events "
        "WHERE symbol=? AND detected_ts>=? GROUP BY kind", (base, since)).fetchall()
    if not rows:
        return None
    agg = {r["kind"]: (r["amt"] or 0.0) for r in rows}
    inflow = agg.get("exchange_inflow", 0.0)
    outflow = agg.get("exchange_outflow", 0.0)
    large = agg.get("large_transfer", 0.0)
    denom = inflow + outflow
    if denom <= 0:
        return {"source": "whale_events", "direction": "HOLD", "strength": 0.0,
                "observations": int(sum(r["n"] for r in rows)),
                "detail": "tylko transfery bez etykiet giełd"}
    net = (outflow - inflow) / denom  # >0: odpływ z giełd = akumulacja
    direction = "BUY" if net > 0.25 else "SELL" if net < -0.25 else "HOLD"
    return {"source": "whale_events", "direction": direction,
            "strength": round(abs(net), 3),
            "observations": int(sum(r["n"] for r in rows)),
            "inflow": inflow, "outflow": outflow, "large_transfers": large}
