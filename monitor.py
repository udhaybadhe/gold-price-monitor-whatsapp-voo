import os
import json
import requests
import yfinance as yf
import pandas_market_calendars as mcal

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal
from pathlib import Path


# Configuration
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

TIMEZONE = ZoneInfo("America/Toronto")
STATE_FILE = Path(__file__).with_name("state.json")

GOLD_SYMBOL_1 = "MNT.TO"
GOLD_SYMBOL_2 = "ZGLD.TO"
VOO_SYMBOL = "VOO"


# Telegram notification
def send_telegram(message):
    url = (
        f"https://api.telegram.org/"
        f"bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    )

    try:
        response = requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message
            },
            timeout=20
        )
    except requests.RequestException:
        raise RuntimeError(
            "Telegram connection failed"
        ) from None

    if not response.ok:
        raise RuntimeError(
            f"Telegram HTTP {response.status_code}: "
            f"{response.text}"
        )

    if not response.json().get("ok"):
        raise RuntimeError("Telegram delivery failed")

    print("Telegram notification sent successfully")


# Load saved state
def load_state():
    if STATE_FILE.exists():
        with open(STATE_FILE, "r") as file:
            return json.load(file)

    return {
        "mnt_above": False,
        "voo_last_sent": ""
    }


# Save state
def save_state(state):
    with open(STATE_FILE, "w") as file:
        json.dump(state, file, indent=4)


# Market hours
def market_open(now):
    return (
            now.weekday() < 5
            and (9, 30) <= (now.hour, now.minute)
            <= (17, 0)
    )


# Holiday check ("TSX" or "NYSE")
def trading_day(exchange, now):
    day = now.date().isoformat()
    calendar = mcal.get_calendar(exchange)
    return not calendar.schedule(start_date=day, end_date=day).empty


# Fetch latest price
def get_price(symbol):
    ticker = yf.Ticker(symbol)

    data = ticker.history(
        period="1d",
        interval="1m",
        auto_adjust=False
    ).dropna(subset=["Close"])

    if data.empty:
        raise ValueError(f"No price data for {symbol}")

    timestamp = data.index[-1]
    now = datetime.now(TIMEZONE)

    if now - timestamp > timedelta(minutes=30):
        raise ValueError(
            f"Stale price for {symbol}: {timestamp}"
        )

    price = Decimal(str(data["Close"].iloc[-1]))
    price = price.quantize(Decimal("0.01"))

    print(f"{symbol}: ${price} at {timestamp}")

    return price, timestamp


# Gold crossover monitor
def gold(state, now):
    try:
        mnt, mnt_time = get_price(GOLD_SYMBOL_1)
        zgld, zgld_time = get_price(GOLD_SYMBOL_2)
    except ValueError as exc:
        print(f"Gold monitor skipped: {exc}")
        return

    if abs(mnt_time - zgld_time) > timedelta(minutes=5):
        print("Gold quotes not synchronized. Skipping.")
        return

    difference = mnt - zgld
    is_above = difference >= Decimal("0.01")

    print(f"MNT: ${mnt}")
    print(f"ZGLD: ${zgld}")
    print(f"Difference: ${difference}")

    previous = state.get("mnt_above", False)

    if is_above and not previous:
        message = (
            "🚨 GOLD PRICE ALERT\n\n"
            "MNT overtakes ZGLD!\n\n"
            f"MNT: ${mnt:.2f} CAD\n"
            f"ZGLD: ${zgld:.2f} CAD\n"
            f"Difference: +${difference:.2f}\n\n"
            f"Checked: {now:%Y-%m-%d %I:%M %p} ET"
        )

        send_telegram(message)

    elif is_above:
        print("MNT remains above ZGLD. No duplicate alert.")

    else:
        print("MNT is below or equal to ZGLD.")

    state["mnt_above"] = is_above
    save_state(state)


