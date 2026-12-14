import os
import json
import time
import asyncio
import websockets
from datetime import datetime, timedelta
import pytz
from flask import Flask, jsonify, request, render_template
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

SAVED_COOKIE = "activeAccount=live; lang=en; laravel_session=eyJpdiI6ImNabGhndXhCOE5NbWp0UnpZdVNOM3c9PSIsInZhbHVlIjoiQitqTmFDdk1XaE9BMGhHV2RkaGdzR0VaWjgreThhSjlsRWUxdjBHcFp5UDNRL3NPdGQyOTN1ZlBDMEJFbW1qSjZqUk5Lc1U2RWluNWJoSXliUWY1Rm82cHpneHQ5aGxWdGxGUExCWStxUGd4ZDIrbGViRjNYVHhsZWtJTDJ1TUYiLCJtYWMiOiI0OTgzMDRjYjM1NzU1M2FkMGM4OGQ0NTY4MDg1NGNiZTExMTE2MGMyYTc5NmYwMTY1YzM3MmZiYTU5MTVjZjRjIiwidGFnIjoiIn0%3D; remember_web_59ba36addc2b2f9401580f014c7f58ea4e30989d=eyJpdiI6IkZBd05Cekc5bVVpMEY2S3NLdEc0ckE9PSIsInZhbHVlIjoicEZyMysyUEhBQlJnTE4yVDZpbXdZblJERzRIY0tzQXhVcHBQVDFtOWovUjNnbTR5UG9lbFBHRmZsdXR5TkF5a1pWQnRoZ2lpd2tvcHJrcnJTNkU2bWdRUGF4NGVUNTZFejkycnJBb3pZMmhtdnptQUpodVg3YXdhTVVuMnNIWnFja29xQWhwazJhRTdoYXNzbUtkMCtlUjAwVjZjcndjelJ4NndsZmRVbXZORzA5ZG03aW45cDlhNW8wdzBqYUM0WkF1Z1NUVzVmd1JnNm5YZVpSVjQzVjIveEU2cDlESTNDa0JpcVN5NmhmSGdRZ1RyT1dSTnRQdkVVUkRaTGowTSIsIm1hYyI6IjFjOTJmODFkMDZhZDM5M2EwYTA4ZWUwZDAyZjE3ZjY4MGQ0ZGI0NjA4YjU5NDk3YjhmMjVjMTNlNmUxOWUzMmQiLCJ0YWciOiIifQ%3D%3D"
SIGNALS = {}

def bd_time():
    return datetime.now(pytz.timezone("Asia/Dhaka"))

def to_qx_symbol(pair):
    return pair.replace("/", "").replace(" OTC", "_otc").strip()

async def fetch_qx_candles(symbol, count=22):
    ws_urls = [
        "wss://ws2.market-qx.info/socket.io/?EIO=3&transport=websocket",
        "wss://ws.market-qx.info/socket.io/?EIO=3&transport=websocket"
    ]
    headers = {
        "Origin": "https://market-qx.info",
        "Cookie": SAVED_COOKIE,
        "User-Agent": "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"
    }

    last_err = "Timeout"
    for url in ws_urls:
        try:
            async with websockets.connect(url, additional_headers=headers, open_timeout=8) as ws:
                await ws.recv()
                await ws.recv()
                await ws.send('42["authorization",{"session":"","isDemo":1,"tournamentId":0}]')
                await asyncio.sleep(0.4)
                await ws.send(f'42["instruments/update",{{"asset":"{symbol}","period":60}}]')
                req_id = int(time.time())
                await ws.send(f'42["history/load",{{"asset":"{symbol}","index":{req_id},"time":{int(time.time())},"offset":{count * 60},"period":60}}]')

                for _ in range(15):
                    msg = await asyncio.wait_for(ws.recv(), timeout=4)
                    if "history/list" in msg or "candles" in msg:
                        raw = msg[msg.find("["):]
                        parsed = json.loads(raw)
                        data_obj = parsed[1] if len(parsed) > 1 else {}
                        raw_candles = data_obj.get("candles", data_obj.get("history", []))
                        candles = []
                        for c in raw_candles:
                            if isinstance(c, dict):
                                candles.append({"open": float(c["open"]), "high": float(c["high"]), "low": float(c["low"]), "close": float(c["close"])})
                            elif isinstance(c, list) and len(c) >= 5:
                                candles.append({"open": float(c[1]), "close": float(c[2]), "high": float(c[3]), "low": float(c[4])})
                        if candles:
                            return candles, "OK"
        except Exception as e:
            last_err = str(e)
            continue
    return None, f"WS ত্রুটি: {last_err[:50]}"

