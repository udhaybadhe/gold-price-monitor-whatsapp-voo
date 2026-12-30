import os
import time
import pandas as pd
import monitor as m

from decimal import Decimal
from datetime import datetime, timedelta
from unittest.mock import patch


def at(hour, minute):

    return datetime(
        2026, 12, 29, hour, minute,
        tzinfo=m.TIMEZONE
    )


session = pd.DataFrame([{
    "market_open": at(9, 30),
    "market_close": at(16, 0)
}])


original_send = m.send_telegram


def send_sample(message):

    original_send(
        "🧪 SAMPLE NOTIFICATION\n\n" + message
    )

    time.sleep(2)


# =====================================
# VFV REPORT SAMPLES
# =====================================

def sample_vfv(
    now,
    drawdown=4.26,
    new_high=False,
    unavailable=False,
    gold_unavailable=False,
    nav_status="Operational",
    qqc_unavailable=False
):

    current = 101 if new_high else 100 - drawdown

    history = pd.DataFrame(
        {
            "High": [100, 101 if new_high else 100],
            "Close": [99, current]
        },
        index=pd.DatetimeIndex([
            at(0, 0) - timedelta(days=1),
            at(0, 0)
        ])
    )

    if unavailable:
        history = history.iloc[:0]

    qqc_history = pd.DataFrame(
        {"High": [100, 99], "Close": [95, 87.65]},
        index=history.index if not unavailable else pd.DatetimeIndex([at(0, 0) - timedelta(days=1), at(0, 0)])
    )

    if qqc_unavailable:
        qqc_history = qqc_history.iloc[:0]

    def fake_price(symbol, *args):

        label = (
            now - timedelta(minutes=15)
        ).strftime("%I:%M %p ET")

        if symbol == m.VFV_SYMBOL:
            return Decimal(str(current)), label

        if symbol == m.QQC_SYMBOL:
            return Decimal("87.65"), label

        raise AssertionError(f"Unexpected price request in ETF report: {symbol}")

    status = (
        "Skipped - stale or unavailable quotes"
        if gold_unavailable
        else "Operational"
    )

    with patch.object(m.yf, "Ticker") as ticker:

        def fake_ticker(symbol):
            from types import SimpleNamespace
            return SimpleNamespace(history=lambda **kwargs: qqc_history if symbol == m.QQC_SYMBOL else history)

        ticker.side_effect = fake_ticker

        with patch.object(
            m, "report_price",
            side_effect=fake_price
        ):

            m.report({}, now, session, status, nav_status)


def sample_vfv_ath():
    now = at(14, 0)
    with patch.object(m, "etf_drawdown", return_value=(0.0, 163.00, 162.45, "01:55 PM ET")):
        m.vfv_ath({}, now, session)


# =====================================
# MNT NAV SAMPLES
# =====================================

def sample_nav(now, price="62.07", error=None):

    nav = Decimal("62.80")
    price = Decimal(price)

    if error:

        with patch.object(
            m, "get_mnt_nav",
            side_effect=ValueError(error)
        ):

            m.mnt_nav({}, now, session)

        return

    premium = m.calculate_nav_difference(
        price, nav
    )

    with patch.object(
        m, "get_mnt_nav",
        return_value=(
            premium,
            price,
            nav,
            now - timedelta(minutes=4),
            now - timedelta(minutes=15)
        )
    ):

        m.mnt_nav({}, now, session)


# =====================================
# GOLD CROSSOVER SAMPLE
# =====================================

def sample_gold():

    now = at(11, 15)

    with patch.object(
        m, "get_price",
        side_effect=[
            (Decimal("66.50"), at(11, 0)),
            (Decimal("65.78"), at(11, 0))
        ]
    ):

        m.gold({}, now, session)


# =====================================
# HOLIDAY SAMPLE
# =====================================

def sample_holiday():

    holiday = datetime(
        2026, 12, 25, 10, 0,
        tzinfo=m.TIMEZONE
    )

    with (
        patch.object(m, "datetime") as clock,
        patch.object(m, "market_open", return_value=True),
        patch.object(
            m, "market_session",
            return_value=pd.DataFrame()
        ),
        patch.object(m, "load_state", return_value={}),
        patch.dict(os.environ, {"TEST_MODE": "false"})
    ):

        clock.now.return_value = holiday

        m.main()


