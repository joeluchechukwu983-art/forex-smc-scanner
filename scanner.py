import os
import time
from datetime import datetime, timezone
import requests
import yfinance as yf
import pandas as pd

# 7 USD Majors + 21 Major Crosses = 28 Pairs
PAIRS = [
    "EURUSD=X", "GBPUSD=X", "USDJPY=X", "USDCHF=X", "AUDUSD=X", "USDCAD=X", "NZDUSD=X",
    "EURGBP=X", "EURJPY=X", "EURCHF=X", "EURAUD=X", "EURCAD=X", "EURNZD=X",
    "GBPJPY=X", "GBPCHF=X", "GBPAUD=X", "GBPCAD=X", "GBPNZD=X",
    "AUDJPY=X", "AUDCHF=X", "AUDCAD=X", "AUDNZD=X",
    "CADJPY=X", "CADCHF=X", "CHFJPY=X",
    "NZDJPY=X", "NZDCHF=X", "NZDCAD=X"
]

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

def send_telegram(message):
    base = "https://api." + "telegram.org/" + "bot"
    url = f"{base}{TOKEN}/sendMessage"
    resp = requests.post(url, json={"chat_id": CHAT_ID, "text": message})
    print("Telegram status:", resp.status_code, resp.text)
    
    
    

def clean_df(df):
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna()

def get_4h_bias(df_1h):
    # Resample 1H candles into 4H candles
    df_4h = df_1h.resample("4h").agg({
        "Open": "first",
        "High": "max",
        "Low": "min",
        "Close": "last"
    }).dropna()

    if len(df_4h) < 30:
        return "NEUTRAL"

    # 4H 20-EMA + Swing Structure Check
    ema_20 = df_4h["Close"].ewm(span=20, adjust=False).mean().iloc[-2]
    last_close = df_4h["Close"].iloc[-2]

    recent_high = df_4h["High"].iloc[-12:-1].max()
    prior_high = df_4h["High"].iloc[-24:-12].max()
    recent_low = df_4h["Low"].iloc[-12:-1].min()
    prior_low = df_4h["Low"].iloc[-24:-12].min()

    # Bullish 4H: Higher Highs & Higher Lows + Price above 4H 20-EMA
    if last_close > ema_20 and recent_high > prior_high and recent_low >= prior_low:
        return "BULLISH"

    # Bearish 4H: Lower Highs & Lower Lows + Price below 4H 20-EMA
    if last_close < ema_20 and recent_low < prior_low and recent_high <= prior_high:
        return "BEARISH"

    return "NEUTRAL"

