"""Offline regression tests for monitor.py.

Run: python -m unittest -v test_inav_monitor
All network calls and Telegram sends are mocked. No real state.json is touched.
"""
import csv
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# Fake credentials are only used for importing the module during offline tests.
with patch.dict(os.environ, {
    "TELEGRAM_BOT_TOKEN": "offline-test",
    "TELEGRAM_CHAT_ID": "offline-test",
    "TEST_MODE": "false"
}):
    import monitor

import pandas as pd
import price_history

D = Decimal
DAY = datetime(2026, 12, 29, 12, 30, tzinfo=monitor.TIMEZONE)


def session_for(now):
    return SimpleNamespace(
        empty=False,
        iloc=[{
            "market_open": now.replace(hour=9, minute=30, second=0, microsecond=0),
            "market_close": now.replace(hour=16, minute=0, second=0, microsecond=0)
        }]
    )


def mint_html(cad="$53.96", usd="$39.62", timestamp="2026-12-29 12:00 PM ET",
              cad_first=True, attached_timestamp=False):
    if cad_first:
        header = "<th>MNT ($CDN)</th><th>MNT.U ($US)</th>"
        cad_cell = f"<td>{cad}</td>"
        usd_cell = f"<td>{usd}</td>"
    else:
        header = "<th>MNT.U ($US)</th><th>MNT ($CDN)</th>"
        cad_cell = f"<td>{cad}</td>"
        usd_cell = f"<td>{usd}</td>"
    if timestamp is not None and attached_timestamp:
        cad_cell = f'<td data-inav-timestamp="{timestamp}">{cad}</td>'
    cells = cad_cell + usd_cell if cad_first else usd_cell + cad_cell
    stamp = ""
    if timestamp is not None and not attached_timestamp:
        times = f"<td>{timestamp}</td><td>N/A</td>" if cad_first else f"<td>N/A</td><td>{timestamp}</td>"
        stamp = f"<tr><td>iNAV as of</td>{times}</tr>"
    return f"""
    <table>
      <tr><td>Program Net Asset Value</td><td>$1,009,954,765 CAD</td></tr>
      <tr><td>ETRs Outstanding</td><td>18,716,872.00</td></tr>
    </table>
    <p>Calculated at 4:30 p.m. (Toronto time) as of 12/24/2026</p>
    <table>
      <tr><th></th>{header}</tr>
      <tr><td>Last Traded Price</td><td>$10.12</td><td>$13.45</td></tr>
      <tr><td>iNAV</td>{cells}</tr>
      <tr><td>Premium/Discount to iNAV</td><td>+99.99%</td><td>-99.99%</td></tr>
      <tr><td>Last Trade</td><td>2026-12-29 12:25 PM ET</td><td>N/A</td></tr>
      {stamp}
    </table>
    """


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(monitor, "log_remaining_etf_prices"))
        # Tests exercise known time boundaries regardless of temporary live configuration.
        self.enterContext(patch.object(monitor, "MAX_PRICE_AGE", 60))
        self.enterContext(patch.object(monitor, "MAX_TIME_DIFFERENCE", 30))
        self.enterContext(patch.object(monitor, "NAV_MAX_AGE", 60))
        self.state = {}
        # Standalone ETF alerts have their own offline test suite.
        self.enterContext(patch.object(monitor, "daily_decline"))
        self.session = session_for(DAY)
        self.send = self.enterContext(patch.object(monitor, "send_telegram"))
        self.save = self.enterContext(patch.object(monitor, "save_state"))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(price_history, "GOLD_HISTORY_FILE", folder / "gold.csv"))
        self.enterContext(patch.object(price_history, "NAV_HISTORY_FILE", folder / "nav.csv"))
        self.enterContext(patch.dict(os.environ, {
            "MNT_PREMIUM_PCT": "3", "MNT_DISCOUNT_PCT": "3",
            "XCHP_DECLINE_PCT": "7.25", "QQC_DECLINE_PCT": "7.25",
            "GOLD_CROSSOVER_ALERT_ENABLED": "true"
        }))
        # Fail closed if any test accidentally tries to use a real network.
        self.enterContext(patch.object(monitor.requests, "post", side_effect=AssertionError("Real HTTP blocked")))
        self.fetch = self.enterContext(patch.object(monitor.requests, "get", side_effect=AssertionError("Real HTTP blocked")))
        self.enterContext(patch.object(monitor.yf, "Ticker", side_effect=AssertionError("Real Yahoo lookup blocked")))

    def page(self, html):
        # Legacy HTML parser regressions: inject the parsed page as the NAV source.
        # Production HTTP/JSON retrieval is exercised independently below.
        self.enterContext(patch.object(monitor, "fetch_mnt_inav",
                                     side_effect=lambda: monitor.extract_mnt_inav(html)))

    def api(self, payload):
        self.fetch.side_effect = None
        self.fetch.return_value = SimpleNamespace(
            json=lambda **kwargs: payload, raise_for_status=lambda: None
        )

    def test_api_uses_cad_inav_and_its_own_utc_timestamp(self):
        self.api({
            "priceAlt": {"etrPrice": 51.62, "date": "2026-12-29T14:43:00Z"},
            "intradayAlt": {"etrPrice": D("53.17"), "date": "2026-12-29T15:11:37.2662111Z"},
            "intradayUsd": {"etrPrice": 36.97, "date": "2026-12-29T15:11:37Z"},
            "premiumAlt": {"etrPrice": -2.92, "date": "2026-12-29T15:11:37Z"},
        })
        nav, stamp = monitor.fetch_mnt_inav()
        self.assertEqual(nav, D("53.17"))
        self.assertEqual(stamp.isoformat(), "2026-12-29T10:11:37.266211-05:00")
        self.fetch.assert_called_once()
        self.assertEqual(self.fetch.call_args.args[0], monitor.MNT_INTRADAY_API_URL)
        self.assertEqual(self.fetch.call_args.kwargs["params"], {"metalExchange": "Tsx_Gold"})
        self.assertEqual(self.fetch.call_args.kwargs["timeout"], 20)

    def test_api_rejects_bad_cad_values_without_using_usd(self):
        for value in (None, True, "N/A", "53.17", 0, -1, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                monitor.extract_mnt_inav_json({
                    "intradayAlt": {"etrPrice": value, "date": "2026-12-29T15:11:37Z"},
                    "intradayUsd": {"etrPrice": 36.97, "date": "2026-12-29T15:11:37Z"},
                })
        for payload in (None, [], {}, {"intradayAlt": None}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                monitor.extract_mnt_inav_json(payload)

    def test_live_notification_shows_na_for_missing_cad_inav(self):
        from test_inav_live import live_nav_test
        for payload in ({"intradayAlt": None}, {}, {"intradayAlt": {"etrPrice": None}},
                        {"intradayAlt": {"etrPrice": "N/A"}}):
            with self.subTest(payload=payload):
                self.api(payload)
                self.send.reset_mock()
                live_nav_test()
                self.send.assert_called_once()
                message = self.send.call_args.args[0]
                self.assertIn("iNAV: <b>N/A</b>", message)
                self.assertIn("Reason: Mint CAD", message)
                self.assertNotIn("Premium/Discount:", message)
                self.assertIn("TEST ONLY — state.json unchanged.", message)
                self.save.assert_not_called()

    def test_live_notification_does_not_show_na_for_invalid_timestamp(self):
        from test_inav_live import live_nav_test
        self.api({"intradayAlt": {"etrPrice": 53.17, "date": None}})
        live_nav_test()
        message = self.send.call_args.args[0]
        self.assertNotIn("iNAV: <b>N/A</b>", message)
        self.assertIn("Reason: Mint iNAV timestamp unavailable", message)
        self.save.assert_not_called()

    def test_live_notification_preserves_numeric_inav_when_comparison_fails(self):
        from test_inav_live import live_nav_test
        self.api({"intradayAlt": {"etrPrice": 53.17, "date": DAY.isoformat()}})
        with patch.object(monitor, "market_session", side_effect=ValueError("session unavailable")):
            live_nav_test()
        message = self.send.call_args.args[0]
        self.assertIn("iNAV: <b>$53.17</b> CAD", message)
        self.assertNotIn("iNAV: <b>N/A</b>", message)
        self.assertIn("Reason: session unavailable", message)
        self.save.assert_not_called()

    def test_live_and_production_premium_discount_layouts_match(self):
        import test_inav_live as live
        for percentage in ("5", "-5"):
            with self.subTest(percentage=percentage), patch.object(
                monitor, "get_mnt_nav", return_value=self.nav_value(percentage)
            ), patch.object(monitor, "fetch_mnt_inav", return_value=(D("53.96"), DAY)), patch.object(
                monitor, "market_session", return_value=self.session
            ), patch.object(live, "live_thresholds", return_value=(D("3"), D("3"))), patch.object(
                live, "datetime"
            ) as clock, patch.object(monitor, "load_state") as load:
                clock.now.return_value = DAY
                monitor.mnt_nav({}, DAY, self.session)
                actual = self.send.call_args.args[0]
                self.save.reset_mock()
                live.live_nav_test()
                self.assertEqual(self.send.call_args.args[0],
                                 "🧪 LIVE TEST\n\n" + actual + "\nTEST ONLY — state.json unchanged.")
                self.save.assert_not_called()
                load.assert_not_called()

    def test_live_normal_and_strict_threshold_boundary(self):
        import test_inav_live as live
        for percentage, label in (("4", "Premium"), ("-4", "Discount"), ("0", "Premium")):
            with self.subTest(percentage=percentage), patch.object(
                monitor, "get_mnt_nav", return_value=self.nav_value(percentage)
            ), patch.object(monitor, "fetch_mnt_inav", return_value=(D("53.96"), DAY)), patch.object(
                monitor, "market_session", return_value=self.session
            ), patch.object(live, "live_thresholds", return_value=(D("4"), D("4"))), patch.object(
                live, "datetime"
            ) as clock:
                clock.now.return_value = DAY
                live.live_nav_test()
                message = self.send.call_args.args[0]
                self.assertIn("📊 <b>MNT NAV CHECK</b>", message)
                self.assertIn(f"{label}: <b>{D(percentage):+.2f}%</b>", message)
                self.assertIn("Status: <b>NORMAL</b>", message)
                self.assertNotIn("NAV DISCOUNT ALERT", message)
                self.assertNotIn("NAV PREMIUM ALERT", message)
                self.save.assert_not_called()

    def test_live_thresholds_read_production_yaml_and_reject_ambiguous_values(self):
        import test_inav_live as live
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "monitor.yml"
            path.write_text('          MNT_PREMIUM_PCT: "5.5"\n          MNT_DISCOUNT_PCT: "1.25"\n')
            self.assertEqual(live.live_thresholds(path), (D("5.5"), D("1.25")))
            for value in ('"0"', '"bad"', '"not-a-number"'):
                path.write_text(f'  MNT_PREMIUM_PCT: {value}\n  MNT_DISCOUNT_PCT: "4"\n')
                with self.assertRaisesRegex(ValueError, "Invalid production setting"):
                    live.live_thresholds(path)
            path.write_text('  MNT_PREMIUM_PCT: "4"\n  MNT_PREMIUM_PCT: "5"\n  MNT_DISCOUNT_PCT: "4"\n')
            with self.assertRaisesRegex(ValueError, "Expected one production setting"):
                live.live_thresholds(path)

    def test_api_rejects_missing_or_unverified_timestamps(self):
        for stamp in (None, "", "N/A", "2026-12-29", "2026-12-29T15:11:37"):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                monitor.extract_mnt_inav_json({"intradayAlt": {"etrPrice": 53.17, "date": stamp}})

    def test_api_rejects_invalid_json(self):
        self.fetch.side_effect = None
        def invalid_json(**kwargs):
            raise ValueError("invalid JSON")
        self.fetch.return_value = SimpleNamespace(json=invalid_json, raise_for_status=lambda: None)
        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            monitor.fetch_mnt_inav()

    def test_api_freshness_and_recovery(self):
        now = DAY
        with patch.object(monitor, "get_price", return_value=(D("51.62"), now)):
            for stamp in (None, "2026-12-28T17:30:00Z", "2026-12-29T15:59:00Z", "2026-12-29T17:32:00Z"):
                self.api({"intradayAlt": {"etrPrice": 53.96, "date": stamp}})
                with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                    monitor.get_mnt_nav(now, self.session)
            self.api({"intradayAlt": {"etrPrice": 53.96, "date": "2026-12-29T17:25:00Z"}})
            self.assertEqual(monitor.mnt_nav(self.state, now, self.session), "Operational")
            self.assertIn("MNT NAV DISCOUNT ALERT", self.send.call_args.args[0])
            self.assertIn("<b>$53.96</b>", self.send.call_args.args[0])

    def test_default_html_format_is_mdy(self):
        stamp = monitor.mint_inav_timestamp("as of 07/08/2026 10:06:58 AM")
        self.assertEqual(stamp.isoformat(), "2026-07-08T10:06:58-04:00")
        self.assertIsNone(monitor.mint_inav_timestamp("29/12/2026 10:08:43 AM"))

    def nav_value(self, value, now=DAY):
        nav = D("53.96")
        price = nav * (D("1") + D(value)/100)
        return D(value), price, nav, now - timedelta(minutes=15), now

    def test_nav_parse_correct_cad_column_in_both_orders(self):
        for cad_first in (True, False):
            self.page(mint_html(cad_first=cad_first))
            nav, time = monitor.fetch_mnt_inav()
            self.assertEqual(nav, D("53.96"))
            self.assertEqual(time, DAY.replace(minute=0))
            self.assertEqual(monitor.calculate_nav_difference(D("52.13"), nav).quantize(D("0.01")), D("-3.39"))

    def test_inline_inav_timestamp_from_user_example(self):
        html = """
        <table>
        <tr><th></th><th>MNT ($CDN)</th><th>MNT.U ($US)</th></tr>
        <tr><td>Last Traded Price</td><td><b>$52.13</b><br><b>Time of Last Trade 12/24/2026 12:47:00 PM</b></td>
        <td>$36.01<br>Time of Last Trade 12/16/2026 9:30:00 AM</td></tr>
        <tr><td>iNAV</td><td><b>$55.13</b><br><b>Time of Last Trade 12/24/2026 12:37:00 PM</b></td>
        <td>N/A</td></tr>
        </table>
        """
        nav, stamp = monitor.extract_mnt_inav(html)
        now = datetime(2026,12,24,12,50,tzinfo=monitor.TIMEZONE)
        self.assertEqual(nav,D("55.13"))
        self.assertEqual(stamp,now.replace(minute=37))
        session=session_for(now)
        session.iloc[0]["market_close"]=now.replace(hour=13,minute=0)
        self.page(html)
        with patch.object(monitor,"NAV_ALLOW_UNVERIFIED_AGE",False), patch.object(
            monitor,"get_price",return_value=(D("52.13"),now.replace(minute=47))
        ) as get_price:
            monitor.mnt_nav(self.state,now,session)
        get_price.assert_called_once_with("MNT.TO")
        message=self.send.call_args.args[0]
        self.assertIn("MNT NAV DISCOUNT ALERT",message)
        self.assertIn("<b>$55.13</b>",message)
        self.assertIn("MNT Price:",message)
        self.assertIn("iNAV:",message)
        self.assertIn("<b>-5.44%</b>",message)
        self.assertIn("iNAV row time: 12:37 PM ET",message)
        self.assertNotIn("Daily 12:00 PM",message)

    def test_screenshot_exact_as_of_timestamp(self):
        html = """
        <table>
         <tr><th></th><th>MNT ($CDN)</th><th>MNT.U ($US)</th></tr>
         <tr><td>Last Traded Price</td><td><b>$62.07</b><br>Time of Last Trade<br>07/08/2026 09:50:00</td><td>N/A</td></tr>
         <tr><td>iNAV</td><td><b>$62.80</b><br>as of 07/08/2026<br>10:06:58</td><td>N/A</td></tr>
         <tr><td>Premium/Discount to iNAV</td><td>-1.16 %<br>as of 07/08/2026<br>10:06:58</td><td>N/A</td></tr>
         <tr><td>Spot Gold Price</td><td>$6,065.14</td><td>$4,347.49</td></tr>
        </table>
        """
        with patch.object(monitor,"MINT_INAV_DATE_ORDER","DMY"):
            nav, stamp = monitor.extract_mnt_inav(html)
            self.assertEqual(nav,D("62.80"))
            now=datetime(2026,8,7,10,11,tzinfo=monitor.TIMEZONE)
            self.assertEqual(stamp,now.replace(minute=6,second=58))
            self.page(html)
            with patch.object(monitor,"NAV_ALLOW_UNVERIFIED_AGE",False), patch.object(
                monitor,"get_price",return_value=(D("62.07"),now.replace(minute=10))
            ) as price:
                pct=monitor.get_mnt_nav(now,session_for(now))[0]
                self.assertEqual(pct.quantize(D("0.01")),D("-1.16"))
            price.assert_called_once_with("MNT.TO")
        with patch.object(monitor,"MINT_INAV_DATE_ORDER","MDY"):
            self.assertEqual(monitor.extract_mnt_inav(html)[1].date().isoformat(),"2026-07-08")

    def test_timestamp_without_whitespace_between_date_and_time(self):
        with patch.object(monitor,"MINT_INAV_DATE_ORDER","DMY"):
            stamp = monitor.mint_inav_timestamp("as of 07/08/202610:06:58")
            self.assertEqual(stamp.isoformat(), "2026-08-07T10:06:58-04:00")

    def test_ambiguous_old_date_never_reinterpreted_as_today(self):
        with patch.object(monitor,"MINT_INAV_DATE_ORDER","DMY"):
            self.page(mint_html(cad="$62.80<br>as of 07/08/2026<br>10:06:58",timestamp=None))
            now=datetime(2026,7,8,10,11,tzinfo=monitor.TIMEZONE)
            with self.assertRaisesRegex(ValueError,"another trading day"):
                monitor.get_mnt_nav(now,session_for(now))

    def test_inline_cell_na_rejected_even_with_timestamp(self):
        for value in ("N/A","", "$0.00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                monitor.extract_mnt_inav(mint_html(cad=value+"<br>Time of Last Trade 12/29/2026 12:00:00 PM", timestamp=None))

    def test_inline_timestamp_over_60_minutes_rejected_even_with_allow_unverified(self):
        self.page(mint_html(cad="$55.13<br>Time of Last Trade 12/29/2026 10:59:00 AM",timestamp=None))
        with patch.object(monitor,"NAV_ALLOW_UNVERIFIED_AGE",True), self.assertRaisesRegex(ValueError,"older than 60"):
            monitor.get_mnt_nav(DAY,self.session)

    def test_reordered_header_missing_empty_corner(self):
        html = mint_html(cad_first=False, timestamp=None).replace("<th></th>","")
        self.assertEqual(monitor.extract_mnt_inav(html),(D("53.96"),None))

    def test_nav_invalid_values_do_not_fall_back_to_usd_or_daily_nav(self):
        for val in ("N/A", "", "0", "-1", "abc", "NaN", "Infinity", "53.96%", "53,9.6"):
            with self.subTest(val=val), self.assertRaises(ValueError):
                monitor.extract_mnt_inav(mint_html(cad=val))
        with self.assertRaises(ValueError):
            monitor.extract_mnt_inav("<html>No table</html>")

    def test_nav_timestamp_from_iNAV_cell(self):
        nav, time = monitor.extract_mnt_inav(mint_html(attached_timestamp=True))
        self.assertEqual(nav,D("53.96"))
        self.assertEqual(time,DAY.replace(minute=0))

    def test_nav_timestamp_missing_never_uses_last_trade_or_daily_note(self):
        self.assertEqual(monitor.extract_mnt_inav(mint_html(timestamp=None)), (D("53.96"),None))
        self.assertEqual(monitor.extract_mnt_inav(mint_html(timestamp="12:00 PM")), (D("53.96"),None))

    def test_nav_strict_missing_timestamp(self):
        self.page(mint_html(timestamp=None))
        with patch.object(monitor,"NAV_ALLOW_UNVERIFIED_AGE",False), self.assertRaisesRegex(ValueError,"timestamp unavailable"):
            monitor.get_mnt_nav(DAY,self.session)

    def test_nav_optional_unverified_age_accepted_and_labeled(self):
        self.page(mint_html(timestamp=None))
        with patch.object(monitor,"NAV_ALLOW_UNVERIFIED_AGE",True), patch.object(
            monitor,"get_price",return_value=(D("52.13"),DAY)
        ) as price:
            monitor.mnt_nav(self.state,DAY,self.session)
            price.assert_called_once_with("MNT.TO")
        msg = self.send.call_args.args[0]
        self.assertIn("age unverified",msg)
        self.assertIn("<b>-3.39%</b>",msg)
        self.assertIn("<b>$53.96</b>",msg)

    def test_nav_validating_mint_timestamp_60_minute_boundary(self):
        # Isolate Mint's 60-minute limit from the quote freshness limit
        # by using synchronized quotes in this test only.
        with patch.object(monitor, "MAX_PRICE_AGE", 61), patch.object(
            monitor, "NAV_ALLOW_UNVERIFIED_AGE", True
        ):
            for age, error in [
                (59, None), (60, None), (61, "older than 60"),
                (1440, "another trading day"), (-2, "Invalid Mint iNAV timestamp"),
            ]:
                stamp = DAY - timedelta(minutes=age)
                with self.subTest(age=age), patch.object(
                    monitor, "fetch_mnt_inav", return_value=(D("53.96"), stamp)
                ), patch.object(monitor, "get_price", return_value=(D("52.13"), stamp)):
                    if error is None:
                        self.assertEqual(monitor.get_mnt_nav(DAY, self.session)[1], D("52.13"))
                    else:
                        with self.assertRaisesRegex(ValueError, error):
                            monitor.get_mnt_nav(DAY, self.session)

    def test_nav_yahoo_60_minute_boundary(self):
        # Keep iNAV fresh and synchronized so only the Yahoo guard is tested.
        with patch.object(monitor, "fetch_mnt_inav", return_value=(D("53.96"), DAY-timedelta(minutes=60))):
            for age, error in [
                (59, None), (60, None), (61, "older than the freshness limit"),
                (1440, "another trading day"), (-2, "timestamp is invalid"),
            ]:
                with self.subTest(age=age), patch.object(
                    monitor, "get_price", return_value=(D("52.13"), DAY-timedelta(minutes=age))
                ):
                    if error is None:
                        self.assertEqual(monitor.get_mnt_nav(DAY, self.session)[1], D("52.13"))
                    else:
                        with self.assertRaisesRegex(ValueError, error):
                            monitor.get_mnt_nav(DAY, self.session)

    def test_live_clock_accepts_quotes_created_during_slow_fetch(self):
        stamp = DAY + timedelta(minutes=2)
        with patch.object(monitor, "fetch_mnt_inav", return_value=(D("53.96"), stamp)), patch.object(
            monitor, "get_price", return_value=(D("52.13"), stamp)
        ):
            result = monitor.get_mnt_nav(DAY, self.session, clock=lambda: stamp)
        self.assertEqual(result[3:], (stamp, stamp))

    def test_live_clock_rechecks_inav_age_after_yahoo_fetch(self):
        stamp = DAY - timedelta(minutes=59)
        checked = iter((DAY, DAY + timedelta(minutes=2)))
        with patch.object(monitor, "fetch_mnt_inav", return_value=(D("53.96"), stamp)), patch.object(
            monitor, "get_price", return_value=(D("52.13"), DAY)
        ), self.assertRaisesRegex(ValueError, "older than 60"):
            monitor.get_mnt_nav(DAY, self.session, clock=lambda: next(checked))

    def test_gold_rejects_preopen_and_postclose_quotes(self):
        history = price_history.RunPriceHistory(DAY)
        for now, stamp in (
            (DAY.replace(hour=9, minute=35), DAY.replace(hour=9, minute=25)),
            (DAY.replace(hour=15, minute=59), DAY.replace(hour=16, minute=1)),
        ):
            with self.subTest(stamp=stamp), patch.object(monitor, "get_price", side_effect=[
                (D("55.01"), stamp), (D("55.00"), now)
            ]):
                result = monitor.gold(self.state, now, session_for(now), history)
                self.assertEqual(result, "Skipped - stale or unavailable quotes")
                self.assertEqual(history.gold_row["status"], "MNT_UNAVAILABLE")
                self.assertIn("outside the trading session", history.gold_row["reason"])
        self.send.assert_not_called()

    def test_gold_rechecks_age_after_second_fetch(self):
        history = price_history.RunPriceHistory(DAY)
        stamp = DAY - timedelta(minutes=59)
        with patch.object(monitor, "get_price", side_effect=[
            (D("55.01"), stamp), (D("55.00"), DAY)
        ]):
            result = monitor.gold(self.state, DAY, self.session, history,
                                  clock=lambda: DAY + timedelta(minutes=2))
        self.assertEqual(result, monitor.WAITING_FOR_QUOTES)
        self.assertEqual(history.gold_row["status"], "STALE_MNT")
        self.send.assert_not_called()

    def test_report_price_rejects_quote_outside_session(self):
        now = DAY.replace(hour=9, minute=35)
        with patch.object(monitor, "get_price", return_value=(D("100"), now - timedelta(minutes=10))):
            with self.assertRaisesRegex(ValueError, "outside the trading session"):
                monitor.report_price("VFV.TO", now, session_for(now))

    def test_nav_numerical_recovery_after_na(self):
        with patch.object(monitor, "get_price", return_value=(D("52.13"), DAY)):
            self.page(mint_html(cad="N/A"))
            monitor.mnt_nav(self.state, DAY, self.session)
        # The next run receives fresh, synchronized quotes rather than the
        # previous run's 30-minute timestamp gap.
        retry = DAY + timedelta(minutes=15)
        self.page(mint_html(cad="$53.96", timestamp="2026-12-29 12:40 PM ET"))
        with patch.object(monitor, "get_price", return_value=(D("52.13"), retry)):
            self.assertEqual(monitor.mnt_nav(self.state, retry, self.session), "Operational")
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("unavailable", self.send.call_args_list[0].args[0])
        self.assertIn("MNT NAV DISCOUNT ALERT", self.send.call_args_list[1].args[0])

    def test_nav_yahoo_fetch_exception_retries(self):
        self.page(mint_html())
        with patch.object(monitor,"get_price",side_effect=RuntimeError("offline")):
            monitor.mnt_nav(self.state,DAY,self.session)
            monitor.mnt_nav(self.state,DAY+timedelta(minutes=15),self.session)
        self.assertEqual(self.send.call_count,1)
        self.assertIn("Yahoo MNT price unavailable",self.send.call_args.args[0])
        self.assertNotIn("mnt_nav_report_last_sent",self.state)

    def test_nav_http_failure_before_noon_skips_without_alert(self):
        self.fetch.side_effect = monitor.requests.RequestException("offline test")
        monitor.mnt_nav(self.state, DAY.replace(hour=11), self.session)
        self.send.assert_not_called()
        self.save.assert_not_called()

    def test_nav_exact_boundaries_and_normal_range_before_noon(self):
        now = DAY.replace(hour=11, minute=0)
        for value in ("3.00", "-3.00", "0.00", "2.99", "-2.99", "-2.01"):
            with self.subTest(value=value):
                with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value(value,now)):
                    monitor.mnt_nav(self.state, now, self.session)
        self.send.assert_not_called()

    def test_nav_premium_discount_independent_and_deduplicated(self):
        now = DAY.replace(hour=11,minute=0)
        for value in ("3.01", "4.00", "-3.01", "-4.00"):
            with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value(value,now)):
                monitor.mnt_nav(self.state, now, self.session)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("<b>MNT NAV PREMIUM ALERT</b>", self.send.call_args_list[0].args[0])
        self.assertIn("<b>+3.01%</b>", self.send.call_args_list[0].args[0])
        self.assertIn(" CAD\n\nPremium: <b>+3.01%</b>\nStatus: <b>HIGH PREMIUM</b>", self.send.call_args_list[0].args[0])
        self.assertIn("<b>MNT NAV DISCOUNT ALERT</b>", self.send.call_args_list[1].args[0])
        self.assertIn("<b>-3.01%</b>", self.send.call_args_list[1].args[0])
        self.assertIn(" CAD\n\nDiscount: <b>-3.01%</b>\nStatus: <b>HIGH DISCOUNT</b>", self.send.call_args_list[1].args[0])

    def test_nav_thresholds_can_be_overridden_by_yaml_environment(self):
        with patch.dict(os.environ, {"MNT_PREMIUM_PCT": "5.5", "MNT_DISCOUNT_PCT": "1.5"}):
            for value in ("5.50", "-1.50", "5.51", "-1.51"):
                with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value(value)):
                    monitor.mnt_nav(self.state, DAY, self.session)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("+5.51%", self.send.call_args_list[0].args[0])
        self.assertIn("-1.51%", self.send.call_args_list[1].args[0])

    def test_nav_invalid_threshold_configuration_fails_without_alert(self):
        for value in ("0", "-2", "NaN", "Infinity", "bad"):
            with patch.dict(os.environ, {"MNT_PREMIUM_PCT": value}):
                with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("5.00")):
                    with self.assertRaises(ValueError):
                        monitor.mnt_nav(self.state, DAY, self.session)
        self.send.assert_not_called()

    def test_nav_missing_threshold_fails_without_alert(self):
        for name in ("MNT_PREMIUM_PCT", "MNT_DISCOUNT_PCT"):
            with patch.dict(os.environ), patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("5.00")):
                os.environ.pop(name, None)
                with self.assertRaisesRegex(ValueError, name):
                    monitor.mnt_nav(self.state, DAY, self.session)
        self.send.assert_not_called()

    def test_nav_disabled_does_not_require_thresholds(self):
        with patch.dict(os.environ, {"MNT_NAV_ALERT_ENABLED": "false"}), patch.object(
            monitor, "get_mnt_nav", return_value=self.nav_value("5.00")
        ):
            for name in ("MNT_PREMIUM_PCT", "MNT_DISCOUNT_PCT"):
                os.environ.pop(name, None)
            self.assertEqual(monitor.mnt_nav(self.state, DAY, self.session), "Operational")
        self.send.assert_not_called()

    def test_nav_next_day_alerts_again(self):
        for now in (DAY, DAY + timedelta(days=1)):
            with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("3.45", now)):
                monitor.mnt_nav(self.state, now, session_for(now))
        self.assertEqual(self.send.call_count, 2)

    def test_nav_normal_no_separate_daily_report(self):
        with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("1.00")):
            for now in (DAY.replace(hour=11, minute=59), DAY.replace(minute=0), DAY):
                self.assertEqual(monitor.mnt_nav(self.state, now, self.session), "Operational")
        self.send.assert_not_called()
        self.assertNotIn("mnt_nav_report_last_sent", self.state)

    def test_nav_threshold_alert_at_noon_retains_prices(self):
        for value, alert in (("-4.50", "DISCOUNT"), ("5.00", "PREMIUM")):
            with self.subTest(value=value):
                self.send.reset_mock()
                state = {}
                with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value(value)):
                    self.assertEqual(monitor.mnt_nav(state, DAY, self.session), "Operational")
                    monitor.mnt_nav(state, DAY, self.session)
                self.send.assert_called_once()
                message = self.send.call_args.args[0]
                self.assertIn(f"MNT NAV {alert} ALERT", message)
                self.assertIn("MNT Price: <b>$", message)
                self.assertIn("iNAV: <b>$", message)
                self.assertNotIn("Daily 12:00 PM", message)
                self.assertNotIn("mnt_nav_report_last_sent", state)

    def test_nav_health_still_checked_after_both_thresholds_sent(self):
        today = DAY.date().isoformat()
        state = {"mnt_premium_alert_last_sent": today, "mnt_discount_alert_last_sent": today}
        with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("5.00")) as fetch:
            self.assertEqual(monitor.mnt_nav(state, DAY, self.session), "Operational")
        fetch.assert_called_once()
        self.send.assert_not_called()

    def test_stale_mnt_quote_silently_retries_both_monitors(self):
        # Exercise the real Yahoo validation, not a mocked error message.
        self.enterContext(patch.object(monitor, "fetch_mnt_inav", return_value=(D("53.96"), DAY)))
        stale = DAY - timedelta(hours=2)
        data = pd.DataFrame({"Close": [52.13]}, index=pd.DatetimeIndex([stale]))
        history = price_history.RunPriceHistory(DAY)
        fresh = pd.DataFrame({"Close": [54.69]}, index=pd.DatetimeIndex([DAY]))
        def ticker(symbol):
            return SimpleNamespace(history=lambda **kw: data if symbol == "MNT.TO" else fresh)
        with patch.object(monitor.yf, "Ticker", side_effect=ticker), patch.object(
            monitor, "datetime"
        ) as clock:
            clock.now.return_value = DAY
            self.assertEqual(monitor.gold(self.state, DAY, self.session, history), monitor.WAITING_FOR_QUOTES)
            self.assertEqual(monitor.mnt_nav(self.state, DAY, self.session, history), monitor.WAITING_FOR_QUOTES)
            # A later run still waits silently if no fresh trade has arrived.
            self.assertEqual(monitor.mnt_nav(self.state, DAY + timedelta(minutes=15), self.session, history),
                             monitor.WAITING_FOR_QUOTES)
        self.send.assert_not_called()
        self.save.assert_not_called()
        self.assertNotIn("mnt_nav_fail_alert_last_sent", self.state)
        self.assertEqual(history.gold_row["status"], "STALE_MNT")
        self.assertEqual(history.nav_row["status"], "STALE_MNT")
        self.assertEqual(history.gold_row["mnt_price_cad"], "52.13")
        self.assertEqual(history.gold_row["zgld_price_cad"], "54.69")
        self.assertEqual(history.nav_row["mnt_price_cad"], "52.13")
        self.assertEqual(history.nav_row["mnt_inav_cad"], "53.96")
        self.assertEqual(history.gold_row["difference_cad"], "")
        self.assertEqual(history.nav_row["premium_discount_pct"], "")
        self.assertEqual(history.gold_row["mnt_quote_time_et"], stale.isoformat())

    def test_nav_unsynchronized_quotes_retry_silently_and_recover(self):
        history = price_history.RunPriceHistory(DAY)
        with patch.object(monitor, "fetch_mnt_inav", return_value=(D("53.96"), DAY)):
            with patch.object(monitor, "get_price", return_value=(D("52.13"), DAY - timedelta(minutes=31))):
                self.assertEqual(monitor.mnt_nav(self.state, DAY, self.session, history), monitor.WAITING_FOR_QUOTES)
            self.send.assert_not_called()
            self.save.assert_not_called()
            self.assertEqual(history.nav_row["status"], "UNSYNCHRONIZED")
            self.assertEqual(history.nav_row["premium_discount_pct"], "")
            # Exactly 30 minutes remains valid.
            with patch.object(monitor, "get_price", return_value=(D("52.13"), DAY - timedelta(minutes=30))):
                self.assertEqual(monitor.mnt_nav(self.state, DAY, self.session, history), "Operational")
        self.send.assert_called_once()
        self.assertIn("MNT NAV DISCOUNT ALERT", self.send.call_args.args[0])
        self.assertIsNotNone(history.nav_row)
        self.assertNotIn("mnt_nav_fail_alert_last_sent", self.state)

    def test_gold_unsynchronized_quotes_retry_silently_and_recover(self):
        history = price_history.RunPriceHistory(DAY)
        with patch.object(monitor, "get_price", side_effect=[
            (D("55.01"), DAY - timedelta(minutes=31)), (D("55.00"), DAY)
        ]):
            self.assertEqual(monitor.gold(self.state, DAY, self.session, history), monitor.WAITING_FOR_QUOTES)
        self.send.assert_not_called()
        self.save.assert_not_called()
        self.assertEqual(history.gold_row["status"], "UNSYNCHRONIZED")
        self.assertEqual(history.gold_row["difference_cad"], "")
        with patch.object(monitor, "get_price", side_effect=[
            (D("55.01"), DAY - timedelta(minutes=30)), (D("55.00"), DAY)
        ]):
            self.assertEqual(monitor.gold(self.state, DAY, self.session, history), "Operational")
        self.send.assert_called_once()
        self.assertIsNotNone(history.gold_row)

    def test_nav_genuine_errors_still_warn_after_silent_retry(self):
        self.page(mint_html())
        with patch.object(monitor, "get_price", return_value=(D("52.13"), DAY - timedelta(minutes=61))):
            self.assertEqual(monitor.mnt_nav(self.state, DAY, self.session), monitor.WAITING_FOR_QUOTES)
        self.send.assert_not_called()
        for error in ("Mint CAD iNAV value is N/A or invalid", "Yahoo MNT price unavailable",
                      "Invalid Mint iNAV timestamp", "Mint iNAV is older than 60 minutes"):
            with self.subTest(error=error), patch.object(monitor, "get_mnt_nav", side_effect=ValueError(error)):
                state = {}
                self.send.reset_mock()
                monitor.mnt_nav(state, DAY, self.session)
                monitor.mnt_nav(state, DAY + timedelta(minutes=15), self.session)
                self.send.assert_called_once()
                self.assertIn(error, self.send.call_args.args[0])
                self.assertEqual(state["mnt_nav_fail_alert_last_sent"], DAY.date().isoformat())

    def test_vfv_report_omits_waiting_for_quotes_not_genuine_errors(self):
        waiting = monitor.WAITING_FOR_QUOTES
        for result in ("VFV OK", ValueError("unavailable")):
            with self.subTest(result=result), patch.object(monitor, "vfv_health") as health:
                if isinstance(result, ValueError):
                    health.side_effect = result
                else:
                    health.return_value = result
                self.send.reset_mock()
                monitor.report({}, DAY, self.session, waiting, waiting)
                self.send.assert_called_once()
                message = self.send.call_args.args[0]
                self.assertNotIn("Gold monitor:", message)
                self.assertNotIn("MNT NAV monitor:", message)
        footer = monitor.report_footer(DAY, waiting, "Unavailable - Mint iNAV timestamp invalid")
        self.assertNotIn("Gold monitor:", footer)
        self.assertIn("Mint iNAV timestamp invalid", footer)

    def test_nav_noon_failure_warning_once_then_recovers(self):
        with patch.object(monitor, "get_mnt_nav", side_effect=ValueError("unavailable")):
            self.assertIn("Unavailable", monitor.mnt_nav(self.state, DAY, self.session))
            monitor.mnt_nav(self.state, DAY + timedelta(minutes=15), self.session)
        self.assertEqual(self.send.call_count, 1)
        self.assertIn("Will retry", self.send.call_args.args[0])
        self.assertNotIn("Daily 12:00 PM", self.send.call_args.args[0])
        with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("1.00")):
            self.assertEqual(monitor.mnt_nav(self.state, DAY + timedelta(minutes=30), self.session), "Operational")
        self.assertEqual(self.send.call_count, 1)
        self.assertNotIn("mnt_nav_report_last_sent", self.state)

    def test_nav_late_failure_after_success_still_warns_once(self):
        with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("1.00")):
            self.assertEqual(monitor.mnt_nav(self.state, DAY, self.session), "Operational")
        with patch.object(monitor, "get_mnt_nav", side_effect=ValueError("stale")):
            monitor.mnt_nav(self.state, DAY + timedelta(minutes=15), self.session)
            monitor.mnt_nav(self.state, DAY + timedelta(minutes=30), self.session)
        self.send.assert_called_once()
        self.assertIn("Reason: stale", self.send.call_args.args[0])

    def test_standalone_nav_alerts_retain_prices(self):
        now = DAY.replace(hour=11, minute=0)
        for value in ("5.00", "-4.00"):
            with self.subTest(value=value):
                self.send.reset_mock()
                with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value(value, now)):
                    monitor.mnt_nav({}, now, self.session)
                self.send.assert_called_once()
                message = self.send.call_args.args[0]
                self.assertIn("MNT Price: <b>$", message)
                self.assertIn("iNAV: <b>$", message)
                self.assertNotIn("Daily 12:00 PM", message)
                self.assertIn("</b>\n\nMNT Price:", message)
                self.assertIn("MNT quote: 11:00 AM ET\n\n🕒 Checked:", message)
                self.assertIn("</b>\n\niNAV row time:", message)

    def test_nav_skips_after_close(self):
        now = DAY.replace(hour=16, minute=0)
        monitor.mnt_nav(self.state, now, self.session)
        self.fetch.assert_not_called()
        self.send.assert_not_called()

    def test_nav_delivery_failure_does_not_mark_alert(self):
        self.send.side_effect = RuntimeError("mock Telegram failure")
        with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("3.45")):
            with self.assertRaises(RuntimeError):
                monitor.mnt_nav(self.state, DAY, self.session)
        self.assertNotIn("mnt_premium_alert_last_sent", self.state)
        self.assertNotIn("mnt_nav_report_last_sent", self.state)
        self.save.assert_not_called()

    def gold_prices(self, first, second, offset=0, now=DAY):
        return [(D(first), now), (D(second), now - timedelta(minutes=offset))]

    def test_gold_below_equal_above_once_per_day(self):
        for first, second in [("55.00", "55.01"), ("55.00", "55.00"),
                              ("55.01", "55.00"), ("56.00", "55.00")]:
            with patch.object(monitor, "get_price", side_effect=self.gold_prices(first, second)):
                self.assertEqual(monitor.gold(self.state, DAY, self.session), "Operational")
        self.assertEqual(self.send.call_count, 1)
        self.assertIn("<b>+$0.01</b>", self.send.call_args.args[0])

    def test_gold_alert_disabled_keeps_history_and_resumes_once(self):
        history = price_history.RunPriceHistory(DAY)
        with patch.dict(os.environ, {"GOLD_CROSSOVER_ALERT_ENABLED": "false"}), patch.object(
            monitor, "get_price", side_effect=self.gold_prices("55.01", "55.00")
        ):
            self.assertEqual(monitor.gold(self.state, DAY, self.session, history=history), "Operational")
        self.send.assert_not_called()
        self.assertTrue(self.state["mnt_above"])
        self.assertNotIn("gold_alert_last_sent", self.state)
        self.assertEqual(history.gold_row["difference_cad"], "0.01")
        history.persist()
        self.assertIn("55.01", price_history.GOLD_HISTORY_FILE.read_text())
        for _ in range(2):
            with patch.dict(os.environ, {"GOLD_CROSSOVER_ALERT_ENABLED": "true"}), patch.object(
                monitor, "get_price", side_effect=self.gold_prices("55.01", "55.00")
            ):
                self.assertEqual(monitor.gold(self.state, DAY, self.session), "Operational")
        self.send.assert_called_once()
        self.assertEqual(self.state["gold_alert_last_sent"], DAY.date().isoformat())

    def test_gold_switch_defaults_to_enabled(self):
        with patch.dict(os.environ), patch.object(
            monitor, "get_price", side_effect=self.gold_prices("55.01", "55.00")
        ):
            os.environ.pop("GOLD_CROSSOVER_ALERT_ENABLED", None)
            self.assertEqual(monitor.gold(self.state, DAY, self.session), "Operational")
        self.send.assert_called_once()

    def test_gold_next_day(self):
        for now in (DAY, DAY + timedelta(days=1)):
            with patch.object(monitor, "get_price", side_effect=self.gold_prices("55.01", "55.00", now=now)):
                monitor.gold(self.state, now, session_for(now))
        self.assertEqual(self.send.call_count, 2)

    def test_yahoo_quote_validation(self):
        for age, price, valid in [(59, 55, True), (60, 55, True), (61, 55, False), (1440, 55, False),
                                  (-2, 55, False), (1, 0, False)]:
            with self.subTest(age=age, price=price):
                stamp = DAY - timedelta(minutes=age)
                data = pd.DataFrame({"Close":[price]}, index=pd.DatetimeIndex([stamp]))
                with patch.object(monitor.yf, "Ticker", return_value=SimpleNamespace(history=lambda **kw: data)), patch.object(
                    monitor, "datetime"
                ) as clock:
                    clock.now.return_value = DAY
                    if valid:
                        self.assertEqual(monitor.get_price("MNT.TO"), (D("55.00"), stamp))
                    else:
                        with self.assertRaises(ValueError):
                            monitor.get_price("MNT.TO")

    def test_report_noon_recovers_on_later_run(self):
        with patch.object(monitor, "vfv_health", side_effect=[
            ValueError("unavailable"), ValueError("unavailable"), "RECOVERED"
        ]):
            monitor.report(self.state, DAY.replace(minute=0), self.session, "Operational", "Operational")
            monitor.report(self.state, DAY.replace(minute=0) + timedelta(minutes=15), self.session, "Operational", "Operational")
            monitor.report(self.state, DAY.replace(minute=0) + timedelta(minutes=30), self.session, "Operational", "Operational")
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.state["vfv_report_last_sent"], "2026-12-29 12:00")

    def test_report_delivery_failure_not_marked_sent(self):
        self.send.side_effect = RuntimeError("mock Telegram failure")
        with patch.object(monitor, "vfv_health", return_value="VFV OK"):
            with self.assertRaises(RuntimeError):
                monitor.report(self.state, DAY.replace(minute=0), self.session, "Operational", "Operational")
        self.assertNotIn("vfv_report_last_sent", self.state)
        self.save.assert_not_called()

    def test_vfv_meter_all_thresholds(self):
        for decline, expected_meter, expected_status in (
            (0, "🟢 🟢 🟢 🟢", "NORMAL"),
            (4.99, "🟢 🟢 🟢 🟢", "NORMAL"),
            (5, "🔴 🟢 🟢 🟢", "MILD DECLINE"),
            (9.99, "🔴 🟢 🟢 🟢", "MILD DECLINE"),
            (10, "🔴 🔴 🟢 🟢", "SIGNIFICANT DECLINE"),
            (14.99, "🔴 🔴 🟢 🟢", "SIGNIFICANT DECLINE"),
            (15, "🔴 🔴 🔴 🟢", "MAJOR DECLINE"),
            (19.99, "🔴 🔴 🔴 🟢", "MAJOR DECLINE"),
            (20, "🔴 🔴 🔴 🔴", "SEVERE DECLINE"),
            (25, "🔴 🔴 🔴 🔴", "SEVERE DECLINE"),
        ):
            with self.subTest(decline=decline):
                self.assertEqual(monitor.health_meter(decline), (expected_meter, expected_status))

    def test_vfv_health_ath_is_zero_drawdown_without_celebration(self):
        history = pd.DataFrame(
            {"High": [100.0, 105.0], "Close": [99.0, 105.0]},
            index=pd.DatetimeIndex([DAY - timedelta(days=1), DAY])
        )
        with patch.object(monitor.yf, "Ticker", return_value=SimpleNamespace(history=lambda **kw: history)):
            with patch.object(monitor, "report_price", return_value=(D("105"), "12:30 PM ET")):
                message = monitor.vfv_health(DAY, self.session)
        self.assertNotIn("CONGRATULATIONS!", message)
        self.assertIn("<b>0.00%</b>", message)
        self.assertIn("<b>NORMAL</b>", message)

    def test_vfv_ath_afternoon_once_per_day_independent_of_report(self):
        self.state["vfv_report_last_sent"] = "2026-12-29 12:00"
        noon = DAY.replace(minute=0)
        afternoon = noon.replace(hour=14)
        tomorrow = afternoon + timedelta(days=1)
        with patch.object(monitor, "etf_drawdown", side_effect=[
            (1.0, 100.0, 100.0, "12:00 PM ET"),
            (0.0, 105.0, 100.0, "02:00 PM ET"),
            (0.0, 106.0, 105.0, "02:00 PM ET"),
        ]) as drawdown:
            self.assertEqual(monitor.vfv_ath(self.state, noon, self.session), "Operational")
            self.send.assert_not_called()
            self.assertEqual(monitor.vfv_ath(self.state, afternoon, self.session), "Alert sent")
            self.assertEqual(monitor.vfv_ath(self.state, afternoon + timedelta(minutes=5), self.session), "Alert already sent")
            self.assertEqual(monitor.vfv_ath(self.state, tomorrow, session_for(tomorrow)), "Alert sent")
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(drawdown.call_count, 3)
        self.assertTrue(all(call.args[0] == "VFV.TO" for call in drawdown.call_args_list))
        self.assertIn("New high: <b>$105.00</b> CAD", self.send.call_args_list[0].args[0])
        self.assertNotIn("QQC", self.send.call_args_list[0].args[0])
        self.assertEqual(self.state["vfv_ath_alert_last_sent"], tomorrow.date().isoformat())
        self.assertEqual(self.state["vfv_last_announced_peak"], 106.0)
        self.assertEqual(self.state["vfv_report_last_sent"], "2026-12-29 12:00")

    def test_vfv_ath_notification_previous_high_and_increase(self):
        now = DAY.replace(hour=14, minute=0)
        with patch.object(monitor, "etf_drawdown", return_value=(0.0, 163.00, 162.45, "01:59 PM ET")):
            self.assertEqual(monitor.vfv_ath(self.state, now, self.session), "Alert sent")
        self.send.assert_called_once_with(
            "🎉🎉 <b>CONGRATULATIONS!</b>\n\n"
            "🇺🇸 <b>VFV — NEW ALL-TIME HIGH 🚀</b>\n\n"
            "Previous high: <b>$162.45</b> CAD\n"
            "🏆 New high: <b>$163.00</b> CAD\n"
            "Increase: <b>+$0.55 (+0.34%)</b>\n\n"
            "🕒 Checked: 2026-12-29 02:00 PM ET"
        )

    def test_vfv_ath_legacy_peak_and_stale_data_are_silent(self):
        self.state["vfv_last_announced_peak"] = 105.0
        with patch.object(monitor, "etf_drawdown", side_effect=[
            (0.0, 105.0, 100.0, "12:00 PM ET"),
            ValueError("Stale price"),
            (0.0, 105.01, 100.0, "12:30 PM ET"),
        ]):
            self.assertEqual(monitor.vfv_ath(self.state, DAY, self.session), "Operational")
            self.assertEqual(monitor.vfv_ath(self.state, DAY, self.session), "Unavailable")
            self.send.assert_not_called()
            self.save.assert_not_called()
            self.assertEqual(monitor.vfv_ath(self.state, DAY, self.session), "Alert sent")
        self.send.assert_called_once()
        self.assertIn("Previous high: <b>$105.00</b>", self.send.call_args.args[0])
        self.assertIn("Increase: <b>+$0.01 (+0.01%)</b>", self.send.call_args.args[0])

    def test_vfv_ath_not_checked_outside_session(self):
        with patch.object(monitor, "etf_drawdown") as drawdown:
            for hour in (8, 16, 17):
                self.assertEqual(monitor.vfv_ath(self.state, DAY.replace(hour=hour), self.session), "Market closed")
            drawdown.assert_not_called()
        self.send.assert_not_called()

    def test_vfv_ath_failed_delivery_does_not_mark_sent(self):
        self.send.side_effect = RuntimeError("Telegram failed")
        with patch.object(monitor, "etf_drawdown", return_value=(0.0, 105.0, 100.0, "12:00 PM ET")):
            with self.assertRaises(RuntimeError):
                monitor.vfv_ath(self.state, DAY, self.session)
        self.assertNotIn("vfv_ath_alert_last_sent", self.state)
        self.assertNotIn("vfv_last_announced_peak", self.state)
        self.save.assert_not_called()

    def test_qqc_uses_own_peak_and_health_meter(self):
        history = pd.DataFrame(
            {"High": [100.0, 99.0], "Close": [95.0, 87.65]},
            index=pd.DatetimeIndex([DAY - timedelta(days=1), DAY])
        )
        with patch.object(monitor.yf, "Ticker", return_value=SimpleNamespace(history=lambda **kw: history)) as ticker, patch.object(
            monitor, "report_price", return_value=(D("87.65"), "12:25 PM ET")
        ) as price:
            message = monitor.qqc_health(DAY, self.session)
        ticker.assert_called_once_with("QQC.TO")
        price.assert_called_once_with("QQC.TO", DAY, self.session)
        self.assertIn("<b>12.35%</b>", message)
        self.assertIn("🔴 🔴 🟢 🟢", message)
        self.assertIn("<b>SIGNIFICANT DECLINE</b>", message)
        self.assertIn("Data: 12:25 PM ET", message)

    def test_qqc_at_new_high_has_zero_drawdown(self):
        history = pd.DataFrame(
            {"High": [100.0, 101.0], "Close": [95.0, 101.0]},
            index=pd.DatetimeIndex([DAY - timedelta(days=1), DAY])
        )
        with patch.object(monitor.yf, "Ticker", return_value=SimpleNamespace(history=lambda **kw: history)), patch.object(
            monitor, "report_price", return_value=(D("105"), "12:25 PM ET")
        ):
            message = monitor.qqc_health(DAY, self.session)
        self.assertIn("<b>0.00%</b>", message)
        self.assertIn("🟢 🟢 🟢 🟢", message)

    def test_combined_report_no_duplicate_or_early_qqc_checks(self):
        with patch.object(monitor, "vfv_health", return_value="VFV OK"), patch.object(
            monitor, "qqc_health", return_value="QQC OK"
        ) as qqc:
            monitor.report(self.state, DAY.replace(hour=11), self.session, "Operational", "Operational")
            qqc.assert_not_called()
            monitor.report(self.state, DAY, self.session, "Operational", "Operational")
            monitor.report(self.state, DAY + timedelta(minutes=15), self.session, "Operational", "Operational")
        qqc.assert_called_once_with(DAY, self.session, coverage={"qqc_health": False, "vfv_report": True})
        self.send.assert_called_once()
        self.assertIn("VFV OK\n\n──────────────\n\nQQC OK", self.send.call_args.args[0])
        self.assertEqual(self.state["vfv_report_last_sent"], "2026-12-29 12:00")
        self.assertNotIn("qqc_decline_alert_last_sent", self.state)

    def test_combined_report_new_layout_without_ath_celebration(self):
        now = DAY.replace(minute=0)
        with patch.object(monitor, "etf_drawdown", side_effect=[
            (0.0, 101.0, 100.0, "11:45 AM ET"),
            (12.35, 100.0, 100.0, "11:45 AM ET"),
        ]):
            result = monitor.report(self.state, now, self.session, "Operational", "Operational")
        self.assertEqual(result, {"vfv_report": True, "qqc_health": True})
        self.send.assert_called_once_with(
            "📊 <b>DAILY ETF HEALTH CHECK</b>\n\n"
            "🇺🇸 <b>VFV</b>\n"
            "Down from peak: <b>0.00%</b>\n"
            "🟢 🟢 🟢 🟢\n"
            "<b>NORMAL</b>\n"
            "Data: 11:45 AM ET\n\n"
            "──────────────\n\n"
            "💻 <b>QQC</b>\n"
            "Down from peak: <b>12.35%</b>\n"
            "🔴 🔴 🟢 🟢\n"
            "<b>SIGNIFICANT DECLINE</b>\n"
            "Data: 11:45 AM ET\n\n"
            "🕒 Checked: 2026-12-29 12:00 PM ET"
        )

    def test_qqc_failure_does_not_block_vfv_or_duplicate_report(self):
        with patch.object(monitor, "vfv_health", return_value="VFV OK"), patch.object(
            monitor, "etf_drawdown", side_effect=ValueError("Stale quote")
        ):
            result = monitor.report(self.state, DAY, self.session, "Operational", "Operational")
            monitor.report(self.state, DAY + timedelta(minutes=15), self.session, "Operational", "Operational")
        self.assertEqual(result, {"vfv_report": True, "qqc_health": False})
        self.send.assert_called_once()
        message = self.send.call_args.args[0]
        self.assertIn("VFV OK", message)
        self.assertIn("QQC data unavailable.", message)
        self.assertEqual(self.state["vfv_report_last_sent"], "2026-12-29 12:00")

    def test_vfv_failure_report_still_contains_qqc(self):
        with patch.object(monitor, "vfv_health", side_effect=ValueError("unavailable")), patch.object(
            monitor, "qqc_health", return_value="QQC OK"
        ):
            monitor.report(self.state, DAY, self.session, "Operational", "Operational")
            monitor.report(self.state, DAY + timedelta(minutes=15), self.session, "Operational", "Operational")
        self.send.assert_called_once()
        self.assertIn("VFV data unavailable.", self.send.call_args.args[0])
        self.assertIn("QQC OK", self.send.call_args.args[0])
        self.assertNotIn("vfv_report_last_sent", self.state)

    def assert_vfv_report_has_no_gold_prices(self, message):
        self.assertNotIn("GOLD ETF PRICES", message)
        self.assertNotIn("MNT.TO", message)
        self.assertNotIn("ZGLD.TO", message)
        self.assertNotIn("Gold monitor: <b>Operational</b>", message)
        self.assertNotIn("MNT NAV monitor: <b>Operational</b>", message)

    def test_vfv_once_daily_at_or_after_noon(self):
        with patch.object(monitor, "vfv_health", return_value="VFV OK") as health, patch.object(
            monitor, "gold_price_summary"
        ) as summary:
            for hour, minute in ((9, 45), (10, 0), (10, 15), (11, 59)):
                monitor.report(self.state, DAY.replace(hour=hour, minute=minute), self.session, "Operational", "Operational")
            self.send.assert_not_called()
            health.assert_not_called()
            monitor.report(self.state, DAY.replace(minute=0), self.session, "Operational", "Operational")
            monitor.report(self.state, DAY.replace(minute=0) + timedelta(minutes=15), self.session, "Operational", "Operational")
            self.assertEqual(self.send.call_count, 1)
            self.assertEqual(self.state["vfv_report_last_sent"], "2026-12-29 12:00")
            # If the next day's noon run is missed, report on the next run.
            tomorrow = DAY.replace(minute=0) + timedelta(days=1, minutes=15)
            monitor.report(self.state, tomorrow, session_for(tomorrow), "Operational", "Operational")
            self.assertEqual(self.send.call_count, 2)
            summary.assert_not_called()
        for call in self.send.call_args_list:
            self.assert_vfv_report_has_no_gold_prices(call.args[0])
            self.assertIn("VFV OK", call.args[0])
            self.assertNotIn("Gold monitor: <b>Operational</b>", call.args[0])
            self.assertNotIn("MNT NAV monitor: <b>Operational</b>", call.args[0])
        self.assertEqual(self.state["vfv_report_last_sent"], "2026-12-30 12:00")

    def test_vfv_failure_report_retains_only_non_operational_statuses(self):
        with patch.object(monitor, "vfv_health", side_effect=ValueError("unavailable")):
            monitor.report(self.state, DAY, self.session, "Operational", "Unavailable - stale")
        self.send.assert_called_once()
        message = self.send.call_args.args[0]
        self.assertIn("VFV data unavailable.", message)
        self.assertNotIn("Gold monitor:", message)
        self.assertIn("MNT NAV monitor: <b>Unavailable - stale</b>", message)
        self.assertIn("Checked:", message)

    def test_vfv_report_shows_unavailable_nav_health(self):
        with patch.object(monitor, "vfv_health", return_value="VFV OK"):
            monitor.report(self.state, DAY, self.session, "Operational", "Unavailable - stale")
        self.send.assert_called_once()
        self.assertIn("MNT NAV monitor: <b>Unavailable - stale</b>", self.send.call_args.args[0])

    def test_vfv_legacy_morning_slot_does_not_block_noon_report(self):
        self.state["vfv_report_last_sent"] = "2026-12-29 10:00"
        self.state["vfv_fail_alert_sent"] = "2026-12-29 10:00"
        with patch.object(monitor, "vfv_health", return_value="VFV OK"):
            monitor.report(self.state, DAY.replace(minute=0), self.session, "Skipped - stale or unavailable quotes", "Operational")
        self.send.assert_called_once()
        self.assertIn("Gold monitor: <b>Skipped - stale or unavailable quotes</b>", self.send.call_args.args[0])
        self.assertEqual(self.state["vfv_report_last_sent"], "2026-12-29 12:00")

    def test_vfv_legacy_afternoon_slot_does_not_duplicate_report(self):
        self.state["vfv_report_last_sent"] = "2026-12-29 12:30"
        with patch.object(monitor, "vfv_health") as health:
            monitor.report(self.state, DAY, self.session, "Operational", "Operational")
        health.assert_not_called()
        self.send.assert_not_called()

    def test_vfv_retry_single_slot_no_duplicate_warnings(self):
        with patch.object(monitor, "gold_price_summary") as summary:
            with patch.object(monitor, "vfv_health", side_effect=ValueError("unavailable")):
                for now in (DAY.replace(hour=10, minute=0), DAY.replace(minute=0), DAY.replace(minute=0) + timedelta(minutes=15)):
                    monitor.report(self.state, now, self.session, "Operational", "Operational")
            self.assertEqual(self.send.call_count, 1)
            self.assertEqual(self.state["vfv_fail_alert_sent"], "2026-12-29 12:00")
            self.assertNotIn("vfv_report_last_sent", self.state)
            for call in self.send.call_args_list:
                self.assertIn("Will retry", call.args[0])
                self.assert_vfv_report_has_no_gold_prices(call.args[0])
            with patch.object(monitor, "vfv_health", return_value="RECOVERED"):
                monitor.report(self.state, DAY.replace(minute=0) + timedelta(minutes=30), self.session, "Operational", "Operational")
                monitor.report(self.state, DAY.replace(minute=0) + timedelta(minutes=45), self.session, "Operational", "Operational")
            summary.assert_not_called()
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("RECOVERED", self.send.call_args.args[0])
        self.assert_vfv_report_has_no_gold_prices(self.send.call_args.args[0])

    def test_gold_summary_handles_one_or_both_missing(self):
        with patch.object(monitor, "report_price", side_effect=[ValueError("stale"), (D("55.78"), "12:30 PM ET")]):
            summary = monitor.gold_price_summary(DAY, self.session)
        self.assertIn("MNT.TO: Price unavailable", summary)
        self.assertIn("ZGLD.TO: <b>$55.78</b>", summary)
        with patch.object(monitor, "report_price", side_effect=ValueError("unavailable")):
            self.assertEqual(monitor.gold_price_summary(DAY, self.session).count("Price unavailable"), 2)

    def test_early_close_uses_daily_close(self):
        session = SimpleNamespace(iloc=[{"market_close":DAY.replace(hour=12, minute=0)}])
        history = pd.DataFrame({"Close":[100.5]}, index=pd.DatetimeIndex([DAY]))
        with patch.object(monitor.yf, "Ticker", return_value=SimpleNamespace(history=lambda **kw: history)):
            self.assertEqual(monitor.report_price(monitor.VFV_SYMBOL, DAY, session), (D("100.50"), "Session close"))

    def test_weekend_and_outside_hours(self):
        for now in (DAY.replace(hour=8), DAY.replace(hour=17, minute=15),
                    DAY + timedelta(days=4), DAY + timedelta(days=5)):
            self.assertFalse(monitor.market_open(now))

    def test_holiday_once_after_ten(self):
        now = DAY.replace(day=25, hour=10, minute=0)
        with patch.object(monitor, "datetime") as clock, patch.object(
            monitor, "market_session", return_value=SimpleNamespace(empty=True)
        ), patch.object(monitor, "load_state", return_value=self.state), patch.dict(os.environ, {"TEST_MODE":"false"}):
            clock.now.return_value = now.replace(hour=9, minute=45)
            monitor.main()
            self.send.assert_not_called()
            clock.now.return_value = now
            monitor.main()
            monitor.main()
        self.assertEqual(self.send.call_count, 1)
        self.assertIn("TSX MARKET HOLIDAY", self.send.call_args.args[0])

    def test_manual_telegram_test_mode(self):
        with patch.dict(os.environ, {"TEST_MODE":"true"}):
            monitor.main()
        self.assertIn("Running successfully!", self.send.call_args.args[0])

    def test_running_monitor_records_both_valid_pairs_without_extra_messages(self):
        now = DAY.replace(hour=11, minute=0)
        with patch.object(monitor, "datetime") as clock, patch.object(
            monitor, "market_session", return_value=self.session
        ), patch.object(monitor, "load_state", return_value=self.state), patch.dict(
            os.environ, {"TEST_MODE": "false", "GITHUB_RUN_ID": "1234", "GITHUB_RUN_ATTEMPT": "1"}
        ), patch.object(monitor, "get_price", side_effect=[
            (D("53.90"), now), (D("55.95"), now)
        ]), patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("1.00", now)):
            clock.now.return_value = now
            monitor.main()
        self.send.assert_not_called()
        with price_history.GOLD_HISTORY_FILE.open(newline="") as file:
            gold = list(csv.DictReader(file))
        with price_history.NAV_HISTORY_FILE.open(newline="") as file:
            nav = list(csv.DictReader(file))
        self.assertEqual(len(gold), 1)
        self.assertEqual(len(nav), 1)
        self.assertEqual(gold[0]["run_id"], "1234")
        self.assertEqual(gold[0]["mnt_price_cad"], "53.90")
        self.assertEqual(gold[0]["zgld_price_cad"], "55.95")
        self.assertEqual(gold[0]["difference_cad"], "-2.05")
        self.assertEqual(nav[0]["premium_discount_pct"], "1.0000")
        self.assertEqual(nav[0]["mnt_inav_cad"], "53.96")

    def test_history_records_valid_nav_after_both_threshold_alerts_already_sent(self):
        now = DAY.replace(hour=11, minute=0)
        today = now.date().isoformat()
        state = {"mnt_premium_alert_last_sent": today, "mnt_discount_alert_last_sent": today}
        history = price_history.RunPriceHistory(now)
        with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("5.00", now)) as fetch:
            monitor.mnt_nav(state, now, self.session, history=history)
        fetch.assert_called_once()
        self.send.assert_not_called()
        self.assertIsNotNone(history.nav_row)

    def test_history_keeps_valid_quote_when_alert_delivery_fails(self):
        history = price_history.RunPriceHistory(DAY)
        self.send.side_effect = RuntimeError("mock failure")
        with patch.object(monitor, "get_price", side_effect=[
            (D("55.00"), DAY), (D("53.00"), DAY)
        ]), self.assertRaises(RuntimeError):
            monitor.gold(self.state, DAY, self.session, history=history)
        with patch.object(monitor, "get_mnt_nav", return_value=self.nav_value("5.00")), self.assertRaises(RuntimeError):
            monitor.mnt_nav(self.state, DAY, self.session, history=history)
        history.persist()
        self.assertIn("55.00", price_history.GOLD_HISTORY_FILE.read_text())
        self.assertIn("5.0000", price_history.NAV_HISTORY_FILE.read_text())

    def test_history_logs_missing_inav_and_available_mnt(self):
        history = price_history.RunPriceHistory(DAY)
        self.page(mint_html(cad="N/A"))
        with patch.object(monitor, "get_price", return_value=(D("52.13"), DAY)):
            self.assertIn("Unavailable", monitor.mnt_nav(self.state, DAY, self.session, history))
        self.assertEqual(history.nav_row["status"], "INAV_UNAVAILABLE")
        self.assertEqual(history.nav_row["mnt_price_cad"], "52.13")
        self.assertEqual(history.nav_row["mnt_inav_cad"], "N/A")
        self.assertEqual(history.nav_row["premium_discount_pct"], "")
        self.send.assert_called_once()

    def test_history_keeps_stale_mnt_when_inav_unavailable_and_still_warns(self):
        history = price_history.RunPriceHistory(DAY)
        self.page(mint_html(cad="N/A"))
        stale = DAY - timedelta(hours=2)
        with patch.object(monitor, "get_price", side_effect=monitor.StalePrice("MNT.TO", D("52.13"), stale)):
            monitor.mnt_nav(self.state, DAY, self.session, history)
        self.assertEqual(history.nav_row["status"], "INAV_UNAVAILABLE")
        self.assertEqual(history.nav_row["mnt_price_cad"], "52.13")
        self.assertEqual(history.nav_row["mnt_quote_time_et"], stale.isoformat())
        self.assertEqual(history.nav_row["premium_discount_pct"], "")
        self.send.assert_called_once()

    def test_history_logs_available_inav_when_mnt_missing(self):
        history = price_history.RunPriceHistory(DAY)
        with patch.object(monitor, "fetch_mnt_inav", return_value=(D("53.96"), DAY)), patch.object(
            monitor, "get_price", side_effect=ValueError("No price data for MNT.TO")
        ):
            monitor.mnt_nav(self.state, DAY, self.session, history)
        self.assertEqual(history.nav_row["status"], "MNT_UNAVAILABLE")
        self.assertEqual(history.nav_row["mnt_price_cad"], "N/A")
        self.assertEqual(history.nav_row["mnt_inav_cad"], "53.96")
        self.assertEqual(history.nav_row["premium_discount_pct"], "")
        self.send.assert_called_once()

    def test_history_records_invalid_pairs_without_calculations(self):
        history = price_history.RunPriceHistory(DAY)
        with patch.object(monitor, "get_price", side_effect=ValueError("stale")):
            monitor.gold(self.state, DAY, self.session, history=history)
        with patch.object(monitor, "get_mnt_nav", side_effect=ValueError("invalid")):
            monitor.mnt_nav(self.state, DAY, self.session, history=history)
        history.persist()
        self.assertEqual(len(price_history.GOLD_HISTORY_FILE.read_text().splitlines()), 2)
        self.assertEqual(len(price_history.NAV_HISTORY_FILE.read_text().splitlines()), 2)
        self.assertEqual(history.gold_row["difference_cad"], "")
        self.assertEqual(history.nav_row["premium_discount_pct"], "")

    def test_main_checks_independent_vfv_ath_after_noon_report(self):
        now = DAY.replace(hour=14, minute=0)
        self.state["vfv_report_last_sent"] = "2026-12-29 12:00"
        with patch.object(monitor, "datetime") as clock, patch.object(
            monitor, "market_session", return_value=self.session
        ), patch.object(monitor, "load_state", return_value=self.state), patch.dict(
            os.environ, {"TEST_MODE": "false"}
        ), patch.object(monitor, "gold", return_value="Operational"), patch.object(
            monitor, "mnt_nav", return_value="Operational"
        ), patch.object(
            monitor, "etf_drawdown", return_value=(0.0, 105.0, 100.0, "01:55 PM ET")
        ) as drawdown:
            clock.now.return_value = now
            monitor.main()
            monitor.main()
        drawdown.assert_called_once_with("VFV.TO", now, self.session)
        self.send.assert_called_once()
        self.assertIn("New high: <b>$105.00</b> CAD", self.send.call_args.args[0])
        self.assertNotIn("QQC", self.send.call_args.args[0])

    def test_main_normal_noon_sends_only_one_combined_health_report(self):
        with patch.object(monitor, "datetime") as clock, patch.object(
            monitor, "market_session", return_value=self.session
        ), patch.object(monitor, "load_state", return_value=self.state), patch.dict(
            os.environ, {"TEST_MODE": "false"}
        ), patch.object(monitor, "gold", return_value="Operational"), patch.object(
            monitor, "get_mnt_nav", return_value=self.nav_value("1.00")
        ), patch.object(monitor, "vfv_health", return_value="VFV OK"):
            clock.now.return_value = DAY
            monitor.main()
            monitor.main()
        self.send.assert_called_once()
        self.assertIn("VFV OK", self.send.call_args.args[0])
        self.assertNotIn("MNT NAV monitor: <b>Operational</b>", self.send.call_args.args[0])
        self.assertNotIn("Premium:", self.send.call_args.args[0])

    def test_history_is_saved_on_every_valid_run_even_after_daily_report(self):
        later = DAY + timedelta(minutes=15)
        with patch.object(monitor, "datetime") as clock, patch.object(
            monitor, "market_session", return_value=self.session
        ), patch.object(monitor, "load_state", return_value=self.state), patch.dict(
            os.environ, {"TEST_MODE": "false", "GITHUB_RUN_ATTEMPT": "1"}
        ), patch.object(monitor, "get_price", side_effect=[
            (D("53.90"), DAY), (D("55.95"), DAY),
            (D("54.00"), later), (D("56.00"), later),
        ]), patch.object(monitor, "get_mnt_nav", side_effect=[
            self.nav_value("1.00", DAY), self.nav_value("1.50", later)
        ]), patch.object(monitor, "vfv_health", return_value="VFV OK"):
            for now, run_id in ((DAY, "100"), (later, "101")):
                clock.now.return_value = now
                with patch.dict(os.environ, {"GITHUB_RUN_ID": run_id}):
                    monitor.main()
        self.send.assert_called_once()
        for path in (price_history.GOLD_HISTORY_FILE, price_history.NAV_HISTORY_FILE):
            with path.open(newline="") as file:
                rows = list(csv.DictReader(file))
            self.assertEqual([row["run_id"] for row in rows], ["100", "101"])

    def test_main_nav_failure_is_visible_in_vfv_health_report(self):
        with patch.object(monitor, "datetime") as clock, patch.object(
            monitor, "market_session", return_value=self.session
        ), patch.object(monitor, "load_state", return_value=self.state), patch.dict(
            os.environ, {"TEST_MODE": "false"}
        ), patch.object(monitor, "gold", return_value="Operational"), patch.object(
            monitor, "mnt_nav", side_effect=RuntimeError("unexpected")
        ), patch.object(monitor, "vfv_health", return_value="VFV OK"):
            clock.now.return_value = DAY
            with self.assertRaises(SystemExit):
                monitor.main()
        self.send.assert_called_once()
        self.assertIn("MNT NAV monitor: <b>Failed - check GitHub logs</b>", self.send.call_args.args[0])

    def test_independent_monitors_on_error(self):
        with patch.object(monitor, "datetime") as clock, patch.object(
            monitor, "market_session", return_value=self.session
        ), patch.object(monitor, "load_state", return_value=self.state), patch.dict(
            os.environ, {"TEST_MODE":"false"}
        ), patch.object(monitor, "gold", side_effect=RuntimeError("mock")), patch.object(
            monitor, "mnt_nav", return_value="Operational"
        ) as nav, patch.object(monitor, "report") as report:
            clock.now.return_value = DAY
            with self.assertRaises(SystemExit) as err:
                monitor.main()
        self.assertEqual(err.exception.code, 1)
        nav.assert_called_once()
        report.assert_called_once_with(self.state, DAY, self.session, "Failed - check GitHub logs", "Operational")


    def test_weekly_coverage_records_independent_monitor_outcomes(self):
        with patch.object(monitor, "datetime") as clock, patch.object(
            monitor, "market_session", return_value=self.session
        ), patch.object(monitor, "load_state", return_value=self.state), patch.dict(
            os.environ, {"TEST_MODE": "false", "QQC_ALERT_ENABLED": "true",
                         "XCHP_ALERT_ENABLED": "false", "QQC_INCREASE_ALERT_ENABLED": "false",
                         "XCHP_INCREASE_ALERT_ENABLED": "false"}
        ), patch.object(monitor, "daily_decline", return_value="Unavailable"), patch.object(
            monitor, "gold", return_value="Operational"
        ), patch.object(monitor, "mnt_nav", return_value=monitor.WAITING_FOR_QUOTES), patch.object(
            monitor, "vfv_ath", return_value="Alert already sent"
        ), patch.object(monitor, "report", return_value={"vfv_report": True, "qqc_health": False}):
            clock.now.return_value = DAY
            monitor.main()
        checks = self.state["weekly_health"]["days"][DAY.date().isoformat()]
        self.assertEqual(checks, {
            "gold": True, "mnt_nav": False, "qqc_decline": False,
            "vfv_ath": True, "vfv_report": True, "qqc_health": False
        })
        self.send.assert_not_called()


    def test_manual_weekly_sample_sends_once_without_real_state(self):
        import sample_notifications as samples
        with patch.object(samples, "original_send") as delivery, patch.object(
            samples.time, "sleep"
        ), patch.object(monitor, "load_state") as load, patch.object(
            monitor, "save_state"
        ) as save, patch.object(monitor.RunPriceHistory, "persist") as persist:
            samples.main("weekly")
        delivery.assert_called_once()
        message = delivery.call_args.args[0]
        self.assertTrue(message.startswith("🧪 SAMPLE NOTIFICATION\n\n"))
        self.assertIn("MNT vs ZGLD: <b>4/5</b>", message)
        self.assertIn("MNT vs iNAV: <b>5/5</b>", message)
        self.assertIn("No valid check: Dec 15", message)
        self.assertIn("<b>REVIEW NEEDED</b>", message)
        load.assert_not_called()
        save.assert_not_called()
        persist.assert_not_called()


class PriceHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.gold_file = folder / "gold.csv"
        self.nav_file = folder / "nav.csv"
        self.enterContext(patch.object(price_history, "GOLD_HISTORY_FILE", self.gold_file))
        self.enterContext(patch.object(price_history, "NAV_HISTORY_FILE", self.nav_file))

    def rows(self, path):
        with path.open(newline="") as file:
            return list(csv.DictReader(file))

    def record(self, now, run_id, attempt="1", mnt="53.90"):
        with patch.dict(os.environ, {"GITHUB_RUN_ID": run_id, "GITHUB_RUN_ATTEMPT": attempt}):
            history = price_history.RunPriceHistory(now)
        history.record_gold(D(mnt), D("55.95"), now, now)
        history.record_nav(D("-1.5"), D(mnt), D("54.72"), now, now)
        history.persist()

    def test_day_31_removes_oldest_calendar_day_in_both_files(self):
        for i in range(30):
            self.record(DAY + timedelta(days=i), str(i))
        self.assertEqual(len(self.rows(self.gold_file)), 30)
        self.assertEqual(len(self.rows(self.nav_file)), 30)
        self.record(DAY + timedelta(days=30), "30")
        for file in (self.gold_file, self.nav_file):
            rows = self.rows(file)
            self.assertEqual(len(rows), 30)
            self.assertEqual(rows[0]["run_id"], "1")
            self.assertEqual(rows[-1]["run_id"], "30")

    def test_pruning_on_run_without_available_quotes(self):
        self.record(DAY, "1")
        price_history.RunPriceHistory(DAY + timedelta(days=30)).persist()
        self.assertEqual(self.rows(self.gold_file), [])
        self.assertEqual(self.rows(self.nav_file), [])

    def test_same_run_replaces_row_and_new_attempt_is_retained(self):
        self.record(DAY, "100", mnt="53.90")
        self.record(DAY, "100", mnt="54.00")
        self.record(DAY, "100", attempt="2", mnt="54.10")
        for file in (self.gold_file, self.nav_file):
            rows = self.rows(file)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["mnt_price_cad"], "54.00")
            self.assertEqual(rows[1]["mnt_price_cad"], "54.10")

    def test_legacy_csv_header_is_migrated_without_losing_rows(self):
        self.record(DAY, "100")
        for path, fields in ((self.gold_file, price_history.GOLD_FIELDS), (self.nav_file, price_history.NAV_FIELDS)):
            [row] = self.rows(path)
            with path.open("w", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=fields[:-2], extrasaction="ignore")
                writer.writeheader()
                writer.writerow(row)
        self.record(DAY + timedelta(days=1), "101")
        for path in (self.gold_file, self.nav_file):
            rows = self.rows(path)
            self.assertEqual([row["run_id"] for row in rows], ["100", "101"])
            self.assertEqual([row["status"] for row in rows], ["VALID", "VALID"])
            self.assertEqual(rows[0]["mnt_price_cad"], "53.90")

    def test_corrupt_file_is_not_overwritten_and_other_still_saved(self):
        self.gold_file.write_text("invalid header\\n")
        with self.assertRaises(RuntimeError):
            self.record(DAY, "1")
        self.assertEqual(self.gold_file.read_text(), "invalid header\\n")
        self.assertEqual(len(self.rows(self.nav_file)), 1)