# =====================================
# WEEKLY MONITOR HEALTH SAMPLE
# =====================================
def sample_weekly():
    """Send one realistic weekly warning using isolated, simulated coverage."""
    monday = datetime(2026, 12, 14, 12, 0, tzinfo=m.TIMEZONE)
    enabled = {"gold", "mnt_nav", "qqc_decline", "vfv_ath", "vfv_report", "qqc_health"}
    state = {}
    dates = []
    for offset in range(5):
        day = monday + timedelta(days=offset)
        results = {name: True for name in enabled}
        if offset == 1:
            results["gold"] = False
        m.weekly_health.record_day(state, day, results, m.save_state)
        dates.append(day.date())

    friday = (monday + timedelta(days=4)).replace(hour=15, minute=30)
    m.weekly_health.send_if_due(
        state, friday, enabled, lambda start, end: dates, m.send_telegram, m.save_state
    )


# =====================================
# RUN ALL NOTIFICATION SAMPLES
# =====================================

def main(sample_mode="all"):

    if sample_mode not in ("all", "health", "weekly"):
        raise ValueError("Unknown sample mode")

    with (
        patch.object(
            m, "send_telegram",
            side_effect=send_sample
        ),
        patch.object(m, "save_state"),
        patch.object(m.RunPriceHistory, "persist"),
        # Simulated thresholds keep all sample messages deterministic; not production config.
        patch.dict(os.environ, {
            "GOLD_CROSSOVER_ALERT_ENABLED": "true",
            "MNT_NAV_ALERT_ENABLED": "true",
            "MNT_PREMIUM_PCT": "3",
            "MNT_DISCOUNT_PCT": "3"
        })
    ):

        if sample_mode == "health":
            sample_vfv(at(12, 0), drawdown=20.15)
            print("One ETF health sample sent.")
            return

        if sample_mode == "weekly":
            sample_weekly()
            print("One weekly monitor health sample sent.")
            return

        # 1. VFV daily report (no gold price summary)
        sample_vfv(at(12, 0))

        # 2. VFV daily report with MNT NAV unavailable
        sample_vfv(at(12, 0), nav_status="Unavailable - Mint CAD iNAV value is N/A or invalid")

        # 3. MNT above ZGLD
        sample_gold()

        # 4. NAV premium above 3%
        sample_nav(at(11, 15), "65.00")

        # 5. NAV discount below -3%
        sample_nav(at(11, 15), "60.00")

        # 6. Premium alert at noon (same format as other threshold alerts)
        sample_nav(at(12, 0), "65.00")

        # 7. VFV mild decline
        sample_vfv(at(12, 0), drawdown=6.25)

        # 8. VFV significant decline
        sample_vfv(at(12, 0), drawdown=12.50)

        # 9. VFV major decline
        sample_vfv(at(12, 0), drawdown=17.50)

        # 10. VFV severe decline
        sample_vfv(at(12, 0), drawdown=20.15)

        # 11. Standalone VFV all-time-high notification (no QQC section)
        sample_vfv_ath()

        # 12. VFV daily report unavailable
        sample_vfv(at(12, 0), unavailable=True)

        # 13. VFV daily report with gold monitor unavailable
        sample_vfv(at(12, 0), gold_unavailable=True)

        # 14. iNAV is N/A
        sample_nav(
            at(12, 0),
            error="Mint CAD iNAV value is N/A or invalid"
        )

        # 15. iNAV stale
        sample_nav(
            at(12, 0),
            error=f"Mint iNAV is older than {m.NAV_MAX_AGE} minutes"
        )

        # 16. TSX holiday
        sample_holiday()

        # 17. Telegram connectivity test
        with patch.dict(
            os.environ,
            {"TEST_MODE": "true"}
        ):

            m.main()

    print("All 17 notification samples sent.")


if __name__ == "__main__":

    main(os.getenv("SAMPLE_MODE", "all"))
