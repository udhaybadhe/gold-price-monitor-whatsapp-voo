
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
NAV_MAX_AGE = 90

# False: skip if no timestamp can be verified.
# True: allow available Mint values with a clearly marked unverified age.
NAV_ALLOW_UNVERIFIED_AGE = False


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
        "mnt_discount_alert_last_sent": ""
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
# MNT NAV PREMIUM / DISCOUNT MONITOR
# =====================================

class MintTableParser(HTMLParser):
    """Read HTML table cells without adding a Python dependency."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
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
        if self.stack and self.stack[-1]["cell"] is not None:
            self.stack[-1]["cell"].append(data)

    def handle_endtag(self, tag):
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


def mint_number(value):
    """Parse the Mint's displayed CAD price or signed percentage."""

    value = value.strip().replace("−", "-")

    if value.startswith("(") and value.endswith(")"):
        value = "-" + value[1:-1]

    value = re.sub(r"[\s,$%]", "", value)

    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
        raise ValueError("Mint numeric data unavailable")

    number = Decimal(value)

    if not number.is_finite():
        raise ValueError("Invalid Mint numeric data")

    return number


def mint_timestamp(value):
    """Parse a full date AND time; never assume a time-only quote is today."""

    value = " ".join(value.strip().split())

    value = re.sub(
        r"^(?:as of|updated(?: at)?|last trade(?: at)?)\s*:?\s*",
        "",
        value,
        flags=re.I
    )

    if not re.search(r"\d{1,2}:\d{2}", value):
        return None

    # The Mint's CAD security data refers to the Toronto market.
    value = re.sub(r"\s+(?:ET|EST|EDT|Toronto time)$", "", value, flags=re.I)

    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))

        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=TIMEZONE)

        return timestamp.astimezone(TIMEZONE)

    except ValueError:
        pass

    for date_format in (
        "%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d",
        "%m-%d-%Y", "%b %d, %Y", "%B %d, %Y",
        "%d %b %Y", "%d %B %Y"
    ):
        for separator in (" ", ", ", " at "):
            for time_format in (
                "%I:%M:%S %p", "%I:%M %p", "%H:%M:%S", "%H:%M"
            ):
                try:
                    timestamp = datetime.strptime(
                        value,
                        date_format + separator + time_format
                    )
                    return timestamp.replace(tzinfo=TIMEZONE)

                except ValueError:
                    continue

    return None


def extract_mnt_nav(html):
    """Extract only the MNT CAD column, never MNT.U or daily closing NAV."""

    parser = MintTableParser()
    parser.feed(html)

    nav_table = None
    mnt_col = None

    for table in parser.tables:
        for row in table:
            for index, cell in enumerate(row):
                if re.fullmatch(
                    r"MNT\s*\(\s*\$?\s*(?:CDN|CAD)\s*\)",
                    cell,
                    flags=re.I
                ):
                    if any(
                        r and r[0].strip().casefold() == "premium/discount to inav"
                        for r in table
                    ):
                        nav_table = table
                        mnt_col = index
                        break
            if nav_table is not None:
                break
        if nav_table is not None:
            break

    if nav_table is None:
        raise ValueError("MNT CAD intraday NAV table not found")

    values = {
        row[0].strip().rstrip(":").casefold(): row[mnt_col]
        for row in nav_table
        if len(row) > mnt_col and row[0].strip()
    }

    premium = mint_number(values.get("premium/discount to inav", ""))
    price = mint_number(values.get("last traded price", ""))

    if price <= 0 or premium <= Decimal("-100"):
        raise ValueError("Invalid MNT intraday values")

    # Prefer an explicitly published intraday NAV timestamp.
    for key in (
        "inav timestamp", "inav as of", "inav last updated",
        "timestamp", "as of", "last updated", "data as of"
    ):
        timestamp = mint_timestamp(values.get(key, ""))
        if timestamp is not None:
            return premium, timestamp, "iNAV data"

    # If the iNAV table has no timestamp, use a verified MNT trade
    # timestamp as a freshness proxy (not as the exact iNAV timestamp).
    for key in ("last trade", "last trade time", "last traded time"):
        timestamp = mint_timestamp(values.get(key, ""))
        if timestamp is not None:
            return premium, timestamp, "MNT last trade"

    # The Mint lists MNT first, followed by MNT.U, in its Pricing
    # section. Only use the first pricing table, and require its price
    # to match the MNT CAD intraday price. Never use the USD table.
    for table in parser.tables:
        details = {
            row[0].strip().rstrip(":").casefold(): row[1]
            for row in table
            if len(row) == 2
        }

        if "price" not in details or "last trade" not in details:
            continue

        try:
            if mint_number(details["price"]) == price:
                timestamp = mint_timestamp(details["last trade"])

                if timestamp is not None:
                    return premium, timestamp, "MNT last trade"

        except ValueError:
            pass

        break

    return premium, None, None


