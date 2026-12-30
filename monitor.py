
import os
import json
import math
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
from daily_decline import daily_decline, daily_increase
from price_history import RunPriceHistory
from threshold_config import read_percent
import weekly_health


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
QQC_SYMBOL = "QQC.TO"

REPORT_TIMES = ((12, 0),)

MAX_PRICE_AGE = 60
MAX_TIME_DIFFERENCE = 30
WAITING_FOR_QUOTES = "Waiting for fresh quotes"

MNT_NAV_URL = "https://www.reserves.mint.ca/tsx_gold/investors/net-asset-value/"
MNT_INTRADAY_API_URL = (
    "https://www.reserves.mint.ca/umbraco/surface/Investors/GetIntraday"
)
NAV_FAILURE_ALERT_TIME = (12, 0)
NAV_MAX_AGE = 60

# The legacy HTML parser uses the observed month-first browser format.
# The production JSON endpoint supplies timezone-aware ISO 8601 timestamps.
MINT_INAV_DATE_ORDER = "MDY"

# True: accept numeric iNAV without a timestamp and label its age unverified.
# False: require a verifiable iNAV timestamp no older than 60 minutes.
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
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as file:
                state = json.load(file)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                "Cannot read valid state.json. Restore the last valid state; "
                "monitoring stopped to prevent duplicate alerts."
            ) from exc

        validate_state(state)
        return state

    return {
        "mnt_above": False,
        "gold_alert_last_sent": "",
        "vfv_report_last_sent": "",
        "vfv_last_announced_peak": 0,
        "vfv_ath_alert_last_sent": "",
        "mnt_premium_alert_last_sent": "",
        "mnt_discount_alert_last_sent": "",
        "mnt_nav_report_last_sent": "",
        "mnt_nav_fail_alert_last_sent": ""
    }


def validate_state(state, now=None):
    """Fail safely on malformed or future-dated state; preserve legacy keys."""
    now = datetime.now(TIMEZONE) if now is None else now
    def invalid(field):
        raise RuntimeError(
            f"Invalid state.json field: {field}. Restore the last valid state; "
            "monitoring stopped to prevent duplicate alerts."
        )

    if not isinstance(state, dict):
        invalid("root (expected a JSON object)")

    if "mnt_above" in state and not isinstance(state["mnt_above"], bool):
        invalid("mnt_above")

    if "vfv_last_announced_peak" in state:
        peak = state["vfv_last_announced_peak"]
        try:
            valid_peak = (
                type(peak) in (int, float)
                and math.isfinite(peak)
                and peak >= 0
            )
        except (OverflowError, TypeError):
            valid_peak = False
        if not valid_peak:
            invalid("vfv_last_announced_peak")

    daily_keys = (
        "vfv_ath_alert_last_sent",
        "gold_alert_last_sent",
        "qqc_decline_alert_last_sent",
        "qqc_increase_alert_last_sent",
        "mnt_premium_alert_last_sent",
        "mnt_discount_alert_last_sent",
        "mnt_nav_report_last_sent",
        "mnt_nav_fail_alert_last_sent",
        "holiday_alert_last_sent",
        "xchp_decline_alert_last_sent",
        "xchp_increase_alert_last_sent",
    )
    slot_keys = ("vfv_report_last_sent", "vfv_fail_alert_sent")

    for key in daily_keys + slot_keys:
        if key not in state:
            continue
        value = state[key]
        if not isinstance(value, str):
            invalid(key)
        if value == "":
            continue

        # Accept date-only legacy values for report slots as well.
        formats = ("%Y-%m-%d", "%Y-%m-%d %H:%M") if key in slot_keys else ("%Y-%m-%d",)
        for fmt in formats:
            try:
                parsed = datetime.strptime(value, fmt)
                if parsed.strftime(fmt) == value:
                    if parsed.date() > now.date() or (
                        fmt == "%Y-%m-%d %H:%M"
                        and parsed.replace(tzinfo=TIMEZONE) > now
                    ):
                        invalid(key)
                    break
            except ValueError:
                continue
        else:
            invalid(key)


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

class QuoteWaiting(ValueError):
    """Valid but stale/unsynchronized quotes that should be retried silently."""


class StalePrice(ValueError):
    """A valid numeric quote with an unacceptable age; retain it for CSV diagnostics."""

    def __init__(self, symbol, price, timestamp):
        super().__init__(f"Stale price for {symbol}")
        self.price = price
        self.timestamp = timestamp


def read_price_observation(symbol):
    """Return the price, original timestamp and any validation/fetch error."""
    try:
        price, timestamp = get_price(symbol)
        return price, timestamp, None
    except StalePrice as exc:
        return exc.price, exc.timestamp, exc
    except Exception as exc:
        return None, None, exc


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

    if timestamp.date() != now.date():
        raise ValueError(
            f"No current trading day data for {symbol}"
        )

    if timestamp > now + timedelta(minutes=1):
        raise ValueError(
            f"Invalid quote timestamp for {symbol}"
        )

    if not price.is_finite() or price <= 0:
        raise ValueError(f"Invalid price for {symbol}")

    if now - timestamp > timedelta(minutes=MAX_PRICE_AGE):
        raise StalePrice(symbol, price, timestamp)

    print(f"{symbol}: ${price} at {timestamp}")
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
    if not session.iloc[0]["market_open"] <= timestamp <= market_close:
        raise ValueError(f"{symbol} quote is outside the trading session")

    return price, timestamp.strftime("%I:%M %p ET")


