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
# Luno assets that may only be on Instant Buy/Sell (no trading market), as {symbol: CoinGecko id}.
# They are priced from CoinGecko and marked "Instant" on the page. Delete a line to hide a coin.
LUNO_EXTRA = {"TRX": "tron", "TIA": "celestia", "INJ": "injective-protocol", "SEI": "sei-network", "S": "sonic-3",
              "STRK": "starknet", "SUI": "sui", "TON": "the-open-network", "BERA": "berachain-bera",
              "ARB": "arbitrum", "IMX": "immutable-x", "LRC": "loopring", "OP": "optimism", "ANKR": "ankr",
              "ENS": "ethereum-name-service", "ZRO": "layerzero", "LDO": "lido-dao",
              "JUP": "jupiter-exchange-solana", "PYTH": "pyth-network",
              "ASI": "artificial-superintelligence-alliance", "TAO": "bittensor", "RENDER": "render-token",
              "VIRTUAL": "virtual-protocol", "AXS": "axie-infinity", "SAND": "the-sandbox", "APE": "apecoin",
              "ONDO": "ondo-finance", "PAXG": "pax-gold", "HNT": "helium"}
# ============================================================

CG = "https://api.coingecko.com/api/v3"
FH = "https://finnhub.io/api/v1"
FX = None
FX_INFO = {}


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


def _find(obj, keys):
    """Return the first plausible USD/MYR number stored under one of `keys` anywhere inside obj."""
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if isinstance(v, (int, float)) and 3.0 < v < 6.5:
                return float(v)
        for v in obj.values():
            r = _find(v, keys)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, keys)
            if r:
                return r
    return None


def get_fx():
    """USD->MYR from official / reference sources, cross-checked against each other."""
    global FX, FX_INFO
    if FX:
        return FX
    sources = [
        ("Bank Negara Malaysia", lambda: _find(get("https://api.bnm.gov.my/public/exchange-rate/USD",
                                                    {"Accept": "application/vnd.BNM.API.v1+json"}), ["middle_rate"])),
        ("ECB via Frankfurter", lambda: _find(get("https://api.frankfurter.dev/v1/latest?base=USD&symbols=MYR"), ["MYR"])),
        ("open.er-api.com", lambda: _find(get("https://open.er-api.com/v6/latest/USD"), ["MYR"])),
    ]
    found = []
    for name, fn in sources:
        try:
            v = fn()
            if v:
                found.append((name, v))
        except Exception as e:
            print("fx source failed:", name, e)
    if found:
        vals = sorted(v for _, v in found)
        n = len(vals)
        mid = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2
        good = [(nm, v) for nm, v in found if abs(v / mid - 1) <= 0.03]   # drop any source that disagrees by >3%
        FX = round(sum(v for _, v in good) / len(good), 4)
        FX_INFO = {"fxSource": " + ".join(nm for nm, _ in good), "fxDate": date.today().isoformat()}
        print("fx", FX, "from", FX_INFO["fxSource"])
        return FX
    prev = previous("crypto") or previous("stocks")
    if prev.get("fx"):
        FX = prev["fx"]
        FX_INFO = {"fxSource": (prev.get("fxSource") or "earlier value") + " (live sources unavailable)",
                   "fxDate": prev.get("fxDate", "")}
        return FX
    try:   # last resort only: the USDT price on the crypto market
        FX = get(f"{CG}/simple/price?ids=tether&vs_currencies=myr",
                 {"x-cg-demo-api-key": CG_KEY} if CG_KEY else {})["tether"]["myr"]
        FX_INFO = {"fxSource": "CoinGecko USDT price (approximate)", "fxDate": date.today().isoformat()}
    except Exception as e:
        print("fx fetch failed:", e)
    return FX


# ---------------- trend indicators (the standard ones traders use) ----------------
def sma(c, n):
    return sum(c[-n:]) / n if len(c) >= n else None