def get_mnt_nav(now, session):

    try:
        response = requests.get(
            MNT_NAV_URL,
            headers={
                "Accept": "text/html",
                "Cache-Control": "no-cache"
            },
            timeout=20
        )
        response.raise_for_status()

    except requests.RequestException:
        raise ValueError("Mint NAV website unavailable") from None

    premium, timestamp, timestamp_label = extract_mnt_nav(response.text)

    if timestamp is None:
        if not NAV_ALLOW_UNVERIFIED_AGE:
            raise ValueError("Mint NAV timestamp unavailable")
        return premium, None, None

    if timestamp.date() != now.date():
        raise ValueError("Mint NAV quote is from another day")

    if now - timestamp > timedelta(minutes=NAV_MAX_AGE):
        raise ValueError(f"Mint NAV quote is older than {NAV_MAX_AGE} minutes")

    if timestamp > now + timedelta(minutes=1):
        raise ValueError("Invalid Mint NAV timestamp")

    if not (
        session.iloc[0]["market_open"]
        <= timestamp
        <= session.iloc[0]["market_close"]
    ):
        raise ValueError("Mint NAV quote is outside the trading session")

    return premium, timestamp, timestamp_label


def mnt_nav(state, now, session):

    print("Checking MNT NAV premium / discount...")

    market_open_time = session.iloc[0]["market_open"]
    market_close_time = session.iloc[0]["market_close"]

    if not market_open_time <= now < market_close_time:
        print("MNT NAV monitor: TSX session closed.")
        return

    today = now.date().isoformat()

    premium_key = "mnt_premium_alert_last_sent"
    discount_key = "mnt_discount_alert_last_sent"

    if (
        state.get(premium_key) == today
        and state.get(discount_key) == today
    ):
        print("Both MNT NAV alerts already sent today.")
        return

    try:
        premium, timestamp, timestamp_label = get_mnt_nav(now, session)

    except ValueError as exc:
        print(f"MNT NAV monitor skipped: {exc}")
        return

    if premium > Decimal("3"):
        key = premium_key
        heading = "🚨 <b>MNT NAV PREMIUM ALERT</b>"
        description = "MNT is trading above NAV!"
        label = "Premium"

    elif premium < Decimal("-2"):
        key = discount_key
        heading = "🟢 <b>MNT NAV DISCOUNT ALERT</b>"
        description = "MNT is trading below NAV!"
        label = "Discount"

    else:
        print("MNT NAV premium/discount within thresholds.")
        return

    if state.get(key) == today:
        print("MNT NAV alert already sent today.")
        return

    message = (
        f"{heading}\n\n"
        f"{description}\n\n"
        f"{label}: <b>{premium:+.2f}%</b>\n\n"
    )

    if timestamp is not None:
        message += f"{timestamp_label}: {timestamp:%I:%M %p} ET\n"

        if timestamp_label != "iNAV data":
            message += "iNAV timestamp not published.\n"
    else:
        message += "Data timestamp unavailable (age unverified).\n"

    message += (
        "Source: Royal Canadian Mint\n"
        f"Checked: {now:%Y-%m-%d %I:%M %p} ET"
    )

    send_telegram(message)

    state[key] = today
    save_state(state)

    print("MNT NAV alert sent successfully.")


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
