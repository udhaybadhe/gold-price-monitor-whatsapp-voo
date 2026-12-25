
import os
import json
import requests
import yfinance as yf
import pandas_market_calendars as mcal

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal
from pathlib import Path


# =====================================
# CONFIGURATION
# =====================================

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

TIMEZONE = ZoneInfo("America/Toronto")
STATE_FILE = Path(__file__).with_name("state.json")

GOLD_SYMBOL_1 = "MNT.TO"
GOLD_SYMBOL_2 = "ZGLD.TO"
VFV_SYMBOL = "VFV.TO"

REPORT_TIMES = ((10, 0), (12, 30))

MAX_PRICE_AGE = 90
MAX_TIME_DIFFERENCE = 90


# =====================================
# TELEGRAM
# =====================================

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
                "text": message,
                "parse_mode": "HTML"
            },
            timeout=20
        )

    except requests.RequestException:
        raise RuntimeError(
            "Telegram connection failed"
        ) from None

    if not response.ok:
        raise RuntimeError(
            f"Telegram HTTP {response.status_code}"
        )

    if not response.json().get("ok"):
        raise RuntimeError("Telegram delivery failed")

    print("Telegram notification sent successfully")


# =====================================
# STATE MANAGEMENT
# =====================================

def load_state():

    if STATE_FILE.exists():
        with open(STATE_FILE, "r") as file:
            return json.load(file)

    return {
        "mnt_above": False,
        "gold_alert_last_sent": "",
        "vfv_report_last_sent": "",
        "vfv_last_announced_peak": 0
    }


def save_state(state):

    temporary = STATE_FILE.with_suffix(".tmp")

    with open(temporary, "w") as file:
        json.dump(state, file, indent=4)

    temporary.replace(STATE_FILE)


# =====================================
# MARKET HOURS AND HOLIDAYS
# =====================================

def market_session(now):

    today = now.date().isoformat()

    calendar = mcal.get_calendar("TSX")

    return calendar.schedule(
        start_date=today,
        end_date=today
    )


def market_open(now):

    return (
        now.weekday() < 5
        and (9, 30) <= (now.hour, now.minute)
        <= (17, 0)
    )


# =====================================
# GET LIVE PRICE
# =====================================

def get_price(symbol):

    data = yf.Ticker(symbol).history(
        period="1d",
        interval="1m",
        auto_adjust=False
    ).dropna(subset=["Close"])

    if data.empty:
        raise ValueError(f"No price data for {symbol}")

    timestamp = data.index[-1].tz_convert(
        "America/Toronto"
    )

    now = datetime.now(TIMEZONE)

    price = Decimal(
        str(data["Close"].iloc[-1])
    ).quantize(Decimal("0.01"))

    print(f"{symbol}: ${price} at {timestamp}")

    if timestamp.date() != now.date():
        raise ValueError(
            f"No current trading day data for {symbol}"
        )

    if now - timestamp > timedelta(minutes=MAX_PRICE_AGE):
        raise ValueError(
            f"Stale price for {symbol}"
        )

    if timestamp > now + timedelta(minutes=1):
        raise ValueError(
            f"Invalid quote timestamp for {symbol}"
        )

    if not price.is_finite() or price <= 0:
        raise ValueError(f"Invalid price for {symbol}")

    return price, timestamp


# =====================================
# GET PRICE FOR DAILY REPORT
# Supports early market closures
# =====================================

def report_price(symbol, now, session):

    market_close = session.iloc[0]["market_close"]

    if now >= market_close:

        data = yf.Ticker(symbol).history(
            period="5d",
            interval="1d",
            auto_adjust=False
        ).dropna(subset=["Close"])

        if data.empty:
            raise ValueError("Closing data unavailable")

        if data.index[-1].date() != now.date():
            raise ValueError("Today's close unavailable")

        price = Decimal(
            str(data["Close"].iloc[-1])
        ).quantize(Decimal("0.01"))

        if not price.is_finite() or price <= 0:
            raise ValueError("Invalid closing price")

        return price, "Session close"

    price, timestamp = get_price(symbol)

    return price, timestamp.strftime("%I:%M %p ET")


# =====================================
# GOLD CROSSOVER MONITOR
# =====================================