class StateTests(unittest.TestCase):
    def test_state_file_roundtrip_and_empty_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            with patch.object(monitor, "STATE_FILE", path):
                self.assertIn("mnt_premium_alert_last_sent", monitor.load_state())
                monitor.save_state({"gold_alert_last_sent":"2026-12-29"})
                self.assertEqual(monitor.load_state(), {"gold_alert_last_sent":"2026-12-29"})
                path.write_text("")
                with self.assertRaisesRegex(RuntimeError, "Restore the last valid state"):
                    monitor.load_state()
                self.assertEqual(path.read_text(), "")

    def test_malformed_state_not_reset(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            raw = '{"gold_alert_last_sent":'
            path.write_text(raw)
            with patch.object(monitor, "STATE_FILE", path):
                with self.assertRaisesRegex(RuntimeError, "Cannot read valid state.json"):
                    monitor.load_state()
            self.assertEqual(path.read_text(), raw)

    def test_invalid_state_fields_rejected(self):
        for invalid in (
            [],
            None,
            {"mnt_above": "false"},
            {"vfv_ath_alert_last_sent": "invalid"},
            {"vfv_last_announced_peak": -1},
            {"vfv_last_announced_peak": float("nan")},
            {"vfv_last_announced_peak": True},
            {"gold_alert_last_sent": "2026-02-30"},
            {"vfv_report_last_sent": "nonsense"},
            {"mnt_nav_report_last_sent": None},
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(RuntimeError, "Invalid state.json field"):
                    monitor.validate_state(invalid)

    def test_future_state_dates_rejected_without_reset(self):
        for state in (
            {"vfv_report_last_sent": "2099-01-01 12:00"},
            {"vfv_report_last_sent": "2026-12-29 13:00"},
            {"vfv_fail_alert_sent": "2026-12-30"},
            {"gold_alert_last_sent": "2026-12-30"},
        ):
            with self.subTest(state=state), self.assertRaisesRegex(RuntimeError, "Invalid state.json field"):
                monitor.validate_state(state, now=DAY)
        monitor.validate_state({"vfv_report_last_sent": "2026-12-29 12:00",
                                "gold_alert_last_sent": "2026-12-29"}, now=DAY)

    def test_legacy_and_current_state_fields_preserved(self):
        state = {
            "mnt_above": True,
            "vfv_last_announced_peak": 100.25,
            "vfv_report_last_sent": "2026-12-29 12:30",
            "vfv_fail_alert_sent": "2026-12-28",
            "gold_alert_last_sent": "",
            "mnt_nav_report_last_sent": "2026-12-29",
            "legacy_key": "keep"
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text(json.dumps(state))
            with patch.object(monitor, "STATE_FILE", path):
                self.assertEqual(monitor.load_state(), state)

    def test_corrupt_state_stops_monitor_before_sending(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text("{")
            with (
                patch.object(monitor, "STATE_FILE", path),
                patch.object(monitor, "datetime") as clock,
                patch.object(monitor, "market_session", return_value=session_for(DAY)),
                patch.object(monitor, "send_telegram") as send,
                patch.dict(os.environ, {"TEST_MODE": "false"}),
            ):
                clock.now.return_value = DAY
                with self.assertRaisesRegex(RuntimeError, "Restore the last valid state"):
                    monitor.main()
                send.assert_not_called()
            self.assertEqual(path.read_text(), "{")


if __name__ == "__main__":
    unittest.main(verbosity=2)
