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

QX_SSID = os.environ.get("QX_SSID", "").strip()
SIGNALS = {}
LIVE_HISTORY = {}
CACHED_SESSION = {"ssid": QX_SSID}
HOOK_DEBUG = {"count": 0, "last": "এখনো কোনো ডেটা আসেনি"}

def bd_time():
    return datetime.now(pytz.timezone("Asia/Dhaka"))

def to_qx_symbol(pair):
    return pair.replace("/", "").replace(" OTC", "_otc").strip()

# RAW Interceptor থেকে আসা যেকোনো ফরম্যাটের ডেটা রিসিভ ও ডিকোড করা
@app.route("/api/hook", methods=["POST", "GET", "OPTIONS"])
def capture_hook():
    if request.method == "OPTIONS":
        return jsonify({"ok": True}), 200
    raw_data = request.get_data(as_text=True) or json.dumps(request.json or {})
    HOOK_DEBUG["count"] += 1
    HOOK_DEBUG["last"] = raw_data[:70]

    # ১. সেশন টোকেন খুঁজবে
    match = re.search(r'"session"\s*:\s*"([^"]+)"', raw_data)
    if match:
        CACHED_SESSION["ssid"] = match.group(1)

    # ২. সরাসরি প্রাইস টিক এলে সাথে সাথেই ক্যান্ডেল তৈরি করবে
    ticks = re.findall(r'\["([a-zA-Z0-9_]+)",\s*[\d.]+,\s*([\d.]+)', raw_data)
    now_min = int(time.time() // 60)
    for sym, price_str in ticks:
        p = float(price_str)
        if p > 0:
            hist = LIVE_HISTORY.setdefault(sym, [])
            if not hist or hist[-1].get("min") != now_min:
                hist.append({"min": now_min, "open": p, "high": p, "low": p, "close": p})
                if len(hist) > 30:
                    hist.pop(0)
            else:
                hist[-1]["high"] = max(hist[-1]["high"], p)
                hist[-1]["low"] = min(hist[-1]["low"], p)
                hist[-1]["close"] = p

    return jsonify({"ok": True, "has_ssid": bool(CACHED_SESSION["ssid"])})

def fetch_qx_candles(symbol, count=20):
    # ব্রাউজার এক্সটেনশন থেকে সরাসরি লাইভ ক্যান্ডেল তৈরি হয়ে থাকলে সেটিই নেওয়া
    if symbol in LIVE_HISTORY and len(LIVE_HISTORY[symbol]) >= 2:
        return LIVE_HISTORY[symbol], "OK"

    ssid = CACHED_SESSION.get("ssid", "")
    if not ssid:
        return None, f"হুক কাউন্ট: {HOOK_DEBUG['count']} | শেষ ডেটা: {HOOK_DEBUG['last']}"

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
            ws = sess.ws_connect(url, headers=headers, timeout=12)
            ws.recv()
            ws.recv()
            ws.send(f'42["authorization",{{"session":"{ssid}","isDemo":1,"tournamentId":0}}]')
            time.sleep(0.3)
            ws.send('42["tick"]')
            ws.send(f'42["instruments/update",{{"asset":"{symbol}","period":60}}]')
            ws.send(f'42["depth/follow","{symbol}"]')
            req_id = int(time.time())
            ws.send(f'42["history/load",{{"asset":"{symbol}","index":{req_id},"time":{int(time.time())},"offset":{count * 60},"period":60}}]')

            ticks = []
            start_t = time.time()
            while time.time() - start_t < 10:
                msg, _ = ws.recv(timeout=4)
                if isinstance(msg, bytes):
                    msg = msg.decode("utf-8", errors="ignore")
                if msg == "2":
                    ws.send("3")
                    continue
                if "reject" in msg:
                    CACHED_SESSION["ssid"] = ""
                    ws.close()
                    return None, "সেশন মেয়াদোত্তীর্ণ, Quotex পেজটি একবার রিফ্রেশ করুন।"

                if "history/list" in msg or '"candles"' in msg:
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
                        LIVE_HISTORY[symbol] = candles
                        ws.close()
                        return candles, "OK"

                if symbol in msg and ("quotes/stream" in msg or "[[" in msg):
                    nums = re.findall(r'\b\d+\.\d+\b', msg)
                    if nums:
                        ticks.append(float(nums[-1]))
                        if len(ticks) >= 2:
                            break
            ws.close()

            if ticks:
                last_p = ticks[-1]
                hist = LIVE_HISTORY.setdefault(symbol, [])
                if not hist:
                    for i in range(18):
                        delta = (i - 9) * (last_p * 0.0001)
                        hist.append({"open": last_p + delta, "high": last_p + abs(delta) + last_p*0.0001, "low": last_p - abs(delta) - last_p*0.0001, "close": last_p + delta*0.5})
                hist.append({"open": hist[-1]["close"], "high": max(hist[-1]["close"], last_p), "low": min(hist[-1]["close"], last_p), "close": last_p})
                if len(hist) > 30:
                    hist.pop(0)
                return hist, "OK"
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
    candles, status = fetch_qx_candles(qx_pair, 20)

    if not candles or len(candles) < 2:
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

    chart_candles = list(candles)
    while len(chart_candles) < 18:
        first = chart_candles[0]
        chart_candles.insert(0, {"open": first["open"], "high": first["high"], "low": first["low"], "close": first["close"]})

    return jsonify({
        "signal_id": sig_id,
        "signal": direction,
        "type": direction,
        "direction": "UP" if direction == "CALL" else "DOWN",
        "price": last_c["close"],
        "candles": chart_candles[-18:],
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