# =====================================
# GOLD CROSSOVER MONITOR
# =====================================

def gold(state, now, session, history=None, *, clock=None):

    print("\nChecking MNT vs ZGLD...")

    market_open_time = session.iloc[0]["market_open"]
    market_close_time = session.iloc[0]["market_close"]

    if not market_open_time <= now < market_close_time:
        print("TSX session closed")
        return "Market closed"

    mnt, mnt_time, mnt_error = read_price_observation(GOLD_SYMBOL_1)
    zgld, zgld_time, zgld_error = read_price_observation(GOLD_SYMBOL_2)

    # Recheck both observations together after the slower source returns.
    # The supplied run time remains the session/notification reference.
    checked_at = clock() if clock is not None else now

    def check_quote(symbol, price, stamp, error):
        if error is not None:
            return error
        if not market_open_time <= stamp <= market_close_time:
            return ValueError(f"{symbol} quote is outside the trading session")
        if stamp > checked_at + timedelta(minutes=1):
            return ValueError(f"Invalid quote timestamp for {symbol}")
        if checked_at - stamp > timedelta(minutes=MAX_PRICE_AGE):
            return StalePrice(symbol, price, stamp)
        return None

    mnt_error = check_quote(GOLD_SYMBOL_1, mnt, mnt_time, mnt_error)
    zgld_error = check_quote(GOLD_SYMBOL_2, zgld, zgld_time, zgld_error)

    if mnt_error is not None or zgld_error is not None:
        # Prefer genuine data failures over a silent stale-MNT retry.
        error = zgld_error if zgld_error is not None else mnt_error
        symbol_label = "ZGLD" if zgld_error is not None else "MNT"
        status = f"STALE_{symbol_label}" if isinstance(error, StalePrice) else f"{symbol_label}_UNAVAILABLE"
        reason = str(error) if isinstance(error, ValueError) else type(error).__name__
        if history is not None:
            history.record_gold(mnt, zgld, mnt_time, zgld_time, status=status, reason=reason)
        print(f"Gold monitor skipped: {reason}")
        if status == "STALE_MNT":
            return WAITING_FOR_QUOTES
        if not isinstance(error, ValueError):
            raise error
        return "Skipped - stale or unavailable quotes"

    if abs(mnt_time - zgld_time) > timedelta(minutes=MAX_TIME_DIFFERENCE):
        reason = "Gold quotes not synchronized."
        print(reason)
        if history is not None:
            history.record_gold(mnt, zgld, mnt_time, zgld_time, status="UNSYNCHRONIZED", reason=reason)
        return WAITING_FOR_QUOTES

    if history is not None:
        history.record_gold(mnt, zgld, mnt_time, zgld_time)

    difference = mnt - zgld

    is_above = difference >= Decimal("0.01")

    today = now.date().isoformat()

    last_sent = state.get("gold_alert_last_sent", "")

    print(f"MNT: ${mnt:.2f}")
    print(f"ZGLD: ${zgld:.2f}")
    print(f"Difference: ${difference:+.2f}")

    alerts_enabled = os.getenv("GOLD_CROSSOVER_ALERT_ENABLED", "true").strip().lower() == "true"

    if not alerts_enabled:

        print("Gold crossover alerts disabled.")

    elif is_above and last_sent != today:

        message = (
            "🚨🚨🚨 <b>ALERT! ALERT! ALERT!</b>\n"
            "<b>MNT IS ABOVE ZGLD!</b>\n\n"
            f"MNT: <b>${mnt:.2f}</b> CAD\n"
            f"ZGLD: <b>${zgld:.2f}</b> CAD\n"
            f"Difference: <b>+${difference:.2f}</b> CAD\n\n"
            f"🕒 Checked: {now:%Y-%m-%d %I:%M %p} ET"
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
# MNT INTRADAY NAV PREMIUM / DISCOUNT
# =====================================

class MintTableParser(HTMLParser):
    """Read table cells and explicitly attached timestamp metadata."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.stack = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
            return
        if self.hidden:
            return

        if tag == "table":
            table = {"rows": [], "row": None, "cell": None}
            self.tables.append(table["rows"])
            self.stack.append(table)
        elif self.stack:
            table = self.stack[-1]
            if tag == "tr":
                table["row"] = []
            elif tag in ("td", "th") and table["row"] is not None:
                table["cell"] = {"parts": [], "times": []}
            elif tag in ("br", "div", "p") and table["cell"] is not None:
                table["cell"]["parts"].append(" ")

            if table["cell"] is not None:
                for name, value in attrs:
                    if value and (
                        name in ("data-inav-timestamp", "data-timestamp")
                        or (tag == "time" and name == "datetime")
                    ):
                        table["cell"]["times"].append(value)

    def handle_data(self, data):
        if not self.hidden and self.stack and self.stack[-1]["cell"] is not None:
            self.stack[-1]["cell"]["parts"].append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
            return
        if self.hidden or not self.stack:
            return

        table = self.stack[-1]
        if tag in ("td", "th") and table["cell"] is not None:
            cell = table["cell"]
            cell["text"] = " ".join("".join(cell.pop("parts")).split())
            table["row"].append(cell)
            table["cell"] = None
        elif tag == "tr" and table["row"] is not None:
            table["rows"].append(table["row"])
            table["row"] = None
        elif tag == "table":
            self.stack.pop()


def mint_inav_number(value):
    """Accept only a positive CAD monetary value, never a percentage."""
    match = re.fullmatch(
        r"\s*\$?\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:CAD|CDN)?\s*",
        value,
        flags=re.I
    )

    if match is None:
        raise ValueError("Mint CAD iNAV value is N/A or invalid")

    nav = Decimal(match.group(1).replace(",", ""))
    if not nav.is_finite() or nav <= 0:
        raise ValueError("Mint CAD iNAV must be positive")

    return nav


def mint_inav_timestamp(value):
    """Require a full date and time associated with the selected iNAV cell."""
    value = " ".join(value.strip().split())
    value = re.sub(
        r"(\d{1,2}/\d{1,2}/\d{4})(?=\d{1,2}:\d{2})",
        r"\1 ",
        value
    )
    value = re.sub(
        r"^(?:time of last trade|as of|updated(?: at)?|last updated(?: at)?)\s*:?\s*",
        "",
        value,
        flags=re.I
    )
    if not re.search(r"\d{1,2}:\d{2}", value):
        return None

    value = re.sub(r"\s+(?:ET|EST|EDT|Toronto time)$", "", value, flags=re.I)
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=TIMEZONE)
        return timestamp.astimezone(TIMEZONE)
    except ValueError:
        pass

    # Resolve ambiguous slash dates using a consistent source setting,
    # not whichever interpretation happens to equal today's date.
    slash_formats = (
        ("%d/%m/%Y", "%d/%m/%y")
        if MINT_INAV_DATE_ORDER == "DMY"
        else ("%m/%d/%Y", "%m/%d/%y")
    )
    for date_fmt in slash_formats + (
        "%Y-%m-%d", "%m-%d-%Y", "%b %d, %Y", "%B %d, %Y",
        "%d %b %Y", "%d %B %Y"
    ):
        for separator in (" ", ", ", " at "):
            for time_fmt in ("%I:%M:%S %p", "%I:%M %p", "%H:%M:%S", "%H:%M"):
                try:
                    return datetime.strptime(
                        value, date_fmt + separator + time_fmt
                    ).replace(tzinfo=TIMEZONE)
                except ValueError:
                    continue
    return None


def extract_mnt_inav(html):
    """Read only the iNAV row under MNT ($CDN), not MNT.U or daily NAV."""
    parser = MintTableParser()
    parser.feed(html)
    parser.close()

    candidates = []
    for table in parser.tables:
        for header in table:
            for index, cell in enumerate(header):
                if not re.fullmatch(
                    r"MNT\s*\(\s*\$?\s*(?:CDN|CAD)\s*\)",
                    cell["text"],
                    flags=re.I
                ):
                    continue

                # If the header omits its blank corner cell, account for
                # the row-label column for either currency ordering.
                first_is_currency = re.fullmatch(
                    r"MNT(?:\.U)?\s*\(" + r"\s*\$?\s*(?:CDN|CAD|US|USD)\s*\)",
                    header[0]["text"],
                    flags=re.I
                )
                col = index + 1 if first_is_currency else index
                rows = {
                    row[0]["text"].strip().rstrip(":").casefold(): row[col]
                    for row in table
                    if len(row) > col and row[0]["text"].strip()
                }

                if "inav" in rows:
                    candidates.append(rows)
                    break

    if not candidates:
        raise ValueError("Mint CAD intraday iNAV table not found")

    values = candidates[0]
    if len(candidates) != 1:
        raise ValueError("Ambiguous Mint CAD intraday iNAV table")

    # The Mint may display the CAD price and "Time of Last Trade" on
    # separate visual lines inside the SAME iNAV cell. Parse them separately.
    inav_cell = values["inav"]
    parts = re.split(
        r"\s*(?:time of last trade|iNAV as of|iNAV timestamp|iNAV last updated|last updated|as of)\s*:?\s*",
        inav_cell["text"],
        maxsplit=1,
        flags=re.I
    )
    nav = mint_inav_number(parts[0])

    # Use times attached to the selected CAD iNAV cell or its table.
    # The row's "Time of Last Trade" is a freshness reference, not
    # proof of the exact time the Mint calculated the iNAV. Never
    # substitute the timestamp from the separate stock price row.
    raw_times = list(inav_cell["times"])
    if len(parts) == 2:
        raw_times.append(parts[1])
    for key in (
        "inav timestamp", "inav as of", "inav last updated",
        "inav time", "inav date/time", "timestamp",
        "as of", "last updated", "data as of"
    ):
        if key in values:
            raw_times.append(values[key]["text"])
            raw_times.extend(values[key]["times"])

    timestamps = {
        timestamp
        for raw in raw_times
        if (timestamp := mint_inav_timestamp(raw)) is not None
    }

    if len(timestamps) > 1:
        raise ValueError("Conflicting Mint iNAV timestamps")

    return nav, next(iter(timestamps), None)


def extract_mnt_inav_json(payload):
    """Read the CAD iNAV and its own timestamp from the Mint's Ajax response."""
    if not isinstance(payload, dict) or not isinstance(payload.get("intradayAlt"), dict):
        raise ValueError("Mint CAD intraday iNAV data unavailable")

    entry = payload["intradayAlt"]
    value = entry.get("etrPrice")
    # The Mint supplies a JSON number. Reject null, booleans, text and
    # non-finite values instead of falling back to USD or daily NAV.
    if type(value) not in (int, float, Decimal):
        raise ValueError("Mint CAD iNAV value is N/A or invalid")
    nav = Decimal(str(value))
    if not nav.is_finite() or nav <= 0:
        raise ValueError("Mint CAD iNAV value is N/A or invalid")

    raw_time = entry.get("date")
    if not isinstance(raw_time, str):
        raise ValueError("Mint iNAV timestamp unavailable")
    try:
        timestamp = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("Missing timezone")
    except ValueError:
        raise ValueError("Mint iNAV timestamp invalid") from None

    return nav, timestamp.astimezone(TIMEZONE)


def fetch_mnt_inav():
    # The HTML table contains N/A placeholders. The Mint's own page calls
    # this JSON endpoint and binds intradayAlt to the MNT ($CDN) iNAV cell.
    try:
        response = requests.get(
            MNT_INTRADAY_API_URL,
            params={"metalExchange": "Tsx_Gold"},
            headers={
                "Accept": "application/json",
                "Cache-Control": "no-cache",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": MNT_NAV_URL,
            },
            timeout=20
        )
        response.raise_for_status()
    except requests.RequestException:
        raise ValueError("Mint iNAV website unavailable") from None

    try:
        payload = response.json(parse_float=Decimal)
    except ValueError:
        raise ValueError("Mint iNAV API returned invalid JSON") from None

    nav, timestamp = extract_mnt_inav_json(payload)
    print(f"Mint CAD iNAV: ${nav:.2f} at {timestamp.isoformat()}")
    return nav, timestamp


def calculate_nav_difference(price, nav):
    if not price.is_finite() or not nav.is_finite() or price <= 0 or nav <= 0:
        raise ValueError("Invalid MNT price or iNAV")
    return (price - nav) / nav * Decimal("100")


def get_mnt_nav(now, session, nav_data=None, history=None, *, clock=None):
    nav = nav_time = None
    nav_error = None
    nav_status = "INAV_UNAVAILABLE"
    try:
        nav, nav_time = fetch_mnt_inav() if nav_data is None else nav_data
        checked_at = clock() if clock is not None else now

        if nav_time is None:
            if not NAV_ALLOW_UNVERIFIED_AGE:
                raise ValueError("Mint iNAV timestamp unavailable")
            print("Mint iNAV timestamp unavailable - age unverified.")
        else:
            if nav_time.date() != now.date():
                raise ValueError("Mint iNAV is from another trading day")
            if checked_at - nav_time > timedelta(minutes=NAV_MAX_AGE):
                nav_status = "STALE_INAV"
                raise ValueError(f"Mint iNAV is older than {NAV_MAX_AGE} minutes")
            if nav_time > checked_at + timedelta(minutes=1):
                raise ValueError("Invalid Mint iNAV timestamp")
            if not session.iloc[0]["market_open"] <= nav_time <= session.iloc[0]["market_close"]:
                raise ValueError("Mint iNAV timestamp is outside the trading session")
    except ValueError as exc:
        if history is None:
            raise
        nav_error = exc

    # In production history runs, try both sources independently so a missing
    # or stale observation does not prevent logging the other available price.
    price, quote_time, price_error = read_price_observation(GOLD_SYMBOL_1)
    checked_at = clock() if clock is not None else now
    # A previously fresh iNAV may have expired while waiting for Yahoo.
    if nav_error is None and nav_time is not None and checked_at - nav_time > timedelta(minutes=NAV_MAX_AGE):
        nav_status = "STALE_INAV"
        nav_error = ValueError(f"Mint iNAV is older than {NAV_MAX_AGE} minutes")
    if price_error is None:
        try:
            if quote_time.date() != now.date():
                raise ValueError("MNT quote is from another trading day")
            if quote_time > checked_at + timedelta(minutes=1):
                raise ValueError("MNT quote timestamp is invalid")
            if not session.iloc[0]["market_open"] <= quote_time <= session.iloc[0]["market_close"]:
                raise ValueError("MNT quote is outside the trading session")
            if checked_at - quote_time > timedelta(minutes=MAX_PRICE_AGE):
                raise QuoteWaiting("MNT quote is older than the freshness limit")
        except ValueError as exc:
            price_error = exc
    elif isinstance(price_error, StalePrice):
        price_error = QuoteWaiting(str(price_error))
    elif not isinstance(price_error, ValueError):
        price_error = ValueError("Yahoo MNT price unavailable")

    def reject(status, error):
        if history is not None:
            history.record_nav(None, price, nav, nav_time, quote_time, status=status, reason=str(error))
        raise error

    if nav_error is not None:
        reject(nav_status, nav_error)
    if price_error is not None:
        status = "STALE_MNT" if isinstance(price_error, QuoteWaiting) else "MNT_UNAVAILABLE"
        reject(status, price_error)

    if nav_time is not None and abs(quote_time - nav_time) > timedelta(minutes=MAX_TIME_DIFFERENCE):
        reject("UNSYNCHRONIZED", QuoteWaiting("MNT price and iNAV quotes are not synchronized"))

    try:
        premium = calculate_nav_difference(price, nav)
    except ValueError as exc:
        reject("INVALID_COMPARISON", exc)
    return premium, price, nav, nav_time, quote_time


def mnt_nav_status(premium, premium_threshold, discount_threshold):
    """Classify comparisons using the same strict thresholds for production and tests."""
    if premium > premium_threshold:
        return "HIGH PREMIUM"
    if premium < -discount_threshold:
        return "HIGH DISCOUNT"
    return "NORMAL"


def format_mnt_nav(premium, price, nav, nav_time, quote_time, now, status):
    """Shared Telegram layout for production alerts and live diagnostics."""
    headings = {
        "HIGH PREMIUM": "🚨 <b>MNT NAV PREMIUM ALERT</b>",
        "HIGH DISCOUNT": "🟢 <b>MNT NAV DISCOUNT ALERT</b>",
        "NORMAL": "📊 <b>MNT NAV CHECK</b>",
    }
    heading = headings[status]
    label = "Premium" if premium >= 0 else "Discount"

    message = heading + "\n\n"
    message += (
        f"MNT Price: <b>${price:.2f}</b> CAD\n"
        f"iNAV: <b>${nav:.2f}</b> CAD\n\n"
    )

    message += (
        f"{label}: <b>{premium:+.2f}%</b>\n"
        f"Status: <b>{status}</b>\n\n"
    )

    if nav_time is None:
        message += "iNAV age unverified.\n"
    else:
        message += f"iNAV row time: {nav_time:%I:%M %p} ET\n"

    message += (
        f"MNT quote: {quote_time:%I:%M %p} ET\n\n"
        f"🕒 Checked: {now:%Y-%m-%d %I:%M %p} ET"
    )

    return message


def mnt_nav(state, now, session, history=None, *, clock=None):
    print("Checking MNT price against Mint CAD iNAV...")

    market_open_time = session.iloc[0]["market_open"]
    market_close_time = session.iloc[0]["market_close"]

    if not market_open_time <= now < market_close_time:
        print("MNT NAV monitor: TSX session closed.")
        return "Market closed"

    today = now.date().isoformat()
    premium_key = "mnt_premium_alert_last_sent"
    discount_key = "mnt_discount_alert_last_sent"
    failure_key = "mnt_nav_fail_alert_last_sent"

    # Continue checking even if both threshold alerts were sent already:
    # the VFV report needs the actual health of this cycle's NAV check.
    try:
        premium, price, nav, nav_time, quote_time = get_mnt_nav(
            now, session, history=history, clock=clock
        )

    except QuoteWaiting as exc:
        if history is not None and history.nav_row is None:
            history.record_nav(None, None, None, None, None, status="UNSYNCHRONIZED", reason=str(exc))
        print(f"MNT NAV monitor waiting for fresh quotes: {exc}")
        return WAITING_FOR_QUOTES

    except ValueError as exc:
        if history is not None and history.nav_row is None:
            history.record_nav(None, None, None, None, None, status="UNAVAILABLE", reason=str(exc))
        print(f"MNT NAV monitor skipped: {exc}")

        if (
            (now.hour, now.minute) >= NAV_FAILURE_ALERT_TIME
            and state.get(failure_key, "") != today
        ):
            send_telegram(
                "⚠️ <b>MNT NAV CHECK</b>\n\n"
                "MNT price or intraday iNAV unavailable.\n"
                f"Reason: {escape(str(exc))}\n"
                "Will retry on the next run.\n\n"
                f"🕒 Checked: {now:%Y-%m-%d %I:%M %p} ET"
            )
            state[failure_key] = today
            save_state(state)

        return f"Unavailable - {exc}"

    except Exception as exc:
        if history is not None and history.nav_row is None:
            history.record_nav(None, None, None, None, None, status="UNAVAILABLE", reason=type(exc).__name__)
        raise

    if history is not None:
        history.record_nav(premium, price, nav, nav_time, quote_time)

    health_status = (
        "Operational - iNAV age unverified"
        if nav_time is None else "Operational"
    )
    if os.getenv("MNT_NAV_ALERT_ENABLED", "true").strip().lower() != "true":
        print("MNT NAV premium/discount alerts disabled.")
        return health_status

    # Both YAML values are positive magnitudes; discount is compared negatively.
    status = mnt_nav_status(
        premium, read_percent("MNT_PREMIUM_PCT"), read_percent("MNT_DISCOUNT_PCT")
    )
    key = {"HIGH PREMIUM": premium_key, "HIGH DISCOUNT": discount_key}.get(status)

    if key is None or state.get(key) == today:
        print("MNT NAV within range or daily threshold alert already sent.")
        return health_status

    message = format_mnt_nav(premium, price, nav, nav_time, quote_time, now, status)
    send_telegram(message)

    state[key] = today
    save_state(state)
    print("MNT NAV notification sent successfully.")
    return health_status


# =====================================
# VFV HEALTH METER
# =====================================

def health_meter(drawdown):

    if drawdown >= 20:
        return "🔴 🔴 🔴 🔴", "SEVERE DECLINE"

    elif drawdown >= 15:
        return "🔴 🔴 🔴 🟢", "MAJOR DECLINE"

    elif drawdown >= 10:
        return "🔴 🔴 🟢 🟢", "SIGNIFICANT DECLINE"

    elif drawdown >= 5:
        return "🔴 🟢 🟢 🟢", "MILD DECLINE"

    return "🟢 🟢 🟢 🟢", "NORMAL"


# =====================================
# VFV DRAWDOWN AND ALL-TIME HIGH
# =====================================

def etf_drawdown(symbol, now, session):
    """Calculate drawdown from the historical intraday high, using a fresh price."""
    name = symbol.removesuffix(".TO")
    history = yf.Ticker(symbol).history(
        period="max",
        interval="1d",
        auto_adjust=False
    ).dropna(subset=["High", "Close"])

    if history.empty:
        raise ValueError(f"{name} historical data unavailable")

    # Do not allow future-dated bars into the all-time-high calculation.
    history = history[history.index.date <= now.date()]
    previous_days = history[history.index.date < now.date()]
    if previous_days.empty:
        raise ValueError(f"{name} previous peak unavailable")

    previous_peak = float(previous_days["High"].max())
    price, quote_label = report_price(symbol, now, session)
    current = float(price)
    historical_peak = float(history["High"].max())
    if not all(math.isfinite(value) and value > 0 for value in (current, previous_peak, historical_peak)):
        raise ValueError(f"Invalid {name} peak or price")

    peak = max(historical_peak, current)
    drawdown = max(0.0, (peak - current) / peak * 100)
    return drawdown, peak, previous_peak, quote_label


def vfv_health(now, session):
    """Routine drawdown only; ATH celebrations are sent independently."""
    drawdown, _, _, quote_label = etf_drawdown(VFV_SYMBOL, now, session)
    meter, status = health_meter(drawdown)
    return (
        "🇺🇸 <b>VFV</b>\n"
        f"Down from peak: <b>{drawdown:.2f}%</b>\n"
        f"{meter}\n"
        f"<b>{status}</b>\n"
        f"Data: {quote_label}"
    )


def vfv_ath(state, now, session):
    """Check VFV for a new all-time high, at most one alert per trading day."""
    market_open_time = session.iloc[0]["market_open"]
    market_close_time = session.iloc[0]["market_close"]
    if not market_open_time <= now < market_close_time:
        return "Market closed"

    today = now.date().isoformat()
    key = "vfv_ath_alert_last_sent"
    if state.get(key) == today:
        return "Alert already sent"

    try:
        _, peak, previous_peak, _ = etf_drawdown(VFV_SYMBOL, now, session)
    except Exception as exc:
        print(f"VFV ATH check unavailable ({type(exc).__name__}); will retry")
        return "Unavailable"

    # Compare at the displayed cent precision, and preserve the legacy
    # announced-high guard so a previously celebrated peak is not repeated.
    last_announced_peak = state.get("vfv_last_announced_peak", 0)
    previous_high = Decimal(str(max(round(previous_peak, 2), round(last_announced_peak, 2))))
    new_high = Decimal(str(round(peak, 2)))
    if new_high <= previous_high:
        return "Operational"

    increase = new_high - previous_high
    increase_pct = increase / previous_high * Decimal("100")
    send_telegram(
        "🎉🎉 <b>CONGRATULATIONS!</b>\n\n"
        "🇺🇸 <b>VFV — NEW ALL-TIME HIGH 🚀</b>\n\n"
        f"Previous high: <b>${previous_high:.2f}</b> CAD\n"
        f"🏆 New high: <b>${new_high:.2f}</b> CAD\n"
        f"Increase: <b>+${increase:.2f} (+{increase_pct:.2f}%)</b>\n\n"
        f"🕒 Checked: {now:%Y-%m-%d %I:%M %p} ET"
    )
    state[key] = today
    state["vfv_last_announced_peak"] = peak
    save_state(state)
    return "Alert sent"


def qqc_health(now, session, coverage=None):
    """QQC all-time-high drawdown; independent of daily movement alerts."""
    try:
        drawdown, _, _, quote_label = etf_drawdown(QQC_SYMBOL, now, session)
    except Exception as exc:
        print(f"QQC health check unavailable: {type(exc).__name__}")
        if coverage is not None:
            coverage["qqc_health"] = False
        return (
            "💻 <b>QQC</b>\n"
            "⚠️ QQC data unavailable.\n"
            "Drawdown could not be verified."
        )

    meter, status = health_meter(drawdown)
    if coverage is not None:
        coverage["qqc_health"] = True
    return (
        "💻 <b>QQC</b>\n"
        f"Down from peak: <b>{drawdown:.2f}%</b>\n"
        f"{meter}\n"
        f"<b>{status}</b>\n"
        f"Data: {quote_label}"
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
# 12:00 PM
# =====================================

def report_footer(now, gold_status, mnt_nav_status):
    """Show actionable statuses, not ordinary waits for fresh quotes."""
    lines = []
    silent_statuses = ("Operational", WAITING_FOR_QUOTES)
    if gold_status not in silent_statuses:
        lines.append(f"Gold monitor: <b>{escape(gold_status)}</b>")
    if mnt_nav_status not in silent_statuses:
        lines.append(f"MNT NAV monitor: <b>{escape(mnt_nav_status)}</b>")
    if lines:
        lines.append("")
    lines.append(f"🕒 Checked: {now:%Y-%m-%d %I:%M %p} ET")
    return "\n\n" + "\n".join(lines)


def combined_health_message(vfv_message, now, session, gold_status, mnt_nav_status, qqc_message=None):
    if qqc_message is None:
        qqc_message = qqc_health(now, session)
    return (
        "📊 <b>DAILY ETF HEALTH CHECK</b>\n\n"
        + vfv_message
        + "\n\n──────────────\n\n" + qqc_message
        + report_footer(now, gold_status, mnt_nav_status)
    )


def report(state, now, session, gold_status, mnt_nav_status):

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

    try:

        message = vfv_health(now, session)

    except Exception as exc:

        print(f"VFV health check failed: {type(exc).__name__}")

        if state.get("vfv_fail_alert_sent") != slot:

            message = (
                "🇺🇸 <b>VFV</b>\n"
                "⚠️ VFV data unavailable.\n"
                "Drawdown could not be verified.\n"
                "Will retry on the next run."
            )

            # Afternoon gold prices disabled; keep crossover and iNAV alerts.
            # if hour == 12:
            #     message += "\n" + gold_price_summary(
            #         now, session
            #     )

            report_coverage = {"qqc_health": False}
            qqc_message = qqc_health(now, session, coverage=report_coverage)
            message = combined_health_message(message, now, session, gold_status, mnt_nav_status, qqc_message)

            send_telegram(message)

            state["vfv_fail_alert_sent"] = slot
            save_state(state)
            return report_coverage

        return

    # Afternoon gold prices disabled; uncomment to restore the summary.
    # if hour == 12:
    #     message += "\n" + gold_price_summary(
    #         now, session
    #     )

    report_coverage = {"qqc_health": False, "vfv_report": True}
    qqc_message = qqc_health(now, session, coverage=report_coverage)
    message = combined_health_message(message, now, session, gold_status, mnt_nav_status, qqc_message)

    send_telegram(message)

    state["vfv_report_last_sent"] = slot

    save_state(state)
    return report_coverage


def log_remaining_etf_prices(now, session, quote_cache, vfv_report_sent):
    """Log QQC and VFV each open-market run without changing alerts or CSVs."""
    if not session.iloc[0]["market_open"] <= now < session.iloc[0]["market_close"]:
        return

    for symbol in ("QQC.TO", VFV_SYMBOL):
        # get_price already logged the quote if a QQC alert check fetched it
        # or if the intraday VFV report/ATH check already fetched it.
        if symbol in quote_cache or (symbol == VFV_SYMBOL and vfv_report_sent):
            continue
        try:
            get_price(symbol)
        except Exception as exc:
            print(f"{symbol}: price unavailable ({type(exc).__name__})")


# =====================================
# MAIN EXECUTION
# =====================================

def enabled_weekly_checks():
    checks = {"gold", "mnt_nav", "vfv_ath", "vfv_report", "qqc_health"}
    for name in ("QQC", "XCHP"):
        if os.getenv(f"{name}_ALERT_ENABLED", "true").strip().lower() == "true":
            checks.add(f"{name.lower()}_decline")
        if os.getenv(f"{name}_INCREASE_ALERT_ENABLED", "false").strip().lower() == "true":
            checks.add(f"{name.lower()}_increase")
    return checks


def run_weekly_health(state, now, enabled, results=None):
    if results is not None:
        weekly_health.record_day(state, now, results, save_state)

    def trading_dates(start, end):
        calendar = mcal.get_calendar("TSX")
        schedule = calendar.schedule(start_date=start.isoformat(), end_date=end.isoformat())
        return [stamp.date() for stamp in schedule.index]

    weekly_health.send_if_due(state, now, enabled, trading_dates, send_telegram, save_state)


def main():

    def live_clock():
        return datetime.now(TIMEZONE)

    now = live_clock()

    print(f"Monitor started: {now}")

    # Manual Telegram testing
    if os.getenv("TEST_MODE", "false").lower() == "true":

        send_telegram(
            "🥇 <b>Gold &amp; 📊 VFV Monitor</b>\n"
            "✅ Running successfully!"
        )

        return

    history = RunPriceHistory(now)

    if not market_open(now):

        history.persist()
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
                "🏖️ <b>TSX MARKET HOLIDAY</b>\n\n"
                "Canadian stock market is closed today.\n"
                "✅ Monitor is running successfully.\n"
                "⏸️ Gold monitoring paused.\n"
                "⏸️ VFV health reports paused.\n\n"
                f"🕒 Checked: {now:%Y-%m-%d %I:%M %p} ET"
            )

            state["holiday_alert_last_sent"] = today
            save_state(state)

        history.persist()
        run_weekly_health(state, now, enabled_weekly_checks())
        print("TSX holiday. Monitoring skipped.")
        return

    state = load_state()

    errors = []
    enabled = enabled_weekly_checks()
    coverage = {name: False for name in enabled}
    # Share validated quotes between directions within this run only.
    etf_quote_cache = {}

    # QQC daily decline alert, independently checked during the TSX session.
    try:
        if os.getenv("QQC_ALERT_ENABLED", "true").strip().lower() == "true":
            result = daily_decline(
                "QQC.TO", read_percent("QQC_DECLINE_PCT"),
                state, now, session, get_price=get_price,
                ticker_factory=yf.Ticker, calendar_factory=mcal.get_calendar,
                send=send_telegram, save=save_state, max_price_age=MAX_PRICE_AGE,
                quote_cache=etf_quote_cache, clock=live_clock
            )
            coverage["qqc_decline"] = weekly_health.successful(result)
        else:
            print("QQC decline alerts disabled.")
    except Exception as exc:
        print(f"QQC decline monitor failed: {type(exc).__name__}")
        errors.append("qqc_decline")

    # Gold crossover runs every scheduled execution
    try:

        gold_status = gold(state, now, session, history=history, clock=live_clock)
        coverage["gold"] = weekly_health.successful(gold_status)

    except Exception as exc:

        gold_status = "Failed - check GitHub logs"

        print(f"Gold monitor failed: {type(exc).__name__}")

        errors.append("gold")

    # MNT NAV monitoring runs independently every scheduled execution
    try:

        mnt_nav_status = mnt_nav(state, now, session, history=history, clock=live_clock)
        coverage["mnt_nav"] = weekly_health.successful(mnt_nav_status)

    except Exception as exc:

        mnt_nav_status = "Failed - check GitHub logs"
        print(f"MNT NAV monitor failed: {type(exc).__name__}")

        errors.append("mnt_nav")

    # XCHP daily decline alert, independently checked during the TSX session.
    try:
        if os.getenv("XCHP_ALERT_ENABLED", "true").strip().lower() == "true":
            result = daily_decline(
                "XCHP.TO", read_percent("XCHP_DECLINE_PCT"),
                state, now, session, get_price=get_price,
                ticker_factory=yf.Ticker, calendar_factory=mcal.get_calendar,
                send=send_telegram, save=save_state, max_price_age=MAX_PRICE_AGE,
                quote_cache=etf_quote_cache, clock=live_clock
            )
            coverage["xchp_decline"] = weekly_health.successful(result)
        else:
            print("XCHP decline alerts disabled.")
    except Exception as exc:
        print(f"XCHP decline monitor failed: {type(exc).__name__}")
        errors.append("xchp_decline")

    # Daily increase alerts are independent of the decline switches and state.
    for name in ("QQC", "XCHP"):
        try:
            if os.getenv(f"{name}_INCREASE_ALERT_ENABLED", "false").strip().lower() == "true":
                result = daily_increase(
                    f"{name}.TO", read_percent(f"{name}_INCREASE_PCT"),
                    state, now, session, get_price=get_price,
                    ticker_factory=yf.Ticker, calendar_factory=mcal.get_calendar,
                    send=send_telegram, save=save_state, max_price_age=MAX_PRICE_AGE,
                    quote_cache=etf_quote_cache, clock=live_clock
                )
                coverage[f"{name.lower()}_increase"] = weekly_health.successful(result)
            else:
                print(f"{name} increase alerts disabled.")
        except Exception as exc:
            print(f"{name} increase monitor failed: {type(exc).__name__}")
            errors.append(f"{name.lower()}_increase")

    # Separate VFV ATH check on every open-market run until an alert is sent.
    vfv_ath_status = None
    try:
        vfv_ath_status = vfv_ath(state, now, session)
        coverage["vfv_ath"] = weekly_health.successful(vfv_ath_status)
    except Exception as exc:
        print(f"VFV ATH monitor failed: {type(exc).__name__}")
        errors.append("vfv_ath")

    # VFV report at 12:00 PM (retry on later runs if needed)
    prior_vfv_report = state.get("vfv_report_last_sent")
    try:

        result = report(
            state,
            now,
            session,
            gold_status,
            mnt_nav_status
        )
        if isinstance(result, dict):
            coverage.update(result)

    except Exception as exc:

        print(f"Report failed: {type(exc).__name__}")

        errors.append("report")

    log_remaining_etf_prices(
        now, session, etf_quote_cache,
        state.get("vfv_report_last_sent") != prior_vfv_report
        or vfv_ath_status in ("Operational", "Alert sent")
    )

    try:
        history.persist()
    except Exception as exc:
        print(f"Price history failed: {type(exc).__name__}")
        errors.append("price_history")

    try:
        open_session = session.iloc[0]["market_open"] <= now < session.iloc[0]["market_close"]
        # A scheduled daily report may also succeed after an early close.
        # Only include a post-close report when it was actually delivered;
        # do not create false attempts for closed-market checks.
        if open_session:
            run_weekly_health(state, now, enabled, coverage)
        else:
            report_coverage = {k: v for k, v in coverage.items() if k in ("vfv_report", "qqc_health") and v}
            run_weekly_health(state, now, enabled, coverage if report_coverage else None)
    except Exception as exc:
        print(f"Weekly health failed: {type(exc).__name__}")
        errors.append("weekly_health")

    if errors:

        print(f"Failed monitors: {errors}")

        raise SystemExit(1)

    print("Monitoring cycle completed successfully.")


if __name__ == "__main__":

    main()
