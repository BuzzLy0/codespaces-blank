"""
Downloads fresh market data into the data/ folder.
GitHub Actions runs this on a schedule; the web page then just reads the saved files.

Keys come from GitHub "Secrets" (never written into the repo):
  COINGECKO_KEY  (free demo key)      FINNHUB_KEY  (free key, for US shares)
"""
import json
import math
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
DATA.mkdir(exist_ok=True)
CG_KEY = os.environ.get("COINGECKO_KEY", "").strip()
FH_KEY = os.environ.get("FINNHUB_KEY", "").strip()

# ===================== EDIT THESE LISTS =====================
# US shares to scan (Finnhub free plan covers US shares only)
UNIVERSE = "AAPL MSFT GOOGL AMZN NVDA META JPM V MA KO PEP PG JNJ UNH WMT COST HD XOM DIS NFLX".split()
# Company names for the US shares above (shown beside each symbol). Unknown symbols are looked up automatically.
NAMES = {"AAPL": "Apple", "MSFT": "Microsoft", "GOOGL": "Alphabet (Google)", "AMZN": "Amazon", "NVDA": "NVIDIA",
         "META": "Meta Platforms", "JPM": "JPMorgan Chase", "V": "Visa", "MA": "Mastercard", "KO": "Coca-Cola",
         "PEP": "PepsiCo", "PG": "Procter & Gamble", "JNJ": "Johnson & Johnson", "UNH": "UnitedHealth",
         "WMT": "Walmart", "COST": "Costco", "HD": "Home Depot", "XOM": "Exxon Mobil", "DIS": "Walt Disney",
         "NFLX": "Netflix"}
# Bursa Malaysia stock codes (Yahoo uses CODE.KL). Wrong or unknown codes are skipped.
BURSA = ("1155,1295,1023,1066,5347,5183,6033,5681,5225,8869,3182,4715,4197,5285,2445,4065,4707,3816,"
         "6888,6947,6012,4863,5819,1082,1015,5398,5211,1961,0166,7277,7113,5168,5296,7084,0187").split(",")
STABLE = {"USDT", "USDC", "DAI", "BUSD", "TUSD", "USDD", "FDUSD", "PYUSD", "USDE"}
# Only used if Luno's own list cannot be read
FALLBACK = "BTC ETH XRP LTC SOL ADA DOGE LINK AVAX DOT BCH UNI XLM TRX ATOM AAVE SHIB POL".split()
# ============================================================

CG = "https://api.coingecko.com/api/v3"
FH = "https://finnhub.io/api/v1"
FX = None


def get(url, headers=None, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (data-bot)", **(headers or {})})
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if i == tries - 1:
                raise
            time.sleep(20 * (i + 1) if e.code == 429 else 3)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3)


def previous(name):
    try:
        return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_json(name, obj):
    tmp = DATA / f"{name}.json.tmp"
    tmp.write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
    tmp.replace(DATA / f"{name}.json")


def sig(x, n=6):
    return None if x is None else float(f"{x:.{n}g}")


def get_fx():
    global FX
    if FX:
        return FX
    try:
        FX = get(f"{CG}/simple/price?ids=tether&vs_currencies=myr",
                 {"x-cg-demo-api-key": CG_KEY} if CG_KEY else {})["tether"]["myr"]
    except Exception as e:
        print("fx fetch failed:", e)
        FX = previous("crypto").get("fx") or previous("stocks").get("fx")
    return FX


# ---------------- crypto (Luno list + CoinGecko, all in MYR) ----------------
CG_FIELDS = ["id", "symbol", "name", "current_price", "market_cap", "total_volume", "circulating_supply",
             "max_supply", "price_change_percentage_24h", "price_change_percentage_24h_in_currency",
             "price_change_percentage_7d_in_currency"]


def fetch_crypto():
    luno, luno_ok = {}, True
    try:
        for t in get("https://api.luno.com/api/1/tickers").get("tickers", []):
            pair = t["pair"]
            if pair.endswith("MYR") and t.get("status", "ACTIVE") == "ACTIVE":
                base = "BTC" if pair[:-3] == "XBT" else pair[:-3]
                try:
                    luno[base] = float(t["last_trade"])
                except Exception:
                    luno[base] = None
    except Exception as e:
        print("Luno list failed:", e)
    if not luno:
        luno_ok, luno = False, {b: None for b in FALLBACK}
    want = {s for s in luno if s not in STABLE}
    headers = {"x-cg-demo-api-key": CG_KEY} if CG_KEY else {}
    markets, seen = [], set()
    for page in (1, 2):
        rows = get(f"{CG}/coins/markets?vs_currency=myr&order=market_cap_desc&per_page=250&page={page}"
                   f"&sparkline=true&price_change_percentage=24h,7d", headers)
        for d in rows:
            s = d["symbol"].upper()
            if s in want and s not in seen:
                seen.add(s)
                item = {k: d.get(k) for k in CG_FIELDS}
                item["sparkline_in_7d"] = {"price": [sig(p) for p in (d.get("sparkline_in_7d") or {}).get("price", [])]}
                markets.append(item)
        time.sleep(2)
    if not markets:
        return None
    news = {}
    for s in sorted(seen):
        try:
            r = get(f"https://min-api.cryptocompare.com/data/v2/news/?lang=EN&categories={s}")
            news[s] = [{"title": n["title"], "url": n.get("url", "")} for n in (r.get("Data") or [])[:8]]
        except Exception:
            news[s] = []
        time.sleep(0.4)
    return {"ts": time.time(), "fx": get_fx(), "lunoOk": luno_ok, "luno": luno, "markets": markets, "news": news}


