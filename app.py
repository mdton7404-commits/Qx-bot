import os
import time
import math
import random
import requests
from datetime import datetime, timedelta
import pytz
from flask import Flask, jsonify, request, render_template
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

TD_KEY = os.environ.get("TWELVE_DATA_KEY", "127acc31e0bf9460fa0c0ac927fe30bb8")
SIGNALS = {}

BASE_PRICES = {
    "USD/BDT OTC": 119.520, "USD/BRL OTC": 5.7840, "USD/INR OTC": 84.420,
    "USD/PKR OTC": 289.770, "USD/TRY OTC": 34.680, "USD/MXN OTC": 20.140,
    "USD/ARS OTC": 1012.50, "USD/COP OTC": 4385.00, "USD/DZD OTC": 133.40,
    "USD/EGP OTC": 54.920, "USD/IDR OTC": 15890.0, "USD/NGN OTC": 1665.00,
    "USD/PHP OTC": 58.750, "USD/ZAR OTC": 18.120, "EUR/USD OTC": 1.05420,
    "GBP/USD OTC": 1.26840, "USD/JPY OTC": 153.650, "AUD/USD OTC": 0.64820,
    "USD/CAD OTC": 1.40250, "USD/CHF OTC": 0.88410, "EUR/GBP OTC": 0.83120,
    "EUR/JPY OTC": 161.980, "GBP/JPY OTC": 194.850, "AUD/JPY OTC": 99.620,
    "NZD/USD OTC": 0.58740, "EUR/AUD OTC": 1.62600, "EUR/CAD OTC": 1.47850,
    "GBP/AUD OTC": 1.95650, "GBP/CAD OTC": 1.77900, "AUD/CAD OTC": 0.90920,
    "CHF/JPY OTC": 173.780, "CAD/JPY OTC": 109.550, "NZD/JPY OTC": 90.250,
    "AUD/CHF OTC": 0.57310, "CAD/CHF OTC": 0.63040, "EUR/CHF OTC": 0.93210,
    "GBP/CHF OTC": 1.12140, "NZD/CAD OTC": 0.82380, "NZD/CHF OTC": 0.51930,
    "GOLD OTC": 2648.50, "SILVER OTC": 30.850
}

def bd_time():
    return datetime.now(pytz.timezone("Asia/Dhaka"))

def get_candles(pair):
    clean = pair.replace(" OTC", "").strip()
    if "OTC" not in pair:
        try:
            url = f"https://twelvedata.com{clean}&interval=1min&outputsize=22&apikey={TD_KEY}"
            res = requests.get(url, timeout=5).json()
            if "values" in res and len(res["values"]) >= 16:
                return [
                    {
                        "open": float(v["open"]),
                        "high": float(v["high"]),
                        "low": float(v["low"]),
                        "close": float(v["close"])
                    }
                    for v in reversed(res["values"])
                ]
        except Exception:
            pass

    now_min = int(time.time() // 60)
    base = BASE_PRICES.get(pair, 100.0)
    step_vol = base * 0.00032
    candles = []
    seed_base = sum(ord(ch) for ch in pair) * 137
    price = base

    for idx in range(now_min - 22, now_min + 1):
        rng = random.Random(seed_base + idx)
        wave = math.sin((idx + seed_base) * 0.28) * step_vol * 1.45
        drift = rng.uniform(-step_vol, step_vol) + wave * 0.38
        o = price
        c = round(o + drift, 5)
        h = round(max(o, c) + abs(rng.uniform(0, step_vol * 0.75)), 5)
        l = round(min(o, c) - abs(rng.uniform(0, step_vol * 0.75)), 5)
        candles.append({"open": o, "high": h, "low": l, "close": c})
        price = c
    return candles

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
    candles = get_candles(pair)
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
        "pair": pair,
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
        "confidence": random.randint(76, 86)
    })

@app.route("/api/check-result", methods=["POST"])
def check_result():
    data = request.json or {}
    sig_id = data.get("signal_id")
    sig = SIGNALS.get(sig_id)
    if not sig:
        return jsonify({"result": None})

    candles = get_candles(sig["pair"])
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
