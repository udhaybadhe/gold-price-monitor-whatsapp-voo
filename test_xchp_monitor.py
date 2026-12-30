"""Verify XCHP monitor wiring and state validation."""
import os
import unittest
from decimal import Decimal
from unittest.mock import patch

from test_inav_monitor import DAY, monitor, session_for


class XCHPIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(monitor, "log_remaining_etf_prices"))
        self.enterContext(patch.object(monitor, "vfv_ath", return_value="Operational"))
        self.enterContext(patch.object(monitor, "save_state"))

    def test_main_uses_yaml_threshold(self):
        state = {}
        session = session_for(DAY)
        with (
            patch.dict(os.environ, {"TEST_MODE": "false", "XCHP_DECLINE_PCT": "7.25", "XCHP_ALERT_ENABLED": "true", "QQC_ALERT_ENABLED": "false"}),
            patch.object(monitor, "datetime") as clock,
            patch.object(monitor, "market_session", return_value=session),
            patch.object(monitor, "load_state", return_value=state),
            patch.object(monitor, "gold"),
            patch.object(monitor, "mnt_nav"),
            patch.object(monitor, "report"),
            patch.object(monitor.RunPriceHistory, "persist"),
            patch.object(monitor, "daily_decline") as decline,
        ):
            clock.now.return_value = DAY
            monitor.main()
        calls = [call for call in decline.call_args_list if call.args[0] == "XCHP.TO"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].args, ("XCHP.TO", Decimal("7.25"), state, DAY, session))

    def test_missing_threshold_does_not_use_a_fallback(self):
        with (
            patch.dict(os.environ, {"TEST_MODE": "false", "XCHP_ALERT_ENABLED": "true", "QQC_ALERT_ENABLED": "false"}),
            patch.object(monitor, "datetime") as clock,
            patch.object(monitor, "market_session", return_value=session_for(DAY)),
            patch.object(monitor, "load_state", return_value={}),
            patch.object(monitor, "gold"),
            patch.object(monitor, "mnt_nav"),
            patch.object(monitor, "report") as report,
            patch.object(monitor.RunPriceHistory, "persist"),
            patch.object(monitor, "daily_decline") as decline,
        ):
            os.environ.pop("XCHP_DECLINE_PCT", None)
            clock.now.return_value = DAY
            with self.assertRaises(SystemExit) as err:
                monitor.main()
            self.assertEqual(err.exception.code, 1)
            self.assertFalse(any(c.args[0] == "XCHP.TO" for c in decline.call_args_list))
            report.assert_called_once()

    def test_bad_alert_state_rejected(self):
        with self.assertRaises(RuntimeError):
            monitor.validate_state({"xchp_decline_alert_last_sent": "bad date"})
        monitor.validate_state({"xchp_decline_alert_last_sent": "2026-12-29"})
