# Gold and VFV price monitor

A Python 3.12 monitor for the TSX that sends notifications through Telegram. Prices are in CAD and all monitoring times use America/Toronto.

## Alerts and reports

- **QQC daily decline:** alert once per TSX trading day when QQC.TO falls by at least the configured `QQC_DECLINE_PCT` from the previous trading session’s close. Set the positive magnitude in `.github/workflows/monitor.yml` to adjust the inclusive threshold. Checks retry on unavailable data; no alerts on stale quotes or outside the session. Set `QQC_ALERT_ENABLED: "false"` to skip this check without changing its threshold; set it back to `"true"` to resume. Other monitors are unaffected.
- **MNT vs ZGLD:** one alert per trading day if MNT.TO is at least $0.01 above ZGLD.TO. Set `GOLD_CROSSOVER_ALERT_ENABLED: "false"` in `.github/workflows/monitor.yml` to mute crossover notifications without stopping price checks, CSV history, or VFV gold monitor warnings. Set it to `"true"` to resume; the switch defaults to enabled if absent. Muting does not mark an alert as sent.
- **MNT iNAV:** compares Yahoo Finance's CAD MNT quote against the Royal Canadian Mint's CAD intraday indicative NAV, not its closing NAV. A premium strictly above the configured `MNT_PREMIUM_PCT` or discount strictly below the negative of `MNT_DISCOUNT_PCT` triggers a separate alert, at most once per direction per trading day.
- **MNT iNAV health:** the monitor checks the data every scheduled run during the TSX session and reports non-operational statuses inside the daily VFV message (no separate daily iNAV report or routine premium/discount percentage). Standalone threshold alerts keep both prices and timestamps. If data is unavailable or invalid, a warning is sent once per trading day at or after noon, including failures after an earlier successful check. A valid same-day MNT quote older than 60 minutes, or a timestamp gap over 30 minutes between either gold pair, is logged and retried silently (no Telegram warning or VFV report status). Stale iNAV, missing data and invalid timestamps still require attention. Low volume may explain stale MNT quotes, but the monitor cannot establish their cause. Monitoring retries throughout the session.
- **VFV all-time high:** a separate congratulations notification with the previous and new highs in CAD and the dollar and percentage increase, checked every scheduled run during the TSX session until one alert is sent that trading day. It compares the current session high against previous historical highs and the last announced high. If data is unavailable, it retries silently. QQC does not send an all-time-high alert.
- **VFV and QQC health:** the existing daily report at or after 12:00 PM ET includes each ETF’s drawdown from its own historical high, using the same health meter and fresh-quote validation. It also includes actionable gold or MNT NAV status, but no routine Operational lines or MNT/ZGLD price summaries. Crossover, iNAV and QQC daily movement threshold alerts remain separate. Unavailable VFV data prompts one warning per day and retries on subsequent monitoring runs. If QQC data is unavailable, the report shows that and still sends VFV; there is no separate QQC recovery notification. QQC health is independent of the QQC daily-move alert switches.
- **XCHP daily decline:** alert once per TSX trading day when XCHP.TO falls by at least the configured `XCHP_DECLINE_PCT` from the previous trading session’s close. Set the positive magnitude in `.github/workflows/monitor.yml` to adjust the inclusive threshold. The workflow setting is the only production threshold; if enabled and the setting is missing or invalid, the XCHP check fails rather than using a fallback. Checks retry on unavailable data; no alerts on stale quotes or outside the session. Set `XCHP_ALERT_ENABLED: "false"` to skip this check without changing its threshold; set it back to `"true"` to resume. Other monitors are unaffected.
- **QQC and XCHP daily increase:** send a separate green alert when the ETF rises by at least `QQC_INCREASE_PCT` or `XCHP_INCREASE_PCT` from the previous TSX trading session close. The thresholds and independent `QQC_INCREASE_ALERT_ENABLED` / `XCHP_INCREASE_ALERT_ENABLED` switches are in `monitor.yml`. Each ETF can send at most one increase and one decline alert per trading day. The same freshness and trading-session rules apply to both directions. Missing or invalid enabled thresholds do not fall back to hardcoded values.
- Weekday TSX holidays generate one notification at or after 10 AM. There are no regular weekend notifications.

For intraday checks, the monitor accepts same-day quotes and verified iNAV timestamps at most 60 minutes old. MNT/ZGLD and MNT/iNAV timestamps must be within 30 minutes of each other. The TSX calendar handles holidays and early closures; intraday alerts stop at market close.

VFV and QQC drawdown meter: 🟢🟢🟢🟢 NORMAL (below 5%), 🔴🟢🟢🟢 MILD DECLINE (5% to below 10%), 🔴🔴🟢🟢 SIGNIFICANT DECLINE (10% to below 15%), 🔴🔴🔴🟢 MAJOR DECLINE (15% to below 20%), and 🔴🔴🔴🔴 SEVERE DECLINE (20% or more).

## Setup

1. Configure GitHub Actions repository secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Never commit a real token or chat ID.
2. Set the external cron service to dispatch `.github/workflows/monitor.yml` on `master` every 15 minutes during the desired weekday monitoring window. The workflow uses `workflow_dispatch`, not GitHub's built-in schedule. Verify the cron service uses Toronto time, including daylight saving time.
3. The Python monitor has an outer weekday window of 9:30 AM through 5:00 PM ET; the exchange calendar controls actual trading hours.
4. Keep write access for the production workflow so it can commit updated `state.json`. The workflow serializes runs with a concurrency group. Test workflows use read-only repository permissions.

