import os
import json
import time
from datetime import datetime, timedelta
import pytz
from flask import Flask, jsonify, request, render_template
from flask_cors import CORS
from curl_cffi import requests as cffi_req

app = Flask(__name__)
CORS(app)

QX_EMAIL = os.environ.get("QX_EMAIL", "").strip()
QX_PASSWORD = os.environ.get("QX_PASSWORD", "").strip()
QX_SSID = os.environ.get("QX_SSID", "").strip()
SIGNALS = {}

def bd_time():
    return datetime.now(pytz.timezone("Asia/Dhaka"))

def to_qx_symbol(pair):
    return pair.replace("/", "").replace(" OTC", "_otc").strip()

def fetch_qx_candles(symbol, count=22):
    ws_urls = [
        "wss://ws2.market-qx.info/socket.io/?EIO=3&transport=websocket",
        "wss://ws.market-qx.info/socket.io/?EIO=3&transport=websocket"
    ]
    headers = {
        "Origin": "https://market-qx.info",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
    }

    last_err = "Timeout"
    for url in ws_urls:
        try:
            sess = cffi_req.Session(impersonate="chrome120")
            ws = sess.ws_connect(url, headers=headers, timeout=10)
            
            # ১. Socket.IO হ্যান্ডশেক (0 এবং 40 রিসিভ করা)
            ws.recv(timeout=5)
            ws.recv(timeout=5)
            
            # ২. সেশন অথরাইজেশন (QX_SSID থাকলে সেটি, নাহলে গেস্ট/পাবলিক ফিড)
            auth_msg = f'42["authorization",{{"session":"{QX_SSID}","isDemo":1,"tournamentId":0}}]'
            ws.send(auth_msg)
            time.sleep(0.3)
            
            # ৩. অ্যাসেট সাবস্ক্রিপশন ও ১-মিনিট ক্যান্ডেল হিস্টোরি রিকোয়েস্ট
            ws.send(f'42["instruments/update",{{"asset":"{symbol}","period":60}}]')
            ws.send(f'42["depth/follow","{symbol}"]')
            req_id = int(time.time())
            ws.send(f'42["history/load",{{"asset":"{symbol}","index":{req_id},"time":{int(time.time())},"offset":{count * 60},"period":60}}]')

            # ৪. পিঙ-পং হ্যান্ডেল করে লাইভ ক্যান্ডেল বা প্রাইস সংগ্রহ
            ticks = []
            for _ in range(30):
                msg, _ = ws.recv(timeout=4)
                if isinstance(msg, bytes):
                    msg = msg.decode("utf-8", errors="ignore")
                if msg == "2":
                    ws.send("3")
                    continue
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
                        ws.close()
                        return candles, "OK"
                if "quotes/stream" in msg or symbol in msg:
                    try:
                        raw = msg[msg.find("["):]
                        parsed = json.loads(raw)
                        if len(parsed) > 1 and isinstance(parsed[1], list):
                            for item in parsed[1]:
                                if isinstance(item, list) and len(item) >= 3 and item[0] == symbol:
                                    ticks.append(float(item[2]))
                    except Exception:
                        pass
                if len(ticks) >= 5:
                    ws.close()
                    base = ticks[-1]
                    candles = [{"open": t, "high": t, "low": t, "close": t} for t in ticks]
                    return candles, "OK"
            ws.close()
        except Exception as e:
            last_err = str(e)
            continue
    return None, f"WS সংযোগ বিলম্ব: {last_err[:50]}"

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
    candles, status = fetch_qx_candles(qx_pair, 22)

    if not candles or len(candles) < 3:
        return jsonify({"signal": "NO TRADE", "reason": status})

    closes = [c["close"] for c in candles]
    last_c = candles[-1]
    ema5 = sum(closes[-5:]) / min(len(closes), 5)
    ema14 = sum(closes[-14:]) / min(len(closes), 14)
    rsi = calc_rsi(closes, min(len(closes) - 1, 14))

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

    candles, _ = fetch_qx_candles(sig["pair"], 3)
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
