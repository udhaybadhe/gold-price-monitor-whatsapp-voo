"""Offline tests for independent ETF increase settings and state."""
import os
import unittest
from decimal import Decimal
from unittest.mock import patch

from test_inav_monitor import DAY, monitor, session_for


class IncreaseIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(monitor, "log_remaining_etf_prices"))
        self.enterContext(patch.object(monitor, "vfv_ath", return_value="Operational"))
        self.enterContext(patch.object(monitor, "save_state"))

    def test_increase_settings_and_independent_switches(self):
        for qqc_enabled, xchp_enabled in ((True, True), (True, False), (False, True), (False, False)):
            with (
                self.subTest(qqc_enabled=qqc_enabled, xchp_enabled=xchp_enabled),
                patch.dict(os.environ, {
                    "TEST_MODE": "false",
                    "QQC_ALERT_ENABLED": "false", "XCHP_ALERT_ENABLED": "false",
                    "QQC_INCREASE_ALERT_ENABLED": str(qqc_enabled).lower(),
                    "XCHP_INCREASE_ALERT_ENABLED": str(xchp_enabled).lower(),
                    "QQC_INCREASE_PCT": "2.75", "XCHP_INCREASE_PCT": "8.25",
                }),
                patch.object(monitor, "datetime") as clock,
                patch.object(monitor, "market_session", return_value=session_for(DAY)),
                patch.object(monitor, "load_state", return_value={}),
                patch.object(monitor, "gold"),
                patch.object(monitor, "mnt_nav"),
                patch.object(monitor, "report"),
                patch.object(monitor.RunPriceHistory, "persist"),
                patch.object(monitor, "daily_decline") as decline,
                patch.object(monitor, "daily_increase") as increase,
            ):
                clock.now.return_value = DAY
                monitor.main()
                decline.assert_not_called()
                expected = []
                if qqc_enabled:
                    expected.append(("QQC.TO", Decimal("2.75")))
                if xchp_enabled:
                    expected.append(("XCHP.TO", Decimal("8.25")))
                self.assertEqual([call.args[:2] for call in increase.call_args_list], expected)

    def test_missing_threshold_does_not_stop_other_alert(self):
        with (
            patch.dict(os.environ, {
                "TEST_MODE": "false",
                "QQC_ALERT_ENABLED": "false", "XCHP_ALERT_ENABLED": "false",
                "QQC_INCREASE_ALERT_ENABLED": "true", "XCHP_INCREASE_ALERT_ENABLED": "true",
                "XCHP_INCREASE_PCT": "8.25",
            }),
            patch.object(monitor, "datetime") as clock,
            patch.object(monitor, "market_session", return_value=session_for(DAY)),
            patch.object(monitor, "load_state", return_value={}),
            patch.object(monitor, "gold"),
            patch.object(monitor, "mnt_nav"),
            patch.object(monitor, "report") as report,
            patch.object(monitor.RunPriceHistory, "persist"),
            patch.object(monitor, "daily_increase") as increase,
        ):
            os.environ.pop("QQC_INCREASE_PCT", None)
            clock.now.return_value = DAY
            with self.assertRaises(SystemExit):
                monitor.main()
            self.assertEqual([call.args[:2] for call in increase.call_args_list],
                             [("XCHP.TO", Decimal("8.25"))])
            report.assert_called_once()

    def test_increase_state_validation(self):
        for name in ("qqc", "xchp"):
            key = f"{name}_increase_alert_last_sent"
            with self.assertRaises(RuntimeError):
                monitor.validate_state({key: "invalid"})
            monitor.validate_state({key: "2026-12-29"})
