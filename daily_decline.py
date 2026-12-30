"""Once-per-session ETF alerts measured against the previous TSX close."""
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

TORONTO = ZoneInfo("America/Toronto")


def previous_close(symbol, now, ticker_factory, calendar_factory):
    # Use the exchange calendar to reject a stale close even over weekends
    # and holidays. Never use today's partial daily bar as the baseline.
    schedule = calendar_factory("TSX").schedule(
        start_date=(now.date() - timedelta(days=30)).isoformat(),
        end_date=(now.date() - timedelta(days=1)).isoformat(),
    )
    if schedule.empty:
        raise ValueError("Previous TSX trading session unavailable")
    previous_day = schedule.index[-1].date()
    data = ticker_factory(symbol).history(
        period="1mo", interval="1d", auto_adjust=False, raise_errors=True
    )
    if data.empty:
        raise ValueError("Previous close unavailable")
    dates = data.index
    if dates.tz is not None:
        dates = dates.tz_convert(TORONTO)
    rows = data.loc[dates.date == previous_day, "Close"]
    if len(rows) != 1:
        raise ValueError("Previous trading session close unavailable")
    price = Decimal(str(rows.iloc[0]))
    if not price.is_finite() or price <= 0:
        raise ValueError("Invalid previous close")
    return price.quantize(Decimal("0.01"))


def daily_decline(symbol, threshold, state, now, session, **kwargs):
    """Send at most one decline alert per symbol per Toronto trading day."""
    return _daily_move(symbol, threshold, state, now, session, direction="decline", **kwargs)


def daily_increase(symbol, threshold, state, now, session, **kwargs):
    """Send at most one increase alert per symbol per Toronto trading day."""
    return _daily_move(symbol, threshold, state, now, session, direction="increase", **kwargs)


def _daily_move(symbol, threshold, state, now, session, *, direction,
                get_price, ticker_factory, calendar_factory, send, save,
                max_price_age=90, quote_cache=None, clock=None):
    market_open = session.iloc[0]["market_open"]
    market_close = session.iloc[0]["market_close"]
    if not market_open <= now < market_close:
        return "Market closed"

    name = symbol.removesuffix(".TO")
    key = f"{name.lower()}_{direction}_alert_last_sent"
    today = now.date().isoformat()
    if state.get(key) == today:
        return "Alert already sent"
    if direction == "decline" and threshold > 100:
        raise ValueError(f"{name} decline threshold cannot exceed 100%")

    try:
        if quote_cache is not None and symbol in quote_cache:
            close, price, timestamp = quote_cache[symbol]
        else:
            close = previous_close(symbol, now, ticker_factory, calendar_factory)
            price, timestamp = get_price(symbol)
        if not price.is_finite() or price <= 0 or close <= 0:
            raise ValueError("Invalid price")
        checked_at = clock() if clock is not None else now
        if (timestamp.date() != now.date()
                or not market_open <= timestamp <= market_close
                or timestamp > checked_at + timedelta(minutes=1)
                or checked_at - timestamp > timedelta(minutes=max_price_age)):
            raise ValueError("Stale or invalid intraday quote")
        if quote_cache is not None:
            quote_cache[symbol] = (close, price, timestamp)
    except Exception as exc:
        # Data failures must not send false alerts or disable other monitors.
        # Do not log exception contents from upstream services.
        print(f"{name} {direction} check unavailable ({type(exc).__name__}); will retry")
        return "Unavailable"

    change = (price - close) / close * Decimal("100")
    magnitude = -change if direction == "decline" else change
    print(f"{name}: {magnitude:.2f}% {direction} vs previous close")
    if magnitude < threshold:
        return "Operational"

    icon = "🔴" if direction == "decline" else "🟢"
    sign = "-" if direction == "decline" else "+"
    message = (
        f"{icon} <b>{name} DAILY {direction.upper()} ALERT</b>\n\n"
        f"{name} Price: <b>${price:.2f}</b> CAD\n"
        f"Previous Close: <b>${close:.2f}</b> CAD\n"
        f"Daily Change: <b>{change:+.2f}%</b>\n"
        f"Alert threshold: <b>{sign}{threshold:f}%</b>\n\n"
        f"Quote: {timestamp:%I:%M %p} ET\n\n"
        f"🕒 Checked: {now:%Y-%m-%d %I:%M %p} ET"
    )
    send(message)
    state[key] = today
    save(state)
    return "Alert sent"
