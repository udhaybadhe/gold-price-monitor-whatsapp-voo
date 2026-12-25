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
    gold_unavailable=False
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

    def fake_price(symbol, *args):

        label = (
            now - timedelta(minutes=15)
        ).strftime("%I:%M %p ET")

        if symbol == m.VFV_SYMBOL:
            return Decimal(str(current)), label

        if symbol == m.GOLD_SYMBOL_1:

            if gold_unavailable:
                raise ValueError("Price unavailable")

            return Decimal("62.07"), label

        return Decimal("65.78"), label

    status = (
        "Skipped - stale or unavailable quotes"
        if gold_unavailable
        else "Operational"
    )

    with patch.object(m.yf, "Ticker") as ticker:

        ticker.return_value.history.return_value = history

        with patch.object(
            m, "report_price",
            side_effect=fake_price
        ):

            m.report({}, now, session, status)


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
# RUN ALL NOTIFICATION SAMPLES
# =====================================

def main():

    with (
        patch.object(
            m, "send_telegram",
            side_effect=send_sample
        ),
        patch.object(m, "save_state")
    ):

        # 1. VFV morning report
        sample_vfv(at(10, 0))

        # 2. VFV afternoon + gold prices
        sample_vfv(at(12, 30))

        # 3. Daily NAV report
        sample_nav(at(12, 30))

        # 4. MNT above ZGLD
        sample_gold()

        # 5. NAV premium above 3%
        sample_nav(at(11, 15), "65.00")

        # 6. NAV discount below -2%
        sample_nav(at(11, 15), "60.00")

        # 7. Combined premium + daily NAV
        sample_nav(at(12, 30), "65.00")

        # 8. VFV mild decline
        sample_vfv(at(10, 0), drawdown=6.25)

        # 9. VFV significant decline
        sample_vfv(at(10, 0), drawdown=12.50)

        # 10. VFV major decline
        sample_vfv(at(10, 0), drawdown=20.15)

        # 11. VFV new all-time high
        sample_vfv(at(10, 0), new_high=True)

        # 12. VFV morning unavailable
        sample_vfv(at(10, 0), unavailable=True)

        # 13. VFV afternoon unavailable
        sample_vfv(at(12, 30), unavailable=True)

        # 14. Gold price unavailable
        sample_vfv(at(12, 30), gold_unavailable=True)

        # 15. iNAV is N/A
        sample_nav(
            at(12, 30),
            error="Mint CAD iNAV value is N/A or invalid"
        )

        # 16. iNAV stale
        sample_nav(
            at(12, 30),
            error="Mint iNAV is older than 90 minutes"
        )

        # 17. TSX holiday
        sample_holiday()

        # 18. Telegram connectivity test
        with patch.dict(
            os.environ,
            {"TEST_MODE": "true"}
        ):

            m.main()

    print("All 18 notification samples sent.")


if __name__ == "__main__":

    main()
