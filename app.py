import os
from datetime import datetime, timedelta
import pytz
import requests
import yfinance as yf
from flask import Flask, jsonify, request, render_template
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

TWELVE_DATA_KEY = os.environ.get("TWELVE_DATA_API_KEY", "").strip()
HISTORY = []
SIGNALS = {}


def bd_time():
    return datetime.now(pytz.timezone("Asia/Dhaka"))


def bd_time_str():
    return bd_time().strftime("%H:%M:%S - %d.%m.%Y")


def fetch_real_1m_candles(pair: str):
    """
    Fetch last 60 real 1-minute OHLC candles for standard Forex pairs.
    Uses Twelve Data if TWELVE_DATA_API_KEY is set, otherwise yfinance.
    """
    clean_pair = pair.replace(" OTC", "").strip()
    if TWELVE_DATA_KEY:
        try:
            resp = requests.get(
                "https://api.twelvedata.com/time_series",
                params={
                    "symbol": clean_pair,
                    "interval": "1min",
                    "outputsize": 60,
                    "apikey": TWELVE_DATA_KEY,
                },
                timeout=8,
            )
            data = resp.json()
            if "values" in data and len(data["values"]) >= 20:
                candles = [
                    {
                        "open": float(v["open"]),
                        "high": float(v["high"]),
                        "low": float(v["low"]),
                        "close": float(v["close"]),
                    }
                    for v in reversed(data["values"])
                ]
                return candles, "TwelveData-1m"
        except Exception:
            pass

    # Fallback: Yahoo Finance 1m real FX feed (e.g., EURUSD=X)
    ticker = clean_pair.replace("/", "") + "=X"
    df = yf.download(ticker, period="1d", interval="1m", progress=False)
    if df is not None and not df.empty:
        df = df.tail(60)
        candles = []
        for _, row in df.iterrows():
            candles.append({
                "open": float(row["Open"].iloc[0] if hasattr(row["Open"], "iloc") else row["Open"]),
                "high": float(row["High"].iloc[0] if hasattr(row["High"], "iloc") else row["High"]),
                "low": float(row["Low"].iloc[0] if hasattr(row["Low"], "iloc") else row["Low"]),
                "close": float(row["Close"].iloc[0] if hasattr(row["Close"], "iloc") else row["Close"]),
            })
        if len(candles) >= 15:
            return candles, "YahooFinance-1m"

    return [], "Unavailable"


def ema(values, period):
    k = 2 / (period + 1)
    val = values[0]
    for v in values[1:]:
        val = v * k + val * (1 - k)
    return val


def rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def analyse_real_market(pair: str):
    if "OTC" in pair.upper():
        return {
            "pair": pair,
            "signal": "NO TRADE",
            "reason": "Quotex OTC pairs have no public external candle API. Select a Real Forex pair (e.g. EUR/USD).",
        }

    candles, source = fetch_real_1m_candles(pair)
    if len(candles) < 20:
        return {
            "pair": pair,
            "signal": "NO TRADE",
            "reason": "Live 1m market feed temporarily unavailable or market closed.",
        }

    closes = [c["close"] for c in candles]
    ema9 = ema(closes[-25:], 9)
    ema21 = ema(closes[-35:], 21)
    rsi14 = rsi(closes, 14)

    last_3 = candles[-3:]
    bullish_streak = sum(1 for c in last_3 if c["close"] > c["open"])
    bearish_streak = sum(1 for c in last_3 if c["close"] < c["open"])

    ranges = [c["high"] - c["low"] for c in candles[-14:]]
    atr = sum(ranges) / len(ranges)
    last_range = candles[-1]["high"] - candles[-1]["low"]

    # Confluence scoring
    trend_up = ema9 > ema21
    direction = "UP" if trend_up else "DOWN"

    c_trend = abs(ema9 - ema21) > (atr * 0.15)
    c_rsi = (rsi14 > 52 and rsi14 < 72) if trend_up else (rsi14 < 48 and rsi14 > 28)
    c_streak = (bullish_streak >= 2) if trend_up else (bearish_streak >= 2)
    c_volatility = last_range >= (atr * 0.45)

    confluence = sum([c_trend, c_rsi, c_streak, c_volatility])
    if confluence < 3:
        return {
            "pair": pair,
            "signal": "NO TRADE",
            "source": source,
            "reason": f"NMT Zone - মার্কেট ভালো না, Wait করো (Confluence {confluence}/4)",
        }

    confidence = 78 if confluence == 3 else 91
    return {
        "pair": pair,
        "source": source,
        "direction": direction,
        "type": "CALL" if direction == "UP" else "PUT",
        "price": round(closes[-1], 5),
        "ema9": round(ema9, 5),
        "ema21": round(ema21, 5),
        "rsi14": round(rsi14, 1),
        "confidence": confidence,
        "level": "Moderate" if confidence < 80 else "Strong",
        "confluence": f"{confluence}/4",
        "entry_time": (bd_time() + timedelta(minutes=1)).strftime("%H:%M"),
        "expiry": "1 MIN",
        "mtg": 1,
    }


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/live-signal", methods=["POST"])
def live_signal():
    data = request.json or {}
    pair = data.get("pair", "EUR/USD")
    ai = data.get("ai", "Claude")
    result = analyse_real_market(pair)
    if result.get("signal") == "NO TRADE":
        return jsonify(result)

    signal_id = f"{pair}_{bd_time().strftime('%H%M%S')}"
    result["signal_id"] = signal_id
    result["ai"] = ai
    result["bd_time"] = bd_time_str()
    result["status"] = "LIVE - Result অপেক্ষায়..."
    SIGNALS[signal_id] = result
    return jsonify(result)


@app.route("/api/check-result", methods=["POST"])
def check_result():
    data = request.json or {}
    signal_id = data.get("signal_id")
    signal = SIGNALS.get(signal_id)
    if not signal:
        return jsonify({"error": "Signal পাওয়া যায় নাই"}), 404

    candles, source = fetch_real_1m_candles(signal["pair"])
    if not candles:
        return jsonify({"error": "Unable to fetch closing 1m candle"}), 502

    entry_price = signal["price"]
    close_price = candles[-1]["close"]
    is_up = close_price > entry_price
    direct_win = (signal["direction"] == "UP" and is_up) or (signal["direction"] == "DOWN" and not is_up)

    if direct_win:
        result_text = "DIRECT WIN"
        is_win = True
    else:
        # Caller can invoke again after MTG1 candle or pass mtg_close_price
        mtg_close = data.get("mtg_close_price")
        if mtg_close is not None:
            mtg_up = float(mtg_close) > close_price
            mtg_win = (signal["direction"] == "UP" and mtg_up) or (signal["direction"] == "DOWN" and not mtg_up)
            result_text = "MTG WIN" if mtg_win else "LOSS"
            is_win = mtg_win
        else:
            result_text = "LOSS"
            is_win = False

    entry = {
        "signal_id": signal_id,
        "time": signal["entry_time"],
        "bd_time": bd_time_str(),
        "pair": signal["pair"],
        "direction": signal["direction"],
        "type": signal["type"],
        "ai": signal["ai"],
        "confidence": signal["confidence"],
        "entry_price": entry_price,
        "close_price": round(close_price, 5),
        "source": source,
        "result": result_text,
        "is_win": is_win,
    }
    HISTORY.append(entry)
    return jsonify(entry)


@app.route("/api/history", methods=["GET"])
def history():
    direct = sum(1 for h in HISTORY if h["result"] == "DIRECT WIN")
    mtg = sum(1 for h in HISTORY if h["result"] == "MTG WIN")
    loss = sum(1 for h in HISTORY if h["result"] == "LOSS")
    total = len(HISTORY)
    accuracy = round(((direct + mtg) / total * 100), 1) if total > 0 else 0
    return jsonify({
        "date": bd_time().strftime("%d.%m.%Y"),
        "timezone": "Asia/Dhaka GMT+6",
        "accuracy": accuracy,
        "direct_win": direct,
        "mtg_win": mtg,
        "loss": loss,
        "total_signals": total,
        "list": HISTORY[::-1],
    })


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
