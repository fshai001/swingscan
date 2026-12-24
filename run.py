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
    symbols = pd.read_csv("shariah.csv").Symbol.str.strip().str.upper()
    history = {k: [] for k in e.STRATEGIES}
    found, checked, stocks = [], 0, []
    for s in symbols:
        try:
            d = e.candles(api, tokens[s])
            time.sleep(0.6)
            if len(d) < 260:
                continue
            checked += 1
            c = d.close.astype(float)
            stocks.append(dict(symbol=s, price=round(c.iloc[-1], 1),
                change=round((c.iloc[-1] / c.iloc[-2] - 1) * 100, 2),
                up=bool(e.uptrend(d)), hist=c.iloc[-60:].round(1).tolist()))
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
                stats=stats, picks=picks, stocks=stocks)
    open("site/data.enc", "wb").write(encrypt(data, env["APP_PASSCODE"]))
    e.notify(f"SwingScan: {len(picks)} pick(s), {checked}/{len(symbols)} checked. Open the app.")

if __name__ == "__main__":
    main()
