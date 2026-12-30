"""Check the real Mint iNAV page and send a Telegram diagnostic.

Run within TSX market hours: python test_inav_live.py
This manual test never reads or changes state.json. On a holiday or
weekend the Mint normally displays N/A, and the test reports that.
"""
from datetime import datetime
from decimal import Decimal
from html import escape
from pathlib import Path
import re


def live_thresholds(workflow=None):
    """Read the two static quoted percent values from the production workflow.

    Keep the existing YAML as the single source of truth. Reject missing,
    duplicate or non-numeric settings rather than guessing a threshold.
    """
    if workflow is None:
        workflow = Path(__file__).parent / ".github" / "workflows" / "monitor.yml"
    lines = workflow.read_text(encoding="utf-8").splitlines()
    values = []
    for name in ("MNT_PREMIUM_PCT", "MNT_DISCOUNT_PCT"):
        candidates = [line for line in lines if re.match(rf"^\s+{name}\s*:", line)]
        if len(candidates) != 1:
            raise ValueError(f"Expected one production setting for {name}")
        match = re.fullmatch(rf'\s+{name}\s*:\s*"([0-9]+(?:\.[0-9]+)?)"\s*(?:#.*)?', candidates[0])
        if match is None or Decimal(match[1]) <= 0:
            raise ValueError(f"Invalid production setting for {name}")
        values.append(Decimal(match[1]))
    return tuple(values)


def live_nav_test():
    import monitor

    prefix = "🧪 LIVE TEST\n\n"
    suffix = "\nTEST ONLY — state.json unchanged."
    now = datetime.now(monitor.TIMEZONE)
    nav = stamp = None
    reason = None
    market_closed = False

    try:
        nav_data = monitor.fetch_mnt_inav()
        nav, stamp = nav_data
        session = monitor.market_session(now)
        if session.empty or not (
            session.iloc[0]["market_open"] <= now < session.iloc[0]["market_close"]
        ):
            market_closed = True
            reason = "Market closed — no valid intraday comparison."
        else:
            percentage, price, nav, stamp, quote = monitor.get_mnt_nav(
                now, session, nav_data=nav_data,
                clock=lambda: datetime.now(monitor.TIMEZONE)
            )
            status = monitor.mnt_nav_status(percentage, *live_thresholds())
            message = monitor.format_mnt_nav(
                percentage, price, nav, stamp, quote,
                datetime.now(monitor.TIMEZONE), status
            )
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__

    if reason is not None:
        lines = ["⚠️ <b>MNT NAV CHECK</b>", ""]
        if nav is None and reason in (
            "Mint CAD intraday iNAV data unavailable",
            "Mint CAD iNAV value is N/A or invalid",
        ):
            lines.append("iNAV: <b>N/A</b>")
        elif nav is not None:
            lines.append(f"iNAV: <b>${nav:.2f}</b> CAD")
        if len(lines) > 2:
            lines.append("")
        if market_closed:
            lines.append(reason)
        else:
            lines.extend([
                "MNT price or intraday iNAV unavailable for comparison.",
                f"Reason: {escape(reason)}"
            ])
        if stamp is not None:
            lines.extend(["", f"iNAV row time: {stamp:%I:%M %p} ET"])
        elif nav is not None:
            lines.extend(["", "iNAV age unverified."])
        lines.extend(["", f"🕒 Checked: {datetime.now(monitor.TIMEZONE):%Y-%m-%d %I:%M %p} ET"])
        message = "\n".join(lines)

    message = prefix + message + suffix
    print(message.replace("<b>", "").replace("</b>", ""))
    monitor.send_telegram(message)


if __name__ == "__main__":
    live_nav_test()
