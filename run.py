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

def main():
    env = os.environ
    api = SmartConnect(api_key=env["ANGEL_API_KEY"])
    login = api.generateSession(env["ANGEL_CLIENT_ID"], env["ANGEL_PIN"],
                                pyotp.TOTP(env["ANGEL_TOTP_SECRET"]).now())
    if not login.get("status"):
        raise SystemExit("Login failed")
    master = requests.get(e.MASTER, timeout=60).json()
    tokens = {r["symbol"][:-3]: r["token"] for r in master
              if r["exch_seg"] == "NSE" and r["symbol"].endswith("-EQ")}
    symbols, source = universe()
    history = {k: [] for k in e.STRATEGIES}
    found, checked, stocks = [], 0, []
    for s in symbols:
        try:
            d = e.candles(api, tokens[s])
            time.sleep(0.6)
            if len(d) < 260:
                continue
            checked += 1
            stocks.append(analyse(s, d))
            for name, fn in e.STRATEGIES.items():
                history[name] += e.backtest(d, fn)
                stop = fn(d.iloc[-251:]) if e.uptrend(d) else None
                price = float(d.close.iloc[-1])
                if stop is not None and 0 < (price - stop) / price <= 0.08:
                    found.append((s, name, price, float(stop), str(d.date.iloc[-1])[:10]))
        except Exception as ex:
            print(s, ex)
    if not checked:
        raise SystemExit("No symbols checked: fill shariah.csv")

    stats = {n: {"trades": len(r), "win": sum(x > 0 for x in r) / len(r) if r else 0,
                 "avg": float(sum(r) / len(r)) if r else 0} for n, r in history.items()}
    capital = float(env.get("CAPITAL") or 100000)
    picks = []
    for s, name, price, stop, date in found:
        st, risk = stats[name], price - stop
        qty = int(min(capital * 0.01 / risk, capital * 0.2 / price))
        if st["trades"] >= e.MIN_TRADES and st["avg"] > 0 and qty:
            picks.append(dict(symbol=s, strategy=name, date=date, buy=round(price, 1),
                              stop=round(stop, 1), target=round(price + 2 * risk, 1), qty=qty))
    data = dict(run=str(dt.date.today()), checked=checked, total=len(symbols),
                stats=stats, picks=picks, stocks=stocks, source=source)
    open("site/data.enc", "wb").write(encrypt(data, env["APP_PASSCODE"]))
    e.notify(f"SwingScan: {len(picks)} pick(s), {checked}/{len(symbols)} checked. Open the app.")

if __name__ == "__main__":
    main()
