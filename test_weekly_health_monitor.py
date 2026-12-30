"""Offline tests for weekly health coverage and delivery."""
import unittest
from datetime import datetime, date, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo
import weekly_health as health

TZ = ZoneInfo("America/Toronto")
MONDAY = date(2026, 12, 28)
FRIDAY = MONDAY + timedelta(days=4)

def when(day, hour=12, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)

class WeeklyHealthTests(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.save = Mock()
        self.send = Mock()
        self.enabled = {"gold", "mnt_nav", "qqc_decline", "vfv_ath", "vfv_report", "qqc_health"}
        self.market_days = [MONDAY + timedelta(days=i) for i in range(5)]
        self.calendar = Mock(side_effect=lambda start, end: self.market_days)

    def record(self, day, **overrides):
        results = {name: True for name in self.enabled}
        results.update(overrides)
        health.record_day(self.state, when(day), results, self.save)

    def report(self, day=FRIDAY, hour=15, minute=30):
        return health.send_if_due(self.state, when(day, hour, minute), self.enabled,
                                  self.calendar, self.send, self.save)

    def test_success_statuses(self):
        for value in ("Operational", "Alert sent", "Alert already sent"):
            self.assertTrue(health.successful(value))
        for value in ("Unavailable", "Waiting for fresh quotes", "Market closed", None, False):
            self.assertFalse(health.successful(value))

    def test_recovery_and_deduplicated_save(self):
        self.record(MONDAY, gold=False)
        self.record(MONDAY)
        count = self.save.call_count
        self.record(MONDAY, gold=False)
        self.assertEqual(self.save.call_count, count)
        self.assertTrue(self.state[health.KEY]["days"][MONDAY.isoformat()]["gold"])

    def test_friday_once_and_no_extra_checks(self):
        for day in self.market_days:
            self.record(day)
        self.assertFalse(self.report(FRIDAY, 15, 29))
        self.assertFalse(self.report(MONDAY, 16))
        self.calendar.assert_not_called()
        self.assertTrue(self.report())
        self.assertFalse(self.report(FRIDAY, 15, 35))
        self.send.assert_called_once()
        text = self.send.call_args.args[0]
        self.assertIn("MNT vs ZGLD: <b>5/5</b>", text)
        self.assertIn("QQC decline: <b>5/5</b>", text)
        self.assertIn("<b>HEALTHY</b>", text)
        self.assertNotIn("XCHP", text)

    def test_invalid_and_missing_trading_days(self):
        self.record(MONDAY, mnt_nav=False)
        # Tuesday: scheduler never ran. Wednesday: QQC data was unavailable all day.
        self.record(MONDAY + timedelta(days=2), qqc_health=False)
        self.record(MONDAY + timedelta(days=3))
        self.record(FRIDAY)
        self.assertTrue(self.report())
        text = self.send.call_args.args[0]
        self.assertIn("MNT vs iNAV: <b>3/5</b>", text)
        self.assertIn("QQC health report: <b>3/5</b>", text)
        self.assertIn("No valid check: Dec 28, Dec 29", text)
        self.assertIn("<b>REVIEW NEEDED</b>", text)

    def test_holiday_and_partial_week(self):
        self.market_days = self.market_days[:-1]  # Friday closed
        self.record(MONDAY + timedelta(days=2))
        self.record(MONDAY + timedelta(days=3))
        self.assertTrue(self.report())
        text = self.send.call_args.args[0]
        self.assertIn("Tracking started: Dec 30 (partial week)", text)
        self.assertIn("MNT vs ZGLD: <b>2/2</b>", text)

    def test_failed_send_can_retry(self):
        self.record(MONDAY)
        self.send.side_effect = RuntimeError("Telegram unavailable")
        with self.assertRaises(RuntimeError):
            self.report()
        self.assertNotIn("last_sent", self.state[health.KEY])
        self.send.side_effect = None
        self.assertTrue(self.report(FRIDAY, 15, 35))
        self.assertEqual(self.state[health.KEY]["last_sent"], MONDAY.isoformat())

    def test_disabled_optional_monitor_is_not_a_failure(self):
        self.record(MONDAY, xchp_decline=True)
        for day in self.market_days[1:]:
            self.record(day)
        self.report()
        text = self.send.call_args.args[0]
        self.assertIn("XCHP decline: <b>1/1</b>", text)
        self.assertIn("<b>HEALTHY</b>", text)

    def test_retention(self):
        self.record(MONDAY)
        self.record(MONDAY + timedelta(days=30))
        self.assertNotIn(MONDAY.isoformat(), self.state[health.KEY]["days"])

if __name__ == "__main__":
    unittest.main()
