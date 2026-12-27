"""Offline tests for daily-decline quote validation and notification logic."""
import unittest
from datetime import datetime, timedelta
from decimal import Decimal as D
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pandas as pd

from daily_decline import daily_decline
from threshold_config import read_percent
from unittest.mock import patch
import os


class DailyDeclineTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 29, 12, 0, tzinfo=ZoneInfo("America/Toronto"))
        self.session = self.make_session(self.now)
        self.calendar = Mock()
        self.calendar.return_value.schedule.return_value = pd.DataFrame(
            {"market_close": [self.now - timedelta(days=1)]},
            index=pd.DatetimeIndex(["2026-12-28"])
        )
        self.ticker = Mock()
        self.ticker.return_value.history.return_value = pd.DataFrame(
            {"Close": [100, 80]}, index=pd.DatetimeIndex(
                ["2026-12-28", "2026-12-29"], tz="America/Toronto"
            )
        )
        self.price = Mock(return_value=(D("98"), self.now))
        self.send = Mock()
        self.save = Mock()
        self.state = {}

    def make_session(self, now):
        return pd.DataFrame([{"market_open": now.replace(hour=9, minute=30),
                              "market_close": now.replace(hour=16, minute=0)}])

    def run_check(self, symbol="QQC.TO", limit="2", now=None, session=None):
        return daily_decline(
            symbol, D(limit), self.state, now or self.now,
            self.session if session is None else session,
            get_price=self.price, ticker_factory=self.ticker,
            calendar_factory=self.calendar, send=self.send, save=self.save
        )

    def test_inclusive_boundaries_and_independent_once_daily_alerts(self):
        self.price.return_value = D("98.01"), self.now
        self.run_check()
        self.send.assert_not_called()
        self.price.return_value = D("98"), self.now
        self.run_check()
        self.run_check()
        self.price.return_value = D("95.01"), self.now
        self.run_check("XCHP.TO", "5")
        self.assertEqual(self.send.call_count, 1)
        self.price.return_value = D("95"), self.now
        self.run_check("XCHP.TO", "5")
        self.run_check("XCHP.TO", "5")
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("QQC DAILY DECLINE ALERT", self.send.call_args_list[0].args[0])
        self.assertIn("-2.00%", self.send.call_args_list[0].args[0])
        self.assertIn("XCHP DAILY DECLINE ALERT", self.send.call_args_list[1].args[0])
        self.assertIn("-5.00%", self.send.call_args_list[1].args[0])
        self.assertEqual(self.state, {"qqc_decline_alert_last_sent": "2026-12-29",
                                     "xchp_decline_alert_last_sent": "2026-12-29"})

    def test_larger_decline_triggers_and_next_day_resets(self):
        self.price.return_value = D("93"), self.now
        self.run_check("XCHP.TO", "5")
        tomorrow = self.now + timedelta(days=1)
        self.price.return_value = D("75"), tomorrow
        self.calendar.return_value.schedule.return_value.index = pd.DatetimeIndex(["2026-12-29"])
        self.run_check("XCHP.TO", "5", tomorrow, self.make_session(tomorrow))
        self.assertEqual(self.send.call_count, 2)

    def test_previous_session_not_today_partial_or_stale(self):
        self.calendar.return_value.schedule.return_value.index = pd.DatetimeIndex(["2026-12-24"])
        self.assertEqual(self.run_check(), "Unavailable")
        self.send.assert_not_called()
        self.ticker.return_value.history.return_value.index = pd.DatetimeIndex(
            ["2026-12-24", "2026-12-29"], tz="America/Toronto")
        self.assertEqual(self.run_check(), "Alert sent")
        self.assertIn("Previous Close: <b>$100.00", self.send.call_args.args[0])

    def test_unavailable_stale_future_and_closed(self):
        for value in [(D("98"), self.now - timedelta(minutes=91)),
                      (D("98"), self.now + timedelta(minutes=2)),
                      (D("NaN"), self.now),
                      (D("98"), self.now - timedelta(days=1))]:
            self.price.return_value = value
            self.assertEqual(self.run_check(), "Unavailable")
        self.price.side_effect = RuntimeError("Yahoo unavailable")
        self.run_check()
        self.assertEqual(self.run_check(now=self.now.replace(hour=16)), "Market closed")
        self.send.assert_not_called()
        self.assertEqual(self.state, {})

    def test_delivery_failure_does_not_mark_alert_sent(self):
        self.send.side_effect = RuntimeError("Telegram unavailable")
        with self.assertRaises(RuntimeError):
            self.run_check()
        self.assertEqual(self.state, {})
        self.save.assert_not_called()
        self.send.side_effect = None
        self.assertEqual(self.run_check(), "Alert sent")

    def test_configurable_threshold(self):
        with patch.dict(os.environ, {"STOCK_TEST_PCT": "3.5"}):
            self.assertEqual(read_percent("STOCK_TEST_PCT", "2"), D("3.5"))
            self.assertEqual(self.run_check(limit="3.5"), "Operational")
            self.send.assert_not_called()
        for invalid in ("", "0", "-1", "NaN", "Infinity", "bad"):
            with patch.dict(os.environ, {"STOCK_TEST_PCT": invalid}):
                with self.assertRaises(ValueError):
                    read_percent("STOCK_TEST_PCT", "2")
