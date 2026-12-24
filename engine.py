"""SwingScan daily scanner: alerts only, never places orders.

Setup
  pip install smartapi-python pyotp pandas requests logzero websocket-client
  Create shariah.csv next to this file with one column headed Symbol (e.g. INFY).
  Set env vars: ANGEL_API_KEY, ANGEL_CLIENT_ID, ANGEL_PIN, ANGEL_TOTP_SECRET,
                TG_TOKEN, TG_CHAT_ID, CAPITAL
Run after 4 pm on trading days:  python run.py
"""
import os, time, datetime as dt
import pandas as pd, pyotp, requests
from SmartApi import SmartConnect

COST = 0.003       # assumed round-trip charges + slippage
HOLD = 5           # trading days (about 1 week)
MIN_TRADES = 30    # fewer past trades than this proves nothing
MASTER = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"


def volume_ok(d):
    return d.volume.iloc[-1] > 1.5 * d.volume.iloc[-21:-1].mean()


def breakout(d):
    """Tight 10-day range, then a high-volume close above the 20-day high."""
    t, last10 = d.iloc[-1], d.iloc[-11:-1]
    tight = last10.high.max() / last10.low.min() - 1 < 0.10
    strong = t.close > t.low + 0.66 * (t.high - t.low)
    if tight and strong and volume_ok(d) and t.close > d.high.iloc[-21:-1].max():
        return last10.low.min()          # stop-loss
    return None


def cup_handle(d):
    for h in (5, 10, 15):                # handle length
        for n in (40, 70, 120):          # cup length
            if len(d) < n + h + 1:
                continue
            cup, handle = d.iloc[-n-h-1:-h-1], d.iloc[-h-1:-1]
            q = n // 4
            left = cup.high.iloc[:q].max()
            right = cup.high.iloc[-q:].max()
            bottom = cup.low.iloc[q:-q].min()
            if (bottom <= cup.low.min()
                    and 0.12 <= (left - bottom) / left <= 0.35
                    and 0.95 * left <= right <= 1.05 * left
                    and handle.low.min() >= 0.88 * right
                    and d.close.iloc[-1] > handle.high.max()
                    and d.close.iloc[-2] <= handle.high.max()
                    and volume_ok(d)):
                return handle.low.min()
    return None


STRATEGIES = {"Breakout": breakout, "Cup & handle": cup_handle}


def uptrend(d):
    c = d.close
    return len(c) >= 200 and c.iloc[-1] > c.iloc[-50:].mean() > c.iloc[-200:].mean()


def backtest(d, strategy):
    """Buy next open, exit at stop, 2R target, or close of day 5."""
    results, i = [], 200
    while i < len(d) - HOLD:
        past = d.iloc[max(0, i - 250):i + 1]
        stop = strategy(past) if uptrend(past) else None
        entry = d.open.iloc[i + 1]
        if stop is None or not 0 < (entry - stop) / entry <= 0.08:
            i += 1
            continue
        target = entry + 2 * (entry - stop)
        for j in range(i + 1, i + 1 + HOLD):
            day = d.iloc[j]
            if day.low <= stop:           # assume stop hits first
                exit_price = min(day.open, stop)
                break
            if day.high >= target:
                exit_price = max(day.open, target)
                break
        else:
            exit_price = d.close.iloc[j]
        results.append(exit_price / entry - 1 - COST)
        i = j + 1
    return results


def candles(api, token):
    now = dt.datetime.now()
    reply = api.getCandleData({
        "exchange": "NSE", "symboltoken": token, "interval": "ONE_DAY",
        "fromdate": (now - dt.timedelta(days=1500)).strftime("%Y-%m-%d 09:15"),
        "todate": now.strftime("%Y-%m-%d %H:%M")})
    cols = ["date", "open", "high", "low", "close", "volume"]
    return pd.DataFrame(reply.get("data") or [], columns=cols)


def notify(text):
    requests.post(f"https://api.telegram.org/bot{os.environ['TG_TOKEN']}/sendMessage",
                  json={"chat_id": os.environ["TG_CHAT_ID"], "text": text},
                  timeout=20).raise_for_status()


def main():
    env = os.environ
    api = SmartConnect(api_key=env["ANGEL_API_KEY"])
    login = api.generateSession(env["ANGEL_CLIENT_ID"], env["ANGEL_PIN"],
                                pyotp.TOTP(env["ANGEL_TOTP_SECRET"]).now())
    if not login.get("status"):
        raise SystemExit(f"Login failed: {login.get('message')}")

    master = requests.get(MASTER, timeout=60).json()
    tokens = {r["symbol"][:-3]: r["token"] for r in master
              if r["exch_seg"] == "NSE" and r["symbol"].endswith("-EQ")}
    symbols = pd.read_csv("shariah.csv").Symbol.str.strip().str.upper()

    history = {k: [] for k in STRATEGIES}
    signals, failed = [], []
    for s in symbols:
        try:
            d = candles(api, tokens[s])
            time.sleep(0.6)              # stay inside rate limits
            if len(d) < 260:
                failed.append(s)
                continue
            for name, fn in STRATEGIES.items():
                history[name] += backtest(d, fn)
                stop = fn(d.iloc[-251:]) if uptrend(d) else None
                price = d.close.iloc[-1]
                if stop is not None and 0 < (price - stop) / price <= 0.08:
                    signals.append((s, name, price, stop))
        except Exception as e:
            failed.append(s)
            print(s, e)

    capital = float(env.get("CAPITAL", 100000))
    lines = [f"SwingScan {dt.date.today()}"]
    for name, r in history.items():
        if r:
            win = sum(x > 0 for x in r) / len(r)
            lines.append(f"{name}: {len(r)} past trades, {win:.0%} won, "
                         f"average {sum(r)/len(r):+.2%} after costs")
    picks = 0
    for s, name, price, stop in signals:
        r = history[name]
        if len(r) < MIN_TRADES or sum(r) <= 0:
            continue                     # strategy has not earned trust
        risk = price - stop
        qty = int(min(capital * 0.01 / risk, capital * 0.2 / price))
        if qty:
            picks += 1
            lines.append(f"\n{s} ({name})\nBuy near {price:.1f} | Stop {stop:.1f} | "
                         f"Target {price + 2*risk:.1f} | Qty {qty} | Exit by day {HOLD}")
    if not picks:
        lines.append("\nNo qualifying setup today. Stay in cash.")
    if failed:
        lines.append(f"\nNot checked: {len(failed)} of {len(symbols)} symbols")
    notify("\n".join(lines))


if __name__ == "__main__":
    main()
