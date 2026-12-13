import os
import time
import asyncio
from datetime import datetime, timedelta
import pytz
from flask import Flask, jsonify, request, render_template
from flask_cors import CORS
from pyquotex.stable_api import Quotex

app = Flask(__name__)
CORS(app)

QX_EMAIL = os.environ.get("QX_EMAIL", "")
QX_PASSWORD = os.environ.get("QX_PASSWORD", "")
QX_SSID = os.environ.get("QX_SSID", "")

client = Quotex(email=QX_EMAIL, password=QX_PASSWORD)
is_connected = False
last_error = ""
SIGNALS = {}

def bd_time():
    return datetime.now(pytz.timezone("Asia/Dhaka"))

async def ensure_qx():
    global is_connected, last_error
    if not is_connected:
        try:
            if QX_SSID:
                client.set_session(user_agent="Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36", cookies="", ssid=QX_SSID)
            ok, reason = await client.connect()
            is_connected = ok
            last_error = str(reason)
        except Exception as e:
            last_error = str(e)
            is_connected = False
    return is_connected

def to_qx_symbol(pair):
    return pair.replace("/", "").replace(" OTC", "_otc").strip()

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
            "reason": f"Render-এ QX_SSID বসানো প্রয়োজন! ({last_error[:45]})"
        })

    candles = loop.run_until_complete(client.get_candles(qx_pair, time.time(), 60, 20))
    if not candles or len(candles) < 5:
        return jsonify({"signal": "NO TRADE", "reason": "Quotex থেকে লাইভ ক্যান্ডেল ডেটা পাওয়া যাচ্ছে না।"})

    closes = [c["close"] for c in candles]
    last_c = candles[-1]
    ema5 = sum(closes[-5:]) / 5
    ema12 = sum(closes[-12:]) / 12
    direction = "CALL" if (ema5 > ema12 and last_c["close"] >= last_c["open"]) else "PUT"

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
        "confidence": 92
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
