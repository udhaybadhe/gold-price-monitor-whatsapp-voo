"""Offline notification layout tests for the manual iNAV diagnostic."""
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import test_inav_live


class LiveNavMessageTests(unittest.TestCase):
    def setUp(self):
        tz = ZoneInfo("America/Toronto")
        self.now = datetime(2026, 12, 29, 10, 19, tzinfo=tz)
        self.stamp = self.now - timedelta(minutes=1)
        self.quote = self.now - timedelta(minutes=6)
        self.monitor = SimpleNamespace(
            TIMEZONE=tz,
            fetch_mnt_inav=Mock(return_value=(Decimal("53.18"), self.stamp)),
            market_session=Mock(return_value=SimpleNamespace(empty=False, iloc=[{
                "market_open": self.now.replace(hour=9, minute=30),
                "market_close": self.now.replace(hour=16, minute=0),
            }])),
            get_mnt_nav=Mock(return_value=(Decimal("-2.84"), Decimal("51.67"),
                                           Decimal("53.18"), self.stamp, self.quote)),
            send_telegram=Mock(),
        )
        self.enterContext(patch.dict("sys.modules", {"monitor": self.monitor}))
        clock = self.enterContext(patch.object(test_inav_live, "datetime"))
        clock.now.return_value = self.now

    def message(self):
        test_inav_live.live_nav_test()
        self.monitor.send_telegram.assert_called_once()
        return self.monitor.send_telegram.call_args.args[0]

    def test_timestamps_follow_prices_and_percentage(self):
        message = self.message()
        expected = [
            "Mint iNAV: <b>$53.18</b> CAD",
            "MNT Price: <b>$51.67</b> CAD",
            "Premium/Discount: <b>-2.84%</b>",
            "iNAV quote: 2026-12-29 10:18 AM ET",
            "MNT quote: 2026-12-29 10:13 AM ET",
        ]
        self.assertIn("\n".join(expected), message)

    def test_unavailable_inav_has_no_invented_comparison(self):
        self.monitor.fetch_mnt_inav.side_effect = ValueError("Mint CAD iNAV value is N/A or invalid")
        message = self.message()
        self.assertIn("Mint iNAV: <b>N/A</b>", message)
        self.assertIn("Reason: Mint CAD iNAV value is N/A or invalid", message)
        self.assertNotIn("Premium/Discount:", message)
        self.assertNotIn("iNAV quote:", message)
        self.monitor.get_mnt_nav.assert_not_called()

    def test_comparison_failure_preserves_fetched_inav_timestamp(self):
        self.monitor.get_mnt_nav.side_effect = ValueError("Yahoo MNT price unavailable")
        message = self.message()
        self.assertIn("Mint iNAV: <b>$53.18</b> CAD", message)
        self.assertIn("iNAV quote: 2026-12-29 10:18 AM ET", message)
        self.assertNotIn("Mint iNAV: <b>N/A</b>", message)
        self.assertNotIn("Premium/Discount:", message)
