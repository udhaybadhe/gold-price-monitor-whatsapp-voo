"""Track daily monitor coverage and send one Friday summary from the existing job."""
from datetime import date, timedelta

REPORT_TIME = (15, 30)  # Toronto time; within the existing cron window.
KEY = "weekly_health"
LABELS = {
    "gold": "MNT vs ZGLD",
    "mnt_nav": "MNT vs iNAV",
    "qqc_decline": "QQC decline",
    "vfv_ath": "VFV ATH",
    "vfv_report": "VFV health report",
    "qqc_health": "QQC health report",
    "qqc_increase": "QQC increase",
    "xchp_decline": "XCHP decline",
    "xchp_increase": "XCHP increase",
}


def successful(result):
    """No threshold crossing is a successful check too."""
    return isinstance(result, str) and result in (
        "Operational", "Alert sent", "Alert already sent"
    )


def _ledger(state):
    ledger = state.get(KEY)
    if ledger is None:
        return None
    if not isinstance(ledger, dict) or not isinstance(ledger.get("days"), dict):
        raise ValueError("Invalid weekly health ledger")
    started = date.fromisoformat(ledger["started"])
    last_sent = ledger.get("last_sent")
    if last_sent is not None:
        date.fromisoformat(last_sent)
    for day, checks in ledger["days"].items():
        if date.fromisoformat(day) < started or not isinstance(checks, dict):
            raise ValueError("Invalid weekly health day")
        if any(name not in LABELS or type(ok) is not bool for name, ok in checks.items()):
            raise ValueError("Invalid weekly health check")
    return ledger


def record_day(state, now, results, save):
    """Remember whether each enabled check ever succeeded today; do not erase success on a retry."""
    today = now.date()
    day = today.isoformat()
    ledger = _ledger(state)
    if ledger is None:
        ledger = {"started": day, "days": {}}
    old_days = ledger["days"]
    cutoff = (today - timedelta(days=29)).isoformat()
    days = {d: checks for d, checks in old_days.items() if cutoff <= d <= day}
    prior = days.get(day, {})
    current = dict(prior)
    for name, ok in results.items():
        if name not in LABELS or type(ok) is not bool:
            raise ValueError("Invalid weekly health result")
        current[name] = prior.get(name, False) or ok
    days[day] = current
    updated = {**ledger, "days": days}
    if state.get(KEY) != updated:
        state[KEY] = updated
        save(state)


def send_if_due(state, now, enabled, trading_dates, send, save):
    """Send once on Friday at/after 15:30 ET, including Friday holidays."""
    if now.weekday() != 4 or (now.hour, now.minute) < REPORT_TIME:
        return False
    ledger = _ledger(state)
    if ledger is None:
        return False
    today = now.date()
    monday = today - timedelta(days=4)
    week = monday.isoformat()
    if ledger.get("last_sent") == week:
        return False

    # Do not mark days before installation as failures. Exclude exchange holidays.
    started = date.fromisoformat(ledger["started"])
    dates = sorted({d for d in trading_dates(monday, today) if max(monday, started) <= d <= today})
    days = ledger["days"]
    lines = ["🛡️ <b>WEEKLY MONITOR HEALTH</b>", "",
             f"Week: {monday:%b %d} – {today:%b %d, %Y}",
             "Trading days with at least one valid check:"]
    if started > monday:
        lines.append(f"Tracking started: {started:%b %d} (partial week)")
    lines.append("")
    healthy = bool(dates)
    if not dates:
        lines.append("No tracked trading days this week.")
    for name, label in LABELS.items():
        # Include monitors enabled during the week. A missing entire day is
        # expected for checks enabled now; an explicitly disabled check is omitted.
        expected = [d for d in dates if (
            name in days.get(d.isoformat(), {}) or
            (d.isoformat() not in days and name in enabled)
        )]
        if not expected:
            continue
        missed = [d for d in expected if not days.get(d.isoformat(), {}).get(name, False)]
        healthy = healthy and not missed
        icon = "✅" if not missed else "⚠️"
        lines.append(f"{icon} {label}: <b>{len(expected) - len(missed)}/{len(expected)}</b>")
        if missed:
            lines.append("  No valid check: " + ", ".join(d.strftime("%b %d") for d in missed))

    lines.extend(["", "✅ <b>HEALTHY</b>" if healthy else "⚠️ <b>REVIEW NEEDED</b>",
                  "", f"🕒 Checked: {now:%Y-%m-%d %I:%M %p} ET"])
    send("\n".join(lines))
    # Only mark sent after Telegram confirms delivery; failed sends retry.
    state[KEY] = {**ledger, "last_sent": week}
    save(state)
    return True
