"""KAROL QUANT AI — konfiguracja centralna. Tylko PAPER TRADING."""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
REPORTS_DIR = os.path.join(BASE_DIR, "reports")
LOGS_DIR = os.path.join(BASE_DIR, "logs")
DB_PATH = os.environ.get("QUANT_DB_PATH", os.path.join(DATA_DIR, "quant.db"))

# --- Instrumenty ---
CRYPTO_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT",
                  "ADAUSDT", "LINKUSDT", "AVAXUSDT"]
STABLECOINS = ["USDT", "USDC"]
MACRO_TICKERS = {  # Yahoo Finance
    "^GSPC": "S&P 500", "^IXIC": "Nasdaq Composite", "^VIX": "VIX",
    "GC=F": "Gold", "CL=F": "Crude Oil", "DX-Y.NYB": "US Dollar Index",
}

# --- Paper Broker ---
FEE_RATE = 0.001          # 0,1% prowizji
SLIPPAGE_RATE = 0.0005    # 0,05% poślizgu bazowego
PARTIAL_FILL_THRESHOLD = 5000.0   # zlecenia > 5000 USD realizowane częściowo
PARTIAL_FILL_CHUNKS = 3
INCLUDE_FEE_IN_BUDGET = True   # budżet zakupu obejmuje prowizję (Etap 1 audytu)
MIN_ORDER_USD = 10.0

# --- Silnik wykonania order book (Etap 2 audytu) ---
EXCHANGE_FEES = {"binance": 0.001, "kraken": 0.004, "coinbase": 0.006}
EXCHANGE_MIN_ORDER_USD = {"binance": 10.0, "kraken": 10.0, "coinbase": 10.0}
DEFAULT_EXECUTION_EXCHANGE = "binance"

# --- Poprawki 2026-12-29 (audyt kosztów i jakości danych) ---
# Minimalna wartość zlecenia na Binance Spot: filtr MIN_NOTIONAL giełdy
# (Binance Spot Trading Rules / exchangeInfo: minNotional = 5 USDT dla
# większości par spot; wybrane pary mają 10 USDT). Przyjmujemy 5.0 USDT jako
# twarde minimum GIEŁDOWE; wewnętrzny próg MIN_ORDER_USD = 10.0 powyżej jest
# ostrzejszy i pozostaje główną bramką dla nowych pozycji.
BINANCE_MIN_NOTIONAL_USD = 5.0
# Świeżość cen (fail-closed): ostatnia świeca 1h nie może być starsza niż
# 2 interwały (bieżąca świeca + jedna zaległa); starsza = dane nieaktualne.
PRICE_MAX_AGE_SEC = 2 * 3600
# Zgodność z niezależnym feedem (CoinGecko): maksymalna dopuszczalna
# odchyłka ceny Binance vs CoinGecko dla BTC/ETH; powyżej = brak zaufania.
PRICE_CROSS_FEED_MAX_DEV_PCT = 2.0
PRICE_CROSS_FEED_SYMBOLS = ["BTCUSDT", "ETHUSDT"]
EXECUTION_LATENCY_MS = {"binance": 80, "kraken": 150, "coinbase": 200}

# --- Universe (Etap 9 audytu) ---
UNIVERSE_MIN = 100          # min. płynnych par USDT w universe
UNIVERSE_REFRESH_SEC = 12 * 3600

# --- Dashboard API (Etap 11 audytu) ---
API_TOKEN = os.environ.get("QUANT_API_TOKEN", "")  # pusty = brak auth (tylko dev lokalny)
API_HOST = os.environ.get("QUANT_API_HOST", "127.0.0.1")
API_PORT = int(os.environ.get("QUANT_API_PORT", "8787"))

# --- Ryzyko globalne ---
MAX_POSITION_PCT = 0.25   # maks. 25% kapitału portfela w jednej pozycji
MAX_DRAWDOWN_HALT = 0.35  # wstrzymanie handlu portfela przy DD > 35%

# --- Lab (rozdz. 23) ---
LAB_VARIANTS = 100
LAB_CAPITAL_EACH = 6000.0
LAB_CAPITAL_TOTAL = LAB_VARIANTS * LAB_CAPITAL_EACH  # 600 000

# --- Dane ---
BINANCE_BASE = "https://data-api.binance.vision"
BINANCE_FAPI = "https://fapi.binance.com"
YAHOO_BASE = "https://query1.finance.yahoo.com"
COINGECKO_BASE = "https://api.coingecko.com"
CANDLE_INTERVAL = "1h"
CANDLE_LIMIT = 500

HTTP_HEADERS = {"User-Agent": "KarolQuantAI/1.0 (paper trading research)"}
REQUEST_TIMEOUT = 20