def analyze_pair(pair):
    # Fetch 30 days of 1H data (gives ~180 4H candles + 1H dealing range)
    df_1h = clean_df(yf.download(pair, period="30d", interval="1h", progress=False))
    df_15m = clean_df(yf.download(pair, period="5d", interval="15m", progress=False))

    if len(df_1h) < 120 or len(df_15m) < 40:
        return None, None, "NEUTRAL"

    # --- RULE 1: 4H MACRO TREND FILTER ---
    bias_4h = get_4h_bias(df_1h)

    # --- RULE 2: 1H DEALING RANGE & PREMIUM/DISCOUNT ---
    htf_window = df_1h.tail(50)
    htf_high = htf_window["High"].max()
    htf_low = htf_window["Low"].min()
    htf_range = htf_high - htf_low
    if htf_range == 0:
        return None, None, bias_4h

    equilibrium = (htf_high + htf_low) / 2
    current_price = df_15m.iloc[-2]["Close"]
    range_pct = ((current_price - htf_low) / htf_range) * 100

    in_discount = current_price < equilibrium
    in_premium = current_price > equilibrium

    # Calculate 15m ATR for Stop Loss buffer
    tr = pd.concat([
        df_15m["High"] - df_15m["Low"],
        (df_15m["High"] - df_15m["Close"].shift()).abs(),
        (df_15m["Low"] - df_15m["Close"].shift()).abs()
    ], axis=1).max(axis=1)
    atr = tr.tail(14).mean()

    closed_15m = df_15m.iloc[:-1]
    recent = closed_15m.tail(12).reset_index(drop=True)
    prior_swing_low = closed_15m.iloc[-35:-12]["Low"].min()
    prior_swing_high = closed_15m.iloc[-35:-12]["High"].max()

    c1, c2, c3 = recent.iloc[-3], recent.iloc[-2], recent.iloc[-1]
    decimals = 3 if "JPY" in pair else 5
    signal_msg = None

    # ==========================================
    # BULLISH SMC SETUP (4H Bullish + 1H Discount + 15m MSS)
    # ==========================================
    if bias_4h == "BULLISH" and in_discount:
        sweep_candles = recent[recent["Low"] < prior_swing_low]
        bull_sweep = not sweep_candles.empty and (sweep_candles["Close"] > prior_swing_low).any()
        local_high = recent.iloc[-8:-2]["High"].max()
        bull_mss = c3["Close"] > local_high
        bull_fvg = c1["High"] < c3["Low"]

        if bull_sweep and bull_mss and bull_fvg:
            entry = c3["Low"]
            sweep_low = recent["Low"].min()
            sl = sweep_low - (atr * 0.5)
            risk = entry - sl

            if risk > 0:
                tp_3_5 = entry + (risk * 3.5)
                if htf_high >= entry + (risk * 3.0):
                    signal_msg = (
                        f"🟢 *BUY SETUP (1:3.5 R:R)*\n"
                        f"• *4H Trend:* Bullish (HH/HL)\n"
                        f"• *Confluence:* 1H Discount ({range_pct:.0f}%) + 15m Sweep + MSS + FVG\n"
                        f"• *Entry (FVG):* `{entry:.{decimals}f}`\n"
                        f"• *Stop Loss:* `{sl:.{decimals}f}`\n"
                        f"• *Take Profit (1:3.5):* `{tp_3_5:.{decimals}f}`\n"
                        f"• *1H Target Liquidity:* `{htf_high:.{decimals}f}`"
                    )

    # ==========================================
    # BEARISH SMC SETUP (4H Bearish + 1H Premium + 15m MSS)
    # ==========================================
    if bias_4h == "BEARISH" and in_premium:
        sweep_candles = recent[recent["High"] > prior_swing_high]
        bear_sweep = not sweep_candles.empty and (sweep_candles["Close"] < prior_swing_high).any()
        local_low = recent.iloc[-8:-2]["Low"].min()
        bear_mss = c3["Close"] < local_low
        bear_fvg = c1["Low"] > c3["High"]

        if bear_sweep and bear_mss and bear_fvg:
            entry = c3["High"]
            sweep_high = recent["High"].max()
            sl = sweep_high + (atr * 0.5)
            risk = sl - entry

            if risk > 0:
                tp_3_5 = entry - (risk * 3.5)
                if htf_low <= entry - (risk * 3.0):
                    signal_msg = (
                        f"🔴 *SELL SETUP (1:3.5 R:R)*\n"
                        f"• *4H Trend:* Bearish (LH/LL)\n"
                        f"• *Confluence:* 1H Premium ({range_pct:.0f}%) + 15m Sweep + MSS + FVG\n"
                        f"• *Entry (FVG):* `{entry:.{decimals}f}`\n"
                        f"• *Stop Loss:* `{sl:.{decimals}f}`\n"
                        f"• *Take Profit (1:3.5):* `{tp_3_5:.{decimals}f}`\n"
                        f"• *1H Target Liquidity:* `{htf_low:.{decimals}f}`"
                    )

    return signal_msg, range_pct, bias_4h

def main():
    now_utc = datetime.now(timezone.utc)
    is_summary_time = (now_utc.hour == 19 and now_utc.minute < 15)

    bull_watchlist = []
    bear_watchlist = []
    scanned_count = 0
    setups_found = 0

    for pair in PAIRS:
        try:
            clean_name = pair.replace("=X", "")
            signal, range_pct, bias_4h = analyze_pair(pair)
            scanned_count += 1

            if range_pct is not None:
                if bias_4h == "BULLISH":
                    bull_watchlist.append((clean_name, range_pct))
                elif bias_4h == "BEARISH":
                    bear_watchlist.append((clean_name, range_pct))

            if signal:
                setups_found += 1
                send_telegram(f"🚨 *{clean_name} — 4H/1H/15M SMC ALERT*\n{signal}")

            time.sleep(1.5)
        except Exception as e:
            print(f"Error scanning {pair}: {e}")

    # Build & send the 8:00 PM WAT Daily Summary
    if is_summary_time:
        bull_watchlist.sort(key=lambda x: x[1])  # Lowest % = deepest discount
        bear_watchlist.sort(key=lambda x: x[1], reverse=True)  # Highest % = deepest premium

        top_bulls = [f"{p} ({pct:.0f}%)" for p, pct in bull_watchlist[:4]] or ["None aligned"]
        top_bears = [f"{p} ({pct:.0f}%)" for p, pct in bear_watchlist[:4]] or ["None aligned"]

        summary_msg = (
            f"📊 *DAILY SMC SCANNER SUMMARY (8:00 PM WAT)*\n"
            f"✅ *Status:* Healthy ({scanned_count}/28 pairs scanned)\n"
            f"🎯 *Setups Triggered This Run:* {setups_found}\n\n"
            f"🟢 *4H Bullish + Deepest 1H Discount (Buy Watch):*\n"
            f"• {', '.join(top_bulls)}\n\n"
            f"🔴 *4H Bearish + Deepest 1H Premium (Sell Watch):*\n"
            f"• {', '.join(top_bears)}"
        )
        send_telegram(summary_msg)

if __name__ == "__main__":
    main()
