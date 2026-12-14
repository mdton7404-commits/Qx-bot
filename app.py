import os
import json
import time
import asyncio
from datetime import datetime, timedelta
import pytz
from flask import Flask, jsonify, request, render_template
from flask_cors import CORS
from pyquotex.stable_api import Quotex
from pyquotex.http.login import Login

app = Flask(__name__)
CORS(app)

QX_EMAIL = os.environ.get("QX_EMAIL", "")
QX_PASSWORD = os.environ.get("QX_PASSWORD", "")
QX_COOKIES = os.environ.get("QX_COOKIES", "")

client = Quotex(email=QX_EMAIL, password=QX_PASSWORD)
is_connected = False
last_error = ""
SIGNALS = {}

def bd_time():
    return datetime.now(pytz.timezone("Asia/Dhaka"))

def format_cookie_header(raw_json):
    try:
        items = json.loads(raw_json)
        return "; ".join([f"{c['name']}={c['value']}" for c in items if 'name' in c and 'value' in c])
    except Exception:
        return ""

async def ensure_qx():
    global is_connected, last_error
    if not is_connected:
        try:
            cookie_str = format_cookie_header(QX_COOKIES)
            if cookie_str:
                client.set_session(
                    user_agent="Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36",
                    cookies=cookie_str,
                    ssid=""
                )
            # সরাসরি কুকি দিয়ে Quotex সার্ভার থেকে SSID বের করে WebSocket কানেক্ট করা
            import requests as req
            headers = {
                "User-Agent": "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36",
                "Cookie": cookie_str,
                "Referer": "https://market-qx.info"
            }
            resp = req.get("https://market-qx.info", headers=headers, timeout=15)
            import re
            match = re.search(r'"token"\s*:\s*"([^"]+)"', resp.text)
            if match:
                ssid_token = match.group(1)
                client.set_session(
                    user_agent=headers["User-Agent"],
                    cookies=cookie_str,
                    ssid=ssid_token
                )
                ok, reason = await client.connect()
                is_connected = bool(ok)
                last_error = str(reason)
            else:
                last_error = "কুকি থেকে সেশন টোকেন পাওয়া যায়নি (নতুন করে Quotex-এ লগইন করে কুকি নিন)"
                is_connected = False
        except Exception as e:
            last_error = str(e)
            is_connected = False
    return is_connected

def to_qx_symbol(pair):
    return pair.replace("/", "").replace(" OTC", "_otc").strip()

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
    if not loop.run_until_complete(ensure_qx()):
        return jsonify({
            "signal": "NO TRADE",
            "reason": f"{last_error[:80]}"
        })

    candles = loop.run_until_complete(client.get_candles(qx_pair, time.time(), 60, 25))
    if not candles or len(candles) < 16:
        return jsonify({"signal": "NO TRADE", "reason": "Quotex থেকে এই পেয়ারে লাইভ ক্যান্ডেল পাওয়া যাচ্ছে না।"})

    closes = [c["close"] for c in candles]
    last_c = candles[-1]
    ema5 = sum(closes[-5:]) / 5
    ema14 = sum(closes[-14:]) / 14
    rsi = calc_rsi(closes, 14)

    if ema5 > ema14 and last_c["close"] > last_c["open"] and 50 <= rsi <= 75:
        direction = "CALL"
    elif ema5 < ema14 and last_c["close"] < last_c["open"] and 25 <= rsi <= 50:
        direction = "PUT"
    else:
        return jsonify({
            "signal": "NO TRADE",
            "reason": f"NMT Zone - মার্কেট সাইডওয়ে (RSI: {int(rsi)})। ভালো সিগন্যালের জন্য Wait করুন।"
        })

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
    loop.run_until_complete(ensure_qx())
    candles = loop.run_until_complete(client.get_candles(sig["pair"], time.time(), 60, 2))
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
