
import os
import json
import re
import requests
import yfinance as yf
import pandas_market_calendars as mcal

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal
from pathlib import Path
from html.parser import HTMLParser
from html import escape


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

MNT_NAV_URL = "https://www.reserves.mint.ca/tsx_gold/investors/net-asset-value/"
NAV_REPORT_TIME = (12, 0)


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
        "vfv_last_announced_peak": 0,
        "mnt_premium_alert_last_sent": "",
        "mnt_discount_alert_last_sent": "",
        "mnt_nav_report_last_sent": "",
        "mnt_nav_fail_alert_last_sent": ""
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
# MNT DAILY NAV PREMIUM / DISCOUNT
# =====================================

class MintTableParser(HTMLParser):
    """Read the Mint's tables and date note without extra dependencies."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.stack = []
        self.text_parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if tag == "table":
            table = {"rows": [], "row": None, "cell": None}
            self.tables.append(table["rows"])
            self.stack.append(table)
        elif self.stack:
            table = self.stack[-1]
            if tag == "tr":
                table["row"] = []
            elif tag in ("td", "th") and table["row"] is not None:
                table["cell"] = []
            elif tag == "br" and table["cell"] is not None:
                table["cell"].append(" ")

    def handle_data(self, data):
        if self.hidden:
            return
        self.text_parts.append(data)
        if self.stack and self.stack[-1]["cell"] is not None:
            self.stack[-1]["cell"].append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        if not self.stack:
            return
        table = self.stack[-1]
        if tag in ("td", "th") and table["cell"] is not None:
            cell = " ".join("".join(table["cell"]).split())
            table["row"].append(cell)
            table["cell"] = None
        elif tag == "tr" and table["row"] is not None:
            table["rows"].append(table["row"])
            table["row"] = None
        elif tag == "table":
            self.stack.pop()


def extract_daily_nav(html):
    """Calculate CAD NAV per ETR from the Mint's daily official figures."""

    parser = MintTableParser()
    parser.feed(html)

    total_cad = None
    units = None

    for table in parser.tables:
        rows = {
            row[0].strip().rstrip(":").casefold(): " ".join(row[1:])
            for row in table if len(row) >= 2
        }
        if "program net asset value" not in rows or "etrs outstanding" not in rows:
            continue

        cad_match = re.search(
            r"\$?\s*([\d,]+(?:\.\d+)?)\s*(?:CAD|CDN)\b",
            rows["program net asset value"],
            flags=re.I
        )
        units_match = re.fullmatch(
            r"\s*([\d,]+(?:\.\d+)?)\s*", rows["etrs outstanding"]
        )
        if cad_match is None or units_match is None:
            raise ValueError("Mint CAD NAV or ETR count unavailable")

        total_cad = Decimal(cad_match.group(1).replace(",", ""))
        units = Decimal(units_match.group(1).replace(",", ""))
        break

    if total_cad is None or units is None or total_cad <= 0 or units <= 0:
        raise ValueError("Mint daily NAV table unavailable or invalid")

    # The Mint publishes the date beside the daily calculation note.
    # Do not guess an NAV date from the HTTP request timestamp.
    page_text = " ".join(" ".join(parser.text_parts).split())
    date_matches = re.findall(
        r"4\s*:\s*30\s*p\s*\.?\s*m\s*\.?\s*"
        r"\(\s*Toronto time\s*\)\s*as of\s*"
        r"(\d{1,2}/\d{1,2}/\d{4})",
        page_text,
        flags=re.I
    )

    if not date_matches:
        raise ValueError("Mint NAV publication date unavailable")

    dates = {datetime.strptime(value, "%m/%d/%Y").date() for value in date_matches}
    if len(dates) != 1:
        raise ValueError("Conflicting Mint NAV publication dates")

    return total_cad / units, dates.pop()


def fetch_daily_nav():
    try:
        response = requests.get(
            MNT_NAV_URL,
            headers={"Accept": "text/html", "Cache-Control": "no-cache"},
            timeout=20
        )
        response.raise_for_status()

    except requests.RequestException:
        raise ValueError("Mint NAV website unavailable") from None

    return extract_daily_nav(response.text)


def previous_trading_date(now):
    """Use the TSX calendar rather than assuming yesterday was a trading day."""

    calendar = mcal.get_calendar("TSX")
    history = calendar.schedule(
        start_date=(now.date() - timedelta(days=30)).isoformat(),
        end_date=(now.date() - timedelta(days=1)).isoformat()
    )

    if history.empty:
        raise ValueError("Previous TSX trading date unavailable")

    return history.index[-1].date()


def calculate_nav_difference(price, nav):
    if not price.is_finite() or not nav.is_finite() or price <= 0 or nav <= 0:
        raise ValueError("Invalid MNT price or daily NAV")
    return (price - nav) / nav * Decimal("100")