def gold(state, now, session):

    print("\nChecking MNT vs ZGLD...")

    market_open_time = session.iloc[0]["market_open"]
    market_close_time = session.iloc[0]["market_close"]

    if not market_open_time <= now < market_close_time:
        print("TSX session closed")
        return "Market closed"

    try:
        mnt, mnt_time = get_price(GOLD_SYMBOL_1)
        zgld, zgld_time = get_price(GOLD_SYMBOL_2)

    except ValueError as exc:
        print(f"Gold monitor skipped: {exc}")
        return "Skipped - stale or unavailable quotes"

    if abs(mnt_time - zgld_time) > timedelta(
        minutes=MAX_TIME_DIFFERENCE
    ):
        print("Gold quotes not synchronized.")
        return "Skipped - unsynchronized quotes"

    difference = mnt - zgld

    is_above = difference >= Decimal("0.01")

    today = now.date().isoformat()

    last_sent = state.get("gold_alert_last_sent", "")

    print(f"MNT: ${mnt:.2f}")
    print(f"ZGLD: ${zgld:.2f}")
    print(f"Difference: ${difference:+.2f}")

    if is_above and last_sent != today:

        message = (
            "🚨🚨🚨 ALERT! ALERT! ALERT!\n\n"
            "MNT IS ABOVE ZGLD!\n\n"
            f"MNT: <b>${mnt:.2f}</b> CAD\n"
            f"ZGLD: <b>${zgld:.2f}</b> CAD\n"
            f"Difference: <b>+${difference:.2f}</b> CAD\n\n"
            f"Checked: {now:%Y-%m-%d %I:%M %p} ET"
        )

        send_telegram(message)

        state["gold_alert_last_sent"] = today

    elif is_above:

        print("MNT remains above ZGLD.")
        print("Daily alert already sent.")

    else:

        print("MNT below or equal to ZGLD.")

    state["mnt_above"] = is_above

    save_state(state)

    return "Operational"


# =====================================
# VFV HEALTH METER
# =====================================

def health_meter(drawdown):

    if drawdown >= 15:
        return "🔴🔴🔴🔴", "MAJOR DECLINE"

    elif drawdown >= 10:
        return "🔴🔴🟢🟢", "SIGNIFICANT DECLINE"

    elif drawdown >= 5:
        return "🔴🟢🟢🟢", "MILD DECLINE"

    return "🟢🟢🟢🟢", "NORMAL"


# =====================================
# VFV DRAWDOWN AND ALL-TIME HIGH
# =====================================

def vfv_health(state, now, session):

    history = yf.Ticker(VFV_SYMBOL).history(
        period="max",
        interval="1d",
        auto_adjust=False
    ).dropna(subset=["High", "Close"])

    if history.empty:
        raise ValueError("VFV historical data unavailable")

    previous_days = history[
        history.index.date < now.date()
    ]

    if previous_days.empty:
        raise ValueError("VFV previous peak unavailable")

    previous_peak = float(
        previous_days["High"].max()
    )

    price, quote_label = report_price(
        VFV_SYMBOL, now, session
    )

    current = float(price)

    peak = max(
        float(history["High"].max()),
        current
    )

    if peak <= 0 or previous_peak <= 0:
        raise ValueError("Invalid VFV peak")

    drawdown = max(
        0.0,
        (peak - current) / peak * 100
    )

    meter, status = health_meter(drawdown)

    last_announced_peak = float(
        state.get("vfv_last_announced_peak", 0)
    )

    new_peak = (
        round(peak, 2) > round(previous_peak, 2)
        and round(peak, 2) > round(last_announced_peak, 2)
    )

    lines = [
        "📊 <b>VFV HEALTH CHECK</b>",
        ""
    ]

    if new_peak:
        lines.extend([
            "🎉🎉 CONGRATULATIONS!",
            "VFV reached a new all-time high!",
            ""
        ])

    lines.extend([
        f"Down from peak: <b>{drawdown:.2f}%</b>",
        "",
        meter,
        f"Status: {status}",
        f"Data: {quote_label}"
    ])

    return (
        "\n".join(lines),
        peak if new_peak else None
    )


# =====================================
# AFTERNOON GOLD PRICE SUMMARY
# =====================================

