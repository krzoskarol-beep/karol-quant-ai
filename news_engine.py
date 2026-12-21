"""AI NEWS & POLITICAL IMPACT (rozdz. 30).

Darmowe, legalne RSS: CoinDesk, Cointelegraph, Federal Reserve, SEC.
Dla każdej wiadomości: źródło pierwotne, czas publikacji i wykrycia, aktywa,
kierunek sentymentu (leksykon PL/EN), czy rynek już zareagował. Reakcje rynku
mierzone zadaniami w tabeli experiments (kind='news_impact', horyzonty 1h..7d).
"""
import hashlib
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import requests

import config
import db

FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Federal Reserve", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("SEC", "https://www.sec.gov/news/pressreleases.rss"),
]

POS = ["surge", "rally", "gain", "bullish", "approval", "approve", "etf inflow",
       "adoption", "growth", "record high", "breakthrough", "partnership",
       "wzrost", "zatwierdz", "rekord", "hossa"]
NEG = ["crash", "plunge", "bearish", "hack", "lawsuit", "ban", "fraud", "sec charges",
       "selloff", "drop", "fear", "bankruptcy", "spadek", "zakaz", "oszustwo", "krach"]

ASSET_KEYWORDS = {
    "BTCUSDT": ["bitcoin", "btc"], "ETHUSDT": ["ethereum", "eth"],
    "SOLUSDT": ["solana", "sol"], "XRPUSDT": ["xrp", "ripple"],
    "DOGEUSDT": ["dogecoin", "doge"], "ADAUSDT": ["cardano", "ada"],
    "LINKUSDT": ["chainlink", "link"], "AVAXUSDT": ["avalanche", "avax"],
}

REACTION_HORIZONS = {"news_react_1h": 3600, "news_react_4h": 4 * 3600,
                     "news_react_24h": 24 * 3600, "news_react_7d": 7 * 86400}


def sentiment_of(text):
    t = text.lower()
    score = 0.0
    for w in POS:
        score += 0.25 * len(re.findall(re.escape(w), t))
    for w in NEG:
        score -= 0.25 * len(re.findall(re.escape(w), t))
    return max(-1.0, min(1.0, score))


def assets_of(text):
    t = text.lower()
    return [sym for sym, kws in ASSET_KEYWORDS.items() if any(k in t for k in kws)]


def fetch_feeds(conn, prices=None):
    """Pobiera RSS, zapisuje nowe wiadomości i zadania pomiaru reakcji rynku."""
    prices = prices or {}
    added = 0
    for source, url in FEEDS:
        try:
            r = requests.get(url, headers=config.HTTP_HEADERS, timeout=config.REQUEST_TIMEOUT)
            r.raise_for_status()
            root = ET.fromstring(r.content)
        except Exception:
            continue
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if not title:
                continue
            nid = hashlib.sha256(f"{source}|{title}".encode()).hexdigest()[:24]
            if conn.execute("SELECT 1 FROM news WHERE id=?", (nid,)).fetchone():
                continue
            pub = None
            pd_text = item.findtext("pubDate")
            if pd_text:
                try:
                    pub = int(parsedate_to_datetime(pd_text).timestamp())
                except Exception:
                    pub = None
            sent = sentiment_of(title + " " + (item.findtext("description") or ""))
            assets = assets_of(title)
            conn.execute(
                "INSERT INTO news(id, source, title, url, published_ts, detected_ts,"
                " sentiment, assets, market_reacted, ts) VALUES (?,?,?,?,?,?,?,?,NULL,?)",
                (nid, source, title, link, pub, db.now(), sent,
                 str(assets), db.now()))
            for sym in (assets or ["BTCUSDT"]):
                if sym in prices:
                    for scen, secs in REACTION_HORIZONS.items():
                        conn.execute(
                            "INSERT INTO experiments(kind, ref_id, symbol, scenario,"
                            " base_price, base_ts, eval_after_sec) VALUES (?,?,?,?,?,?,?)",
                            ("news_impact", nid, sym, scen, prices[sym], db.now(), secs))
            db.log_signal(conn, "news", assets[0] if assets else None, sent,
                          {"source": source, "title": title[:160], "url": link,
                           "sentiment": sent, "assets": assets,
                           "published_ts": pub, "detected_ts": db.now()})
            added += 1
    conn.commit()
    return added


def aggregate_sentiment(conn, hours=24):
    since = db.now() - hours * 3600
    row = conn.execute(
        "SELECT AVG(sentiment) a, COUNT(*) n FROM news WHERE detected_ts>=?",
        (since,)).fetchone()
    return {"mean_sentiment": round(row["a"], 3) if row["a"] is not None else 0.0,
            "count": row["n"]}


def evaluate_news_impacts(conn, prices_now):
    """Ocenia dojrzałe pomiary reakcji rynku na wiadomości (rozdz. 30)."""
    now = db.now()
    rows = conn.execute(
        "SELECT * FROM experiments WHERE kind='news_impact' AND evaluated=0 "
        "AND base_ts + eval_after_sec <= ?", (now,)).fetchall()
    done = 0
    for r in rows:
        cur = prices_now.get(r["symbol"])
        if cur is None or not r["base_price"]:
            continue
        move = (cur / r["base_price"] - 1) * 100
        conn.execute("UPDATE experiments SET evaluated=1, result_pct=?, eval_ts=? WHERE id=?",
                     (round(move, 4), now, r["id"]))
        conn.execute("UPDATE news SET market_reacted=1 WHERE id=?", (r["ref_id"],))
        done += 1
    conn.commit()
    return done
