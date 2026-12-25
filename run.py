import os, json, time, datetime as dt
import pandas as pd, pyotp, requests
from SmartApi import SmartConnect
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
import engine as e

_fetch = e.candles
def _retry(api, token):
    for attempt in range(4):
        time.sleep(2 * attempt + 1)
        try:
            d = _fetch(api, token)
            if len(d):
                return d
        except Exception as ex:
            print(ex)
    return _fetch(api, token)
e.candles = _retry

def encrypt(data, passcode):
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(hashes.SHA256(), 32, salt, 200000).derive(passcode.encode())
    return salt + iv + AESGCM(key).encrypt(iv, json.dumps(data).encode(), None)

LIST_URL = "https://aliceblueonline.com/indices/nifty500-shariah"

def universe():
    from html.parser import HTMLParser
    import re
    rows = []
    class P(HTMLParser):
        cell = None
        def handle_starttag(self, t, a):
            if t == "tr": rows.append([])
            if t == "td": self.cell = ""
        def handle_data(self, x):
            if self.cell is not None: self.cell += x
        def handle_endtag(self, t):
            if t == "td" and rows and self.cell is not None:
                rows[-1].append(self.cell.strip()); self.cell = None
    try:
        P().feed(requests.get(LIST_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"}).text)
        found = sorted({r[3] for r in rows if len(r) >= 5 and re.fullmatch(r"[A-Z0-9&-]+", r[3])})
        if len(found) >= 100:
            return pd.Series(found), "Nifty500 Shariah (Alice Blue page)"
    except Exception as ex:
        print(ex)
    return pd.read_csv("shariah.csv").Symbol.str.strip().str.upper(), "your shariah.csv"

def analyse(s, d):
    o, h, l, c, v = (d[k].astype(float) for k in ["open", "high", "low", "close", "volume"])
    p = c.iloc[-1]
    chg = c.diff()
    up = chg.clip(lower=0).ewm(alpha=1/14).mean().iloc[-1]
    down = -chg.clip(upper=0).ewm(alpha=1/14).mean().iloc[-1]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    stop, res, high52 = l.iloc[-10:].min(), h.iloc[-21:-1].max(), h.iloc[-250:].max()
    risk = max(p - stop, 0.01)
    patterns = [n for n, f in e.STRATEGIES.items() if f(d.iloc[-251:]) is not None]
    if res * 0.97 <= p <= res: patterns.append("Near breakout")
    if c.iloc[-2] < o.iloc[-2] and c.iloc[-1] > o.iloc[-2] and o.iloc[-1] < c.iloc[-2]:
        patterns.append("Bullish engulfing")
    body = abs(p - o.iloc[-1])
    if min(p, o.iloc[-1]) - l.iloc[-1] > 2 * body and h.iloc[-1] - max(p, o.iloc[-1]) < body:
        patterns.append("Hammer")
    r = lambda x: round(float(x), 2)
    return dict(symbol=s, price=r(p), change=r((p / c.iloc[-2] - 1) * 100), up=bool(e.uptrend(d)),
        week=r((p / c.iloc[-6] - 1) * 100), month=r((p / c.iloc[-22] - 1) * 100),
        rsi=r(100 - 100 / (1 + up / down)) if down else 100, atr=r(tr.iloc[-14:].mean()),
        sma20=r(c.iloc[-20:].mean()), sma50=r(c.iloc[-50:].mean()), sma200=r(c.iloc[-200:].mean()),
        vol=r(v.iloc[-1] / max(v.iloc[-21:-1].mean(), 1)), high52=r(high52), low52=r(l.iloc[-250:].min()),
        res=r(res), stop=r(stop), target=r(p + 2 * risk), risk=r(risk / p * 100),
        rr=r((high52 - p) / risk), patterns=patterns,
        bars=[[r(x) for x in row] for row in zip(o[-60:], h[-60:], l[-60:], c[-60:])])

def rsi2(c):
    g = c.diff()
    up = g.clip(lower=0).ewm(alpha=0.5).mean().iloc[-1]
    dn = -g.clip(upper=0).ewm(alpha=0.5).mean().iloc[-1]
    return 100 * up / (up + dn) if up + dn else 50

def pullback(d):
    ema = d.close.ewm(span=20).mean()
    touched = (d.low.iloc[-4:-1] <= ema.iloc[-4:-1]).any()
    if touched and d.close.iloc[-1] > d.high.iloc[-2]:
        return d.low.iloc[-5:].min()

def rsi_dip(d):
    if rsi2(d.close.iloc[-30:]) < 10:
        return d.close.iloc[-1] * 0.94

def new_high(d):
    if d.close.iloc[-1] > d.high.iloc[-250:-1].max() and e.volume_ok(d):
        return d.low.iloc[-10:].min()

STRATS = dict(e.STRATEGIES, **{"Pullback to 20 EMA": pullback, "RSI dip": rsi_dip, "52-week high": new_high})
HOLDS = (5, 10, 20)

def signals(d, fn):
    out = {}
    for i in range(200, len(d)):
        past = d.iloc[max(0, i - 250):i + 1]
        if e.uptrend(past):
            stop = fn(past)
            if stop is not None:
                out[i] = float(stop)
    return out

def trades(a, sig, hold, market):
    """a = (dates, open, high, low, close). Returns (entry date, net return)."""
    dates, o, h, l, c = a
    out, free = [], 0
    for i in sorted(sig):
        if i < free or i + hold >= len(c) or (market and not market.get(dates[i])):
            continue
        entry, stop = o[i + 1], sig[i]
        if not 0 < (entry - stop) / entry <= 0.08:
            continue
        target = entry + 2 * (entry - stop)
        for j in range(i + 1, i + 1 + hold):
            if l[j] <= stop:
                price = min(o[j], stop); break
            if h[j] >= target:
                price = max(o[j], target); break
        else:
            price = c[j]
        out.append((dates[i + 1], price / entry - 1 - e.COST))
        free = j + 1
    return out

def summary(r):
    return {"trades": len(r), "win": sum(x > 0 for x in r) / len(r) if r else 0,
            "avg": float(sum(r) / len(r)) if r else 0}

MAX_DE = 32  # debt-to-equity limit, in percent

def debt_to_equity(symbols):
    try:
        import yfinance as yf
    except ImportError:
        import subprocess, sys
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "yfinance"], check=True)
        import yfinance as yf
    out = {}
    for s in symbols:
        try:
            v = yf.Ticker(s + ".NS").info.get("debtToEquity")
            out[s] = None if v is None else round(float(v), 1)
        except Exception as ex:
            print(s, ex)
            out[s] = None
        time.sleep(0.5)
    return out