# Daily VOO monitor
def voo(state, now):
    today = now.strftime("%Y-%m-%d")

    # Send once per trading day after 10 AM
    if now.hour < 10:
        print("VOO update not due yet.")
        return

    if state.get("voo_last_sent") == today:
        print("VOO notification already sent today.")
        return

    price, timestamp = get_price(VOO_SYMBOL)

    history = yf.Ticker(VOO_SYMBOL).history(
        period="10d",
        interval="1d",
        auto_adjust=False
    ).dropna(subset=["Close"])

    # Exclude today's incomplete daily candle
    previous_days = history[
        history.index.date < now.date()
        ]

    if previous_days.empty:
        raise ValueError("VOO previous close unavailable")

    previous_close = Decimal(
        str(previous_days["Close"].iloc[-1])
    )

    change = price - previous_close
    percentage = change / previous_close * 100

    trend = "📈" if change >= 0 else "📉"

    message = (
        f"{trend} VOO DAILY UPDATE\n\n"
        "Vanguard S&P 500 ETF\n\n"
        f"Current price: ${price:.2f} USD\n"
        f"Previous close: ${previous_close:.2f} USD\n"
        f"Change: {change:+.2f} USD\n"
        f"Change %: {percentage:+.2f}%\n\n"
        f"Checked: {now:%Y-%m-%d %I:%M %p} ET"
    )

    send_telegram(message)

    state["voo_last_sent"] = today
    save_state(state)

def voo_close(state, now):

    today = now.date().isoformat()

    # Run only after 4:30 PM Toronto time
    if (now.hour, now.minute) < (16, 30):
        return

    if state.get("voo_close_date") == today:
        print("VOO closing notification already sent")
        return

    data = yf.Ticker("VOO").history(
        period="5d",
        interval="1d",
        auto_adjust=False
    )

    data = data.dropna(subset=["Close"])

    if len(data) < 2:
        print("VOO closing data unavailable")
        return

    if data.index[-1].date() != now.date():
        print("No VOO trading session today")
        return

    close = float(data["Close"].iloc[-1])
    previous = float(data["Close"].iloc[-2])

    change = ((close - previous) / previous) * 100

    emoji = "🟢" if change >= 0 else "🔴"

    message = (
        f"🔔 VOO Market Closing Update\n\n"
        f"Date: {today}\n"
        f"Closing Price: ${close:.2f} USD\n"
        f"Previous Close: ${previous:.2f} USD\n"
        f"Daily Change: {change:+.2f}% {emoji}"
    )

    send_telegram(message)

    state["voo_close_date"] = today
    save_state(state)


# Health message at 10:00, 12:30 and 3:00 Toronto time
HEALTH_TIMES = ((10, 0), (12, 30), (15, 0))


def health(state, now, errors):
    today = now.date().isoformat()
    due = [f"{today} {h:02}:{m:02}" for h, m in HEALTH_TIMES
           if (now.hour, now.minute) >= (h, m)]

    # One message for the latest due time, never repeated
    if not due or state.get("health_last_sent", "") >= due[-1]:
        return

    if errors:
        status = f"⚠️ Monitor running, but failed: {', '.join(errors)}"
    else:
        status = "✅ Monitor is healthy"

    send_telegram(f"{status}\nChecked: {now:%Y-%m-%d %I:%M %p} ET")

    state["health_last_sent"] = due[-1]
    save_state(state)


# Main execution
def main():
    now = datetime.now(TIMEZONE)

    # Optional manual Telegram test
    if os.getenv("TEST_MODE", "false").lower() == "true":
        send_telegram(
            "✅ Gold and VOO Price Monitor is working!"
        )
        return

    if not market_open(now):
        print("Market closed. Skipping monitoring.")
        return

    state = load_state()
    errors = []

    # Execute both monitors independently
    for monitor, exchange in (
        (gold, "TSX"),
        (voo, "NYSE"),
        (voo_close, "NYSE"),
    ):
        try:
            if not trading_day(exchange, now):
                print(f"{monitor.__name__} skipped: {exchange} holiday")
                continue

            monitor(state, now)

        except Exception as exc:
            print(
                f"{monitor.__name__} failed: "
                f"{type(exc).__name__}"
            )

            if isinstance(exc, requests.HTTPError):
                if exc.response is not None:
                    print(
                        f"HTTP status: "
                        f"{exc.response.status_code}"
                    )
            elif isinstance(exc, (ValueError, RuntimeError)):
                print(str(exc))

            errors.append(monitor.__name__)

    try:
        health(state, now, errors)
    except RuntimeError as exc:
        print(f"health failed: {exc}")
        errors.append("health")

    if errors:
        print(f"Failed monitors: {errors}")
        raise SystemExit(1)

    print("All monitoring completed successfully.")


if __name__ == "__main__":
    main()