def ema_series(c, n):
    k, e, out = 2 / (n + 1), c[0], [c[0]]
    for v in c[1:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def rsi14(c, n=14):
    """Wilder's Relative Strength Index, 0-100."""
    if len(c) < n + 2:
        return None
    gains = [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    losses = [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def macd_hist(c):
    """MACD (12, 26, 9) histogram as a fraction of the price; positive = momentum building."""
    if len(c) < 40:
        return None
    line = [a - b for a, b in zip(ema_series(c, 12), ema_series(c, 26))]
    sig_line = ema_series(line, 9)
    return (line[-1] - sig_line[-1]) / c[-1]


def tech(closes):
    """Currency-independent trend readings from a list of daily closes (oldest first)."""
    c = [float(x) for x in closes if x]
    if len(c) < 30:
        return None
    last = c[-1]
    s50, s200 = sma(c, 50), sma(c, 200)
    window = c[-252:]
    hi, lo = max(window), min(window)
    r = lambda v: None if v is None else round(v, 4)
    return {"n": len(c), "p50": r(None if s50 is None else last / s50 - 1),
            "p200": r(None if s200 is None else last / s200 - 1),
            "x": r(None if (s50 is None or s200 is None) else s50 / s200 - 1),
            "rsi": r(rsi14(c)), "macd": r(macd_hist(c)),
            "pos": r(None if hi == lo else (last - lo) / (hi - lo))}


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

    def keep(d, sym):
        item = {k: d.get(k) for k in CG_FIELDS}
        item["symbol"] = sym.lower()
        item["sparkline_in_7d"] = {"price": [sig(p) for p in (d.get("sparkline_in_7d") or {}).get("price", [])]}
        markets.append(item)
        seen.add(sym)

    for page in (1, 2):
        rows = get(f"{CG}/coins/markets?vs_currency=myr&order=market_cap_desc&per_page=250&page={page}"
                   f"&sparkline=true&price_change_percentage=24h,7d", headers)
        for d in rows:
            sym = d["symbol"].upper()
            if sym in want and sym not in seen:
                keep(d, sym)
        time.sleep(2)
    # Small coins outside CoinGecko's top 500: look each one up by name
    ids = {}
    for sym in sorted(want - seen)[:40]:
        try:
            r = get(f"{CG}/search?query={sym}", headers)
            hits = [c for c in r.get("coins", []) if c.get("symbol", "").upper() == sym]
            hits.sort(key=lambda c: c.get("market_cap_rank") or 10 ** 9)
            if hits:
                ids[sym] = hits[0]["id"]
        except Exception as e:
            print("coin search failed", sym, e)
        time.sleep(2.2)
    # Luno Instant Buy/Sell assets (explicit ids avoid look-alike symbols)
    extra = []
    for sym, cid in LUNO_EXTRA.items():
        if sym not in seen and sym not in ids and sym not in STABLE:
            ids[sym] = cid
            extra.append(sym)
    if ids:
        try:
            rows = get(f"{CG}/coins/markets?vs_currency=myr&ids={','.join(ids.values())}&per_page=250"
                       f"&sparkline=true&price_change_percentage=24h,7d", headers)
            by_id = {d["id"]: d for d in rows}
            for sym, cid in ids.items():
                if cid in by_id and sym not in seen:
                    keep(by_id[cid], sym)
        except Exception as e:
            print("extra coin lookup failed:", e)
    extra = [x for x in extra if x in seen]
    print("crypto:", len(markets), "coins,", len(extra), "Instant Buy/Sell only")
    if not markets:
        return None
    old_tech = {m["symbol"].upper(): m.get("tech") for m in previous("crypto").get("markets", [])}
    fetched = 0
    for item in markets:
        sym = item["symbol"].upper()
        old = old_tech.get(sym)
        if old and time.time() - old.get("ts", 0) < 6 * 3600:
            item["tech"] = old
            continue
        if fetched < 60:   # at most 60 history requests per run; the rest are picked up on the next run
            fetched += 1
            try:
                hist = get(f"{CG}/coins/{item['id']}/market_chart?vs_currency=myr&days=250&interval=daily", headers)
                t = tech([p[1] for p in hist.get("prices", [])])
                if t:
                    t["ts"] = time.time()
                    item["tech"] = t
                elif old:
                    item["tech"] = old
            except Exception as e:
                print("history failed", sym, e)
                if old:
                    item["tech"] = old
            time.sleep(2.2)
        elif old:
            item["tech"] = old
    print("crypto trend data requested for", fetched, "coins")
    news = {}
    for s in sorted(seen):
        try:
            r = get(f"https://min-api.cryptocompare.com/data/v2/news/?lang=EN&categories={s}")
            news[s] = [{"title": n["title"], "url": n.get("url", "")} for n in (r.get("Data") or [])[:8]]
        except Exception:
            news[s] = []
        time.sleep(0.4)
    return {"ts": time.time(), "fx": get_fx(), **FX_INFO, "lunoOk": luno_ok, "luno": luno, "extra": extra, "markets": markets, "news": news}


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
            spark, tk = [], None
            try:
                import yfinance as yf
                h = yf.Ticker(sym).history(period="1y", auto_adjust=False)
                closes = [float(v) for v in h["Close"].dropna().tolist()]
                spark = [round(v, 4) for v in closes[-36:]]
                tk = tech(closes)
            except Exception as e:
                print("  trend failed", sym, e)
            time.sleep(0.5)
            items.append({"sym": sym, "name": name, "spark": spark, "tech": tk, "quote": {"c": q["c"], "dp": q.get("dp")},
                          "metric": {"metric": {k: met.get(k) for k in METRIC_KEYS}},
                          "news": [{"headline": x.get("headline", ""), "url": x.get("url", "")} for x in (n or [])[:8]]})
        except Exception as e:
            print("  stock failed", sym, e)
    return {"ts": time.time(), "fx": get_fx(), **FX_INFO, "items": items} if items else None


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
    hist = t.history(period="1y", auto_adjust=False)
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
            "mcap": num(info.get("marketCap")), "spark": closes[-36:], "tech": tech(closes), "news": yahoo_news(t)}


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