# ---------------- US shares (Finnhub) ----------------
METRIC_KEYS = ["peTTM", "peBasicExclExtraTTM", "epsTTM", "epsBasicExclExtraItemsTTM", "totalDebt/totalEquityQuarterly",
               "5DayPriceReturnDaily", "13WeekPriceReturnDaily", "revenueGrowthTTMYoy", "revenuePerShareTTM",
               "netProfitMarginTTM", "roeTTM", "beta", "52WeekHigh"]


def fetch_stocks():
    if not FH_KEY:
        print("No FINNHUB_KEY set: skipping US shares.")
        return None
    items = []
    frm, to = (date.today() - timedelta(days=7)).isoformat(), date.today().isoformat()
    for sym in UNIVERSE:
        try:
            q = get(f"{FH}/quote?symbol={sym}&token={FH_KEY}"); time.sleep(1.1)
            m = get(f"{FH}/stock/metric?symbol={sym}&metric=all&token={FH_KEY}"); time.sleep(1.1)
            n = get(f"{FH}/company-news?symbol={sym}&from={frm}&to={to}&token={FH_KEY}"); time.sleep(1.1)
            if not q.get("c"):
                continue
            name = NAMES.get(sym)
            if not name:
                try:
                    name = get(f"{FH}/stock/profile2?symbol={sym}&token={FH_KEY}").get("name") or sym
                except Exception:
                    name = sym
                time.sleep(1.1)
            met = m.get("metric") or {}
            items.append({"sym": sym, "name": name, "quote": {"c": q["c"], "dp": q.get("dp")},
                          "metric": {"metric": {k: met.get(k) for k in METRIC_KEYS}},
                          "news": [{"headline": x.get("headline", ""), "url": x.get("url", "")} for x in (n or [])[:8]]})
        except Exception as e:
            print("  stock failed", sym, e)
    return {"ts": time.time(), "fx": get_fx(), "items": items} if items else None


# ---------------- Bursa Malaysia (Yahoo Finance via yfinance) ----------------
def num(x):
    try:
        if x is None:
            return None
        x = float(x)
        return None if math.isnan(x) or math.isinf(x) else x
    except Exception:
        return None


def pct(x):
    v = num(x)
    return None if v is None else v * 100


def yahoo_news(t):
    out = []
    try:
        for n in (t.news or [])[:8]:
            c = n.get("content", n)
            title = c.get("title")
            url = (c.get("canonicalUrl") or {}).get("url") or c.get("link") or ""
            if title:
                out.append({"title": title, "url": url})
    except Exception:
        pass
    return out


def bursa_one(code):
    import yfinance as yf
    t = yf.Ticker(code + ".KL")
    hist = t.history(period="6mo", auto_adjust=False)
    closes = [v for v in (num(x) for x in hist["Close"].tolist()) if v is not None]
    if len(closes) < 7:
        return None
    try:
        info = t.info or {}
    except Exception:
        info = {}
    last, prev = closes[-1], closes[-2]
    ret = lambda n: (last / closes[-1 - n] - 1) * 100 if len(closes) > n else None
    de = num(info.get("debtToEquity"))
    time.sleep(0.5)
    return {"code": code, "name": info.get("shortName") or info.get("longName") or code, "price": last,
            "c24": (last / prev - 1) * 100, "r5": ret(5), "r13": ret(65), "pe": num(info.get("trailingPE")),
            "eps": num(info.get("trailingEps")), "roe": pct(info.get("returnOnEquity")),
            "de": None if de is None else de / 100, "margin": pct(info.get("profitMargins")),
            "growth": pct(info.get("revenueGrowth")), "rps": num(info.get("revenuePerShare")),
            "beta": num(info.get("beta")), "high52": num(info.get("fiftyTwoWeekHigh")),
            "mcap": num(info.get("marketCap")), "spark": closes[-36:], "news": yahoo_news(t)}


def bursa_safe(code):
    try:
        return bursa_one(code)
    except Exception as e:
        print("  bursa failed", code, e)
        return None


def fetch_bursa():
    try:
        import yfinance  # noqa: F401
    except ImportError:
        print("yfinance not installed: skipping Bursa.")
        return None
    codes = [c.strip() for c in BURSA if c.strip()]
    with ThreadPoolExecutor(max_workers=2) as pool:
        res = list(pool.map(bursa_safe, codes))
    items = [r for r in res if r]
    failed = [c for c, r in zip(codes, res) if not r]
    return {"ts": time.time(), "items": items, "failed": failed} if items else None


def main():
    for name, fn in [("crypto", fetch_crypto), ("stocks", fetch_stocks), ("bursa", fetch_bursa)]:
        try:
            result = fn()
            if result:
                write_json(name, result)
                print(name, "updated")
            else:
                print(name, "had no new data: keeping the previous file")
        except Exception as e:  # one source failing must not stop the others
            print(name, "FAILED:", e)


if __name__ == "__main__":
    main()