def main():
    env = os.environ
        api = SmartConnect(api_key=env["ANGEL_API_KEY"], timeout=30)
    login = api.generateSession(env["ANGEL_CLIENT_ID"], env["ANGEL_PIN"],
                                pyotp.TOTP(env["ANGEL_TOTP_SECRET"]).now())
    if not login.get("status"):
        raise SystemExit("Login failed")
    master = requests.get(e.MASTER, timeout=60).json()
    tokens = {r["symbol"][:-3]: r["token"] for r in master
              if r["exch_seg"] == "NSE" and r["symbol"].endswith("-EQ")}
    symbols, source = universe()
    symbols = list(symbols)
    manual = []
    if os.path.exists("watchlist.csv"):
        manual = [x for x in pd.read_csv("watchlist.csv").Symbol.str.strip().str.upper() if x not in symbols]
    nifty = e.candles(api, "99926000")
    above = nifty.close > nifty.close.rolling(50).mean()
    market = {str(k)[:10]: bool(v) for k, v in zip(nifty.date, above)}
    if not market:
        raise SystemExit("No Nifty data")
    today = str(nifty.date.iloc[-1])[:10]
    cutoff = str(dt.date.today() - dt.timedelta(days=365))
    results = {(n, h, m): [] for n in STRATS for h in HOLDS for m in (False, True)}
    found, stocks, checked = [], [], 0
    for s in symbols + manual:
        try:
            d = e.candles(api, tokens[s])
            time.sleep(0.6)
            if len(d) < 260:
                continue
            info = analyse(s, d)
            info["manual"] = s in manual
            stocks.append(info)
            if s in manual:
                continue
            checked += 1
            a = ([str(x)[:10] for x in d.date],) + tuple(d[k].to_numpy(float) for k in ["open", "high", "low", "close"])
            for n, fn in STRATS.items():
                sig = signals(d, fn)
                for h in HOLDS:
                    for m in (False, True):
                        results[n, h, m] += trades(a, sig, h, market if m else None)
                last = len(d) - 1
                if last in sig and a[0][last] == today:
                    found.append((s, n, info["price"], sig[last]))
        except Exception as ex:
            print(s, ex)
    if not checked:
        raise SystemExit("No symbols checked")
    stats = {}
    for n in STRATS:
        def split(k):
            return ([r for t, r in results[k] if t < cutoff], [r for t, r in results[k] if t >= cutoff])
        keys = [(n, h, m) for h in HOLDS for m in (False, True)]
        # choose on older data only, then judge on the last 12 months
        best = max(keys, key=lambda k: summary(split(k)[0])["avg"] if len(split(k)[0]) >= 30 else -9)
        old, new = map(summary, split(best))
        ok = all(x["trades"] >= 30 and x["avg"] > 0 for x in (old, new))
        stats[n] = dict(hold=best[1], market=best[2], old=old, new=new, ok=ok)
    capital = float(env.get("CAPITAL") or 100000)
    picks = []
    for s, n, price, stop in found:
        st, risk = stats[n], price - stop
        if st["ok"] and (not st["market"] or market.get(today)) and 0 < risk / price <= 0.08:
            qty = int(min(capital * 0.01 / risk, capital * 0.2 / price))
            if qty:
                picks.append(dict(symbol=s, strategy=n, date=today, buy=price, stop=round(stop, 1),
                                  target=round(price + 2 * risk, 1), qty=qty, hold=st["hold"]))
    ratios = debt_to_equity([x["symbol"] for x in stocks])
    for x in stocks:
        x["de"] = ratios[x["symbol"]]
    # unknown debt is never picked; stocks over the limit are removed
    picks = [p for p in picks if ratios[p["symbol"]] is not None and ratios[p["symbol"]] <= MAX_DE]
    stocks = [x for x in stocks if x["manual"] or x["de"] is None or x["de"] <= MAX_DE]
    known = sum(v is not None for v in ratios.values())
    data = dict(known=known, run=str(dt.date.today()), checked=checked, total=len(symbols), stats=stats,
                picks=picks, stocks=stocks, source=source, marketUp=market.get(today, False))
    open("site/data.enc", "wb").write(encrypt(data, env["APP_PASSCODE"]))
    e.notify(f"SwingScan: {len(picks)} pick(s), {checked}/{len(symbols)} checked. Open the app.")

if __name__ == "__main__":
    main()