def gold_price_summary(now, session):

    lines = [
        "",
        "🥇 <b>GOLD ETF PRICES</b>"
    ]

    for symbol in (GOLD_SYMBOL_1, GOLD_SYMBOL_2):

        try:

            price, quote_label = report_price(
                symbol, now, session
            )

            lines.append(
                f"{symbol}: <b>${price:.2f}</b> CAD"
                f" ({quote_label})"
            )

        except Exception:

            lines.append(
                f"{symbol}: Price unavailable"
            )

    return "\n".join(lines)


# =====================================
# DAILY TELEGRAM REPORT
# 10 AM AND 12:30 PM
# =====================================

def report(state, now, session, gold_status):

    today = now.date().isoformat()

    due = [
        (hour, minute)
        for hour, minute in REPORT_TIMES
        if (now.hour, now.minute) >= (hour, minute)
    ]

    if not due:
        print("Report not due yet.")
        return

    hour, minute = due[-1]

    slot = f"{today} {hour:02}:{minute:02}"

    if state.get("vfv_report_last_sent", "") >= slot:

        print("Report already sent.")
        return

    new_peak = None

    try:

        message, new_peak = vfv_health(
            state, now, session
        )

    except Exception as exc:

        print(f"VFV health check failed: {type(exc).__name__}")

        if state.get("vfv_fail_alert_sent") != slot:

            message = (
                "⚠️ <b>VFV HEALTH CHECK</b>\n\n"
                "VFV data unavailable.\n"
                "Drawdown could not be verified.\n"
                "Will retry on the next run."
            )

            if hour == 12:
                message += "\n" + gold_price_summary(
                    now, session
                )

            message += (
                f"\n\nGold monitor: {gold_status}"
                f"\nChecked: {now:%Y-%m-%d %I:%M %p} ET"
            )

            send_telegram(message)

            state["vfv_fail_alert_sent"] = slot
            save_state(state)

        return

    # Gold prices only at 12:30 PM
    if hour == 12:

        message += "\n" + gold_price_summary(
            now, session
        )

    message += (
        f"\n\nGold monitor: {gold_status}"
        f"\nChecked: {now:%Y-%m-%d %I:%M %p} ET"
    )

    send_telegram(message)

    if new_peak is not None:

        state["vfv_last_announced_peak"] = new_peak

    state["vfv_report_last_sent"] = slot

    save_state(state)


# =====================================
# MAIN EXECUTION
# =====================================

def main():

    now = datetime.now(TIMEZONE)

    print(f"Monitor started: {now}")

    # Manual Telegram testing
    if os.getenv("TEST_MODE", "false").lower() == "true":

        send_telegram(
            "🥇 Gold &amp; 📊 VFV Monitor\n\n"
            "✅ Running successfully!"
        )

        return

    if not market_open(now):

        print("Outside monitoring hours.")
        return

    session = market_session(now)

    if session.empty:

        state = load_state()
        today = now.date().isoformat()

        if (
            (now.hour, now.minute) >= (10, 0)
            and state.get("holiday_alert_last_sent", "") != today
        ):

            send_telegram(
                "🏖️ TSX MARKET HOLIDAY\n\n"
                "Canadian stock market is closed today.\n\n"
                "✅ Monitor is running successfully.\n"
                "⏸️ Gold monitoring paused.\n"
                "⏸️ VFV health reports paused.\n\n"
                f"Checked: {now:%Y-%m-%d %I:%M %p} ET"
            )

            state["holiday_alert_last_sent"] = today
            save_state(state)

        print("TSX holiday. Monitoring skipped.")
        return

    state = load_state()

    errors = []

    # Gold crossover runs every 30 minutes
    try:

        gold_status = gold(state, now, session)

    except Exception as exc:

        gold_status = "Failed - check GitHub logs"

        print(f"Gold monitor failed: {type(exc).__name__}")

        errors.append("gold")

    # VFV reports at 10 AM and 12:30 PM
    try:

        report(
            state,
            now,
            session,
            gold_status
        )

    except Exception as exc:

        print(f"Report failed: {type(exc).__name__}")

        errors.append("report")

    if errors:

        print(f"Failed monitors: {errors}")

        raise SystemExit(1)

    print("Monitoring cycle completed successfully.")


if __name__ == "__main__":

    main()
