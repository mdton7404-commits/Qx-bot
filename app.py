import os
import re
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
CACHED_SESSION = {"ssid": QX_SSID, "cookie": ""}

def bd_time():
    return datetime.now(pytz.timezone("Asia/Dhaka"))

def to_qx_symbol(pair):
    return pair.replace("/", "").replace(" OTC", "_otc").strip()

def get_active_qx_session():
    if CACHED_SESSION["ssid"]:
        return CACHED_SESSION["ssid"], CACHED_SESSION["cookie"], "OK"
    if not QX_EMAIL or not QX_PASSWORD:
        return "", "", "Render-এ QX_EMAIL ও QX_PASSWORD সেট করা নেই"

    try:
        sess = cffi_req.Session(impersonate="chrome120")
        login_page = sess.get("https://market-qx.info", timeout=12)
        csrf_match = re.search(r'name="_token"\s+value="([^"]+)"', login_page.text)
        csrf = csrf_match.group(1) if csrf_match else ""

        payload = {"_token": csrf, "email": QX_EMAIL, "password": QX_PASSWORD}
        res = sess.post("https://market-qx.info", data=payload, timeout=12)
        trade_page = sess.get("https://market-qx.info", timeout=12)

        token_match = re.search(r'"token"\s*:\s*"([^"]+)"', trade_page.text)
        if token_match:
            CACHED_SESSION["ssid"] = token_match.group(1)
            CACHED_SESSION["cookie"] = "; ".join([f"{k}={v}" for k, v in sess.cookies.items()])
            return CACHED_SESSION["ssid"], CACHED_SESSION["cookie"], "OK"
        return "", "", "Quotex লগইন ভেরিফিকেশন/OTP আটকেছে (Render-এ নতুন QX_SSID দিন)"
    except Exception as e:
        return "", "", f"লগইন ত্রুটি: {str(e)[:45]}"

def fetch_qx_candles(symbol, count=22):
    ssid, cookie_str, status = get_active_qx_session()
    if not ssid:
        return None, status

    ws_urls = [
        "wss://ws2.market-qx.info/socket.io/?EIO=3&transport=websocket",
        "wss://ws.market-qx.info/socket.io/?EIO=3&transport=websocket"
    ]
    headers = {"Origin": "https://market-qx.info"}
    if cookie_str:
        headers["Cookie"] = cookie_str

    last_err = "Timeout"
    for url in ws_urls:
        try:
            sess = cffi_req.Session(impersonate="chrome120")
            ws = sess.ws_connect(url, headers=headers, timeout=12)
            ws.recv()
            ws.recv()
            ws.send(f'42["authorization",{{"session":"{ssid}","isDemo":1,"tournamentId":0}}]')
            time.sleep(0.5)
            ws.send('42["instruments/list",{"_placeholder":true,"num":0}]')
            ws.send(f'42["instruments/update",{{"asset":"{symbol}","period":60}}]')
            req_id = int(time.time())
            ws.send(f'42["history/load",{{"asset":"{symbol}","index":{req_id},"time":{int(time.time())},"offset":{count * 60},"period":60}}]')

            for _ in range(25):
                msg, _ = ws.recv(timeout=6)
                if isinstance(msg, bytes):
                    msg = msg.decode("utf-8", errors="ignore")
                if "reject" in msg:
                    CACHED_SESSION["ssid"] = ""
                    ws.close()
                    return None, "সেশন মেয়াদোত্তীর্ণ, আবার Re-Analyze চাপুন"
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
                    ws.close()
                    if candles:
                        return candles, "OK"
            ws.close()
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
    candles, status = fetch_qx_candles(qx_pair, 22)

    if not candles or len(candles) < 10:
        return jsonify({"signal": "NO TRADE", "reason": status})

    closes = [c["close"] for c in candles]
    last_c = candles[-1]
    ema5 = sum(closes[-5:]) / 5
    ema14 = sum(closes[-14:]) / 14
    rsi = calc_rsi(closes, 14)

    # ৩-স্টেপ কনফ্লুয়েন্স একুরেট ফিল্টার
    if ema5 > ema14 and last_c["close"] > last_c["open"] and 50 <= rsi <= 75:
        direction = "CALL"
    elif ema5 < ema14 and last_c["close"] < last_c["open"] and 25 <= rsi <= 50:
        direction = "PUT"
    else:
        return jsonify({"signal": "NO TRADE", "reason": f"NMT Zone - মার্কেট সাইডওয়ে (RSI: {int(rsi)})"})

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