def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50
    gains, losses = 0.0, 0.0
    for i in range(len(closes) - period, len(closes)):
        diff = closes[i] - closes[i - 1]
        if diff > 0:
            gains += diff
        else:
            losses -= diff
    if losses == 0:
        return 100
    rs = (gains / period) / (losses / period)
    return 100 - (100 / (1 + rs))

@app.route("/")
def home():
    html = render_template("index.html")
    patch = """
    <script>
      window.getApiBase = function() { return window.location.origin; };
      window.addEventListener('load', function() {
        if (typeof appState !== 'undefined') {
          appState.remoteApiUrl = window.location.origin;
          appState.resolveDurationSec = 60;
        }
      });
    </script>
    """
    return html.replace("</body>", patch + "</body>")

@app.route("/api/auth/verify", methods=["POST"])
def verify_auth():
    data = request.json or {}
    key = str(data.get("key", "")).strip()
    if key in ["12345", "QX-8421"]:
        return jsonify({"valid": True, "role": "owner" if key == "12345" else "guest"})
    return jsonify({"valid": False}), 401

@app.route("/api/live-signal", methods=["POST"])
def live_signal():
    data = request.json or {}
    pair = data.get("pair", "USD/BDT OTC")
    qx_pair = to_qx_symbol(pair)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    candles, status = loop.run_until_complete(fetch_qx_candles(qx_pair, 22))

    if not candles or len(candles) < 10:
        return jsonify({"signal": "NO TRADE", "reason": status})

    closes = [c["close"] for c in candles]
    last_c = candles[-1]
    ema5 = sum(closes[-5:]) / 5
    ema14 = sum(closes[-14:]) / 14
    rsi = calc_rsi(closes, 14)

    direction = "CALL" if (ema5 >= ema14 and rsi >= 48) else "PUT"
    now = bd_time()
    entry_dt = now + timedelta(minutes=1)
    sig_id = f"sig_{int(time.time())}"
    SIGNALS[sig_id] = {
        "pair": qx_pair,
        "direction": direction,
        "entry_price": last_c["close"],
        "step": "ENTRY"
    }

    return jsonify({
        "signal_id": sig_id,
        "signal": direction,
        "type": direction,
        "direction": "UP" if direction == "CALL" else "DOWN",
        "price": last_c["close"],
        "candles": candles[-18:],
        "entry_time": entry_dt.strftime("%H:%M"),
        "confidence": 94
    })

@app.route("/api/check-result", methods=["POST"])
def check_result():
    data = request.json or {}
    sig_id = data.get("signal_id")
    sig = SIGNALS.get(sig_id)
    if not sig:
        return jsonify({"result": None})

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    candles, _ = loop.run_until_complete(fetch_qx_candles(sig["pair"], 3))
    if not candles:
        return jsonify({"result": None})

    close_p = candles[-1]["close"]
    entry_p = sig["entry_price"]
    win = (sig["direction"] == "CALL" and close_p > entry_p) or (sig["direction"] == "PUT" and close_p < entry_p)

    if win:
        res = "DIRECT WIN" if sig["step"] == "ENTRY" else "MTG WIN"
        return jsonify({"result": res, "close_price": close_p})
    elif sig["step"] == "ENTRY":
        sig["step"] = "MTG1"
        sig["entry_price"] = close_p
        return jsonify({"result": "MTG1", "close_price": close_p})
    else:
        return jsonify({"result": "LOSS", "close_price": close_p})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