## Gold NAV thresholds

Edit `MNT_PREMIUM_PCT` and `MNT_DISCOUNT_PCT` in the Monitor prices step of `.github/workflows/monitor.yml`. Use positive percentage magnitudes: discount 4 means below -4%. All six production percentage settings (QQC and XCHP decline/increase, MNT premium and discount) come exclusively from `monitor.yml`. Missing or invalid settings fail the corresponding enabled threshold check instead of falling back to a Python default. Exact threshold values are not alerts, and the MNT/ZGLD crossover remains unchanged. Set `MNT_NAV_ALERT_ENABLED: "false"` to mute both premium and discount alerts while keeping iNAV checks, CSV history, health reports and unavailable-data warnings active. Set it back to `"true"` to resume.

## 30-day price history

The production workflow records available price observations and their validation status on each open-market run, saving two CSV files in the repository:

- `mnt_zgld_history.csv`: date/time (ET), GitHub run ID and attempt, MNT and ZGLD prices in CAD, dollar difference, and both quote timestamps.
- `mnt_inav_history.csv`: date/time (ET), run ID and attempt, MNT market price and CAD iNAV, signed premium/discount percentage, and both source timestamps.

A valid observation is stored even if no threshold alert is due or a Telegram delivery fails. Skipped pairs are also recorded with the available original prices and timestamps, a status and reason; missing prices are N/A and unverified differences/percentages are blank. Examples: STALE_MNT, STALE_INAV, UNSYNCHRONIZED, INAV_UNAVAILABLE. Existing CSV headers are migrated automatically while keeping retained rows. Each run prunes entries older than the current ET date minus 29 days, including runs outside trading hours; no weekend or holiday data is invented. Repeated run ID/attempt replaces its existing row; a rerun with a new attempt is kept separately. These files are committed automatically with `state.json`. The rolling 30-day limit applies to the current CSV contents, not prior Git commits, which retain historical versions. No new Telegram price summaries are sent; the daily VFV report shows gold and MNT NAV statuses only when attention is required, and threshold alerts retain prices.

## Tests

- Run offline regression tests locally with `python -m unittest discover -v -p 'test_*monitor.py'` after installing `requirements.txt`. These tests mock market data, Telegram and state writes; no real credentials are needed.
- **Unit Tests:** automatically runs state validation and the offline tests on pull requests and relevant pushes to master; it can also be dispatched manually.
- **Test All Notifications:** manually sends 17 labeled sample messages using simulated data, fixed test-only threshold fixtures and the actual notification code; does not change state. Select `health` in the manual workflow input to send only one combined VFV/QQC health sample, select `weekly` for one simulated weekly monitor health report (no live data or state changes), or `all` (default) for the original 17.
- **Test iNav Live:** manually sends one real-data diagnostic. Use during trading hours to verify live Mint and Yahoo Finance comparison. A holiday or unavailable-data diagnostic is not proof of a valid live comparison.
- **Test Cron:** manually sends four Telegram connectivity messages at five-minute intervals.

## Weekly monitor health

The existing monitor sends one technical health summary on Fridays at or after 3:30 PM ET (including Friday holidays when the scheduler runs). It reports trading days with at least one successful check for MNT/ZGLD, MNT/iNAV, VFV ATH, VFV and QQC health reports, and enabled daily movement alerts. A missing day or a day without any valid check is highlighted. Exchange holidays and dates before tracking began are excluded. The first week may be partial; this is coverage through report time, not a guarantee that every run or alert was delivered. Disabled optional monitors are omitted unless enabled during the week. No independent scheduler or extra market-data request is needed. Coverage is kept in the existing state file for 30 calendar days, and the weekly report is marked sent only after Telegram confirms delivery. A failed send can retry on subsequent Friday runs. A stopped scheduler cannot deliver a report.

## State and reliability

Preserve `state.json` when updating the code. State changes are written atomically and the workflow commits them to the repository. If the file contains malformed JSON or invalid recognized fields, monitoring fails safely without silently resetting alert history. Restore the last valid state from Git history before retrying.

Market data and external scheduling may be delayed or unavailable. A run can miss a brief threshold crossing between checks; a Telegram send followed by a failed state commit can cause a duplicate on the next run. GitHub Actions logs and the external cron service's failure notifications help diagnose outages. The monitor retrieves the same JSON endpoint used by the Mint's intraday table (`/umbraco/surface/Investors/GetIntraday?metalExchange=Tsx_Gold`). It reads the CAD `intradayAlt.etrPrice` and its `date` (timezone-aware ISO 8601 converted to Toronto time), never the USD iNAV or the daily NAV. The HTML page initially contains N/A placeholders; no browser automation is required. Invalid JSON, missing values or timestamps, and stale observations are rejected and retried on later monitoring runs. The legacy HTML parser uses MDY for browser-formatted dates.

Direct dependency versions in `requirements.txt` are pinned to those installed by the successful sample-notification workflow. They are not a complete transitive dependency lockfile.
