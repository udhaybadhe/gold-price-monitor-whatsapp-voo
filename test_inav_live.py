"""Check the real Mint iNAV page and send a Telegram diagnostic.

Run within TSX market hours: python test_inav_live.py
This manual test never reads or changes state.json. On a holiday or
weekend the Mint normally displays N/A, and the test reports that.
"""
from datetime import datetime
from html import escape


def live_nav_test():
    import monitor

    lines = ["🧪 <b>MNT iNAV LIVE TEST</b>", ""]
    now = datetime.now(monitor.TIMEZONE)
    nav_data = None
    quote = None

    try:
        # Always display the fetched iNAV and whether its age is known.
        nav_data = monitor.fetch_mnt_inav()
        nav, stamp = nav_data
        lines.append(f"Mint iNAV: <b>${nav:.2f}</b> CAD")

        session = monitor.market_session(now)
        if session.empty or not (
            session.iloc[0]["market_open"] <= now < session.iloc[0]["market_close"]
        ):
            lines.append("Market closed — no valid intraday comparison.")
        else:
            percentage, price, nav, stamp, quote = monitor.get_mnt_nav(
                now, session, nav_data=nav_data
            )
            lines.extend([
                f"MNT Price: <b>${price:.2f}</b> CAD",
                f"Premium/Discount: <b>{percentage:+.2f}%</b>"
            ])
    except Exception as exc:
        if nav_data is None:
            lines.append("Mint iNAV: <b>N/A</b>")
        lines.append("⚠️ Could not calculate a valid intraday comparison.")
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        lines.append(f"Reason: {escape(reason)}")

    # Display source timestamps together, below the comparison or diagnostic.
    if nav_data is not None:
        if stamp is None:
            lines.append("iNAV timestamp unavailable (age unverified).")
        else:
            lines.append(f"iNAV quote: {stamp:%Y-%m-%d %I:%M %p} ET")
    if quote is not None:
        lines.append(f"MNT quote: {quote:%Y-%m-%d %I:%M %p} ET")

    lines.extend([
        "",
        "Sources: Royal Canadian Mint / Yahoo Finance",
        f"Checked: {datetime.now(monitor.TIMEZONE):%Y-%m-%d %I:%M %p} ET",
        "TEST ONLY — state.json unchanged."
    ])
    message = "\n".join(lines)
    print(message.replace("<b>", "").replace("</b>", ""))
    monitor.send_telegram(message)


if __name__ == "__main__":
    live_nav_test()