def get_mnt_nav(now, session):
    # During the session, the latest official daily NAV is normally from
    # the previous trading day (the Mint calculates it after the close).
    nav, nav_date = fetch_daily_nav()

    if nav_date != previous_trading_date(now):
        raise ValueError("Mint NAV is not from the latest completed trading day")

    # Reuse existing Yahoo Finance 90-minute freshness validation.
    price, quote_time = get_price(GOLD_SYMBOL_1)
    if quote_time.date() != now.date():
        raise ValueError("MNT quote is from another trading day")

    if now - quote_time > timedelta(minutes=MAX_PRICE_AGE):
        raise ValueError("MNT quote is older than the freshness limit")

    if quote_time > now + timedelta(minutes=1):
        raise ValueError("MNT quote timestamp is invalid")

    if not session.iloc[0]["market_open"] <= quote_time <= session.iloc[0]["market_close"]:
        raise ValueError("MNT quote is outside the trading session")

    premium = calculate_nav_difference(price, nav)

    return premium, price, nav, nav_date, quote_time


def mnt_nav(state, now, session):
    print("Checking MNT price against published daily NAV...")

    market_open_time = session.iloc[0]["market_open"]
    market_close_time = session.iloc[0]["market_close"]

    if not market_open_time <= now < market_close_time:
        print("MNT NAV monitor: TSX session closed.")
        return

    today = now.date().isoformat()
    premium_key = "mnt_premium_alert_last_sent"
    discount_key = "mnt_discount_alert_last_sent"
    noon_key = "mnt_nav_report_last_sent"
    failure_key = "mnt_nav_fail_alert_last_sent"

    noon_due = (
            (now.hour, now.minute) >= NAV_REPORT_TIME
            and state.get(noon_key, "") != today
    )

    # Do not suppress the scheduled noon report even when both
    # threshold alerts were already sent earlier in the session.
    if (
            not noon_due
            and state.get(premium_key) == today
            and state.get(discount_key) == today
    ):
        print("Both MNT NAV threshold alerts already sent today.")
        return

    try:
        premium, price, nav, nav_date, quote_time = get_mnt_nav(now, session)

    except ValueError as exc:
        print(f"MNT NAV monitor skipped: {exc}")

        if noon_due and state.get(failure_key, "") != today:
            send_telegram(
                "⚠️ <b>MNT NAV CHECK</b>\n\n"
                "Daily 12:00 PM NAV report\n"
                "MNT price or published NAV unavailable.\n"
                f"Reason: {escape(str(exc))}\n"
                "Will retry on the next run.\n\n"
                f"Checked: {now:%Y-%m-%d %I:%M %p} ET"
            )
            state[failure_key] = today
            save_state(state)

        return

    key = None

    if premium > Decimal("3"):
        label = "Premium"
        if state.get(premium_key) != today:
            key = premium_key
    elif premium < Decimal("-2"):
        label = "Discount"
        if state.get(discount_key) != today:
            key = discount_key
    else:
        label = "Premium" if premium >= 0 else "Discount"

    if not noon_due and key is None:
        print("MNT NAV within range or daily threshold alert already sent.")
        return

    if key == premium_key:
        heading = "🚨 <b>MNT NAV PREMIUM ALERT</b>"
    elif key == discount_key:
        heading = "🟢 <b>MNT NAV DISCOUNT ALERT</b>"
    else:
        heading = "📊 <b>MNT NAV CHECK</b>"

    message = heading + "\n\n"

    if noon_due:
        message += "Daily 12:00 PM NAV report\n\n"

    message += (
        f"MNT Price: <b>${price:.2f}</b> CAD\n"
        f"NAV per ETR: <b>${nav:.2f}</b> CAD\n"
        f"{label}: <b>{premium:+.2f}%</b>\n\n"
        f"NAV date: {nav_date:%Y-%m-%d}\n"
        f"MNT quote: {quote_time:%I:%M %p} ET\n"
        "Comparison to published daily NAV (not iNAV).\n"
        "Sources: Royal Canadian Mint / Yahoo Finance\n"
        f"Checked: {now:%Y-%m-%d %I:%M %p} ET"
    )

    send_telegram(message)

    # A new threshold and the noon report share one message if both
    # are due on the same scheduled run.
    if key is not None:
        state[key] = today
    if noon_due:
        state[noon_key] = today

    save_state(state)
    print("MNT NAV notification sent successfully.")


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

    # MNT NAV monitoring runs independently every scheduled execution
    try:

        mnt_nav(state, now, session)

    except Exception as exc:

        print(f"MNT NAV monitor failed: {type(exc).__name__}")

        errors.append("mnt_nav")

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
