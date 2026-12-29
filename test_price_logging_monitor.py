"""Tests for independent QQC and VFV workflow price logging."""
import io
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from unittest.mock import patch, call

import pandas as pd
from test_inav_monitor import DAY, monitor, session_for


class ETFPriceLoggingTests(unittest.TestCase):
    def test_logs_current_qqc_and_vfv_prices_in_standard_format(self):
        session = session_for(DAY)
        data = pd.DataFrame({"Close": [123.45]}, index=pd.DatetimeIndex([DAY]))
        output = io.StringIO()
        with patch.object(monitor, "datetime") as clock, patch.object(monitor.yf, "Ticker") as ticker, redirect_stdout(output):
            clock.now.return_value = DAY
            ticker.return_value.history.return_value = data
            monitor.log_remaining_etf_prices(DAY, session, {}, False)
        self.assertIn("QQC.TO: $123.45 at ", output.getvalue())
        self.assertIn("VFV.TO: $123.45 at ", output.getvalue())
        self.assertEqual(ticker.call_args_list, [call("QQC.TO"), call("VFV.TO")])

    def test_no_duplicate_fetch_when_alert_or_report_already_logged_price(self):
        with patch.object(monitor, "get_price") as price:
            monitor.log_remaining_etf_prices(DAY, session_for(DAY),
                {"QQC.TO": (Decimal("120"), Decimal("123"), DAY)}, True)
            price.assert_not_called()

    def test_closed_session_and_failures_are_safe(self):
        with patch.object(monitor, "get_price", side_effect=ValueError("unavailable")) as price:
            monitor.log_remaining_etf_prices(DAY.replace(hour=17), session_for(DAY), {}, False)
            price.assert_not_called()
            output = io.StringIO()
            with redirect_stdout(output):
                monitor.log_remaining_etf_prices(DAY, session_for(DAY), {}, False)
            self.assertEqual(price.call_count, 2)
            self.assertIn("QQC.TO: price unavailable", output.getvalue())
            self.assertIn("VFV.TO: price unavailable", output.getvalue())
