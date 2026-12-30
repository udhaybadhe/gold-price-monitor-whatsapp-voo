"""Rolling CSV history for valid and skipped market-price observations."""
import csv
import os
from datetime import date, timedelta
from pathlib import Path

GOLD_HISTORY_FILE = Path(__file__).with_name("mnt_zgld_history.csv")
NAV_HISTORY_FILE = Path(__file__).with_name("mnt_inav_history.csv")
RETENTION_DAYS = 30

RUN_FIELDS = ("date_et", "run_time_et", "run_id", "run_attempt")
GOLD_FIELDS = RUN_FIELDS + (
    "mnt_price_cad", "zgld_price_cad", "difference_cad",
    "mnt_quote_time_et", "zgld_quote_time_et", "status", "reason",
)
NAV_FIELDS = RUN_FIELDS + (
    "mnt_price_cad", "mnt_inav_cad", "premium_discount_pct",
    "mnt_quote_time_et", "inav_time_et", "status", "reason",
)


def _timestamp(value, tz):
    return "" if value is None else value.astimezone(tz).isoformat()


def _price(value):
    return "N/A" if value is None else format(value, "f")


def _update_csv(path, fields, today, new_row):
    """Keep today and the preceding 29 calendar dates; replace a repeat run."""
    cutoff = today - timedelta(days=RETENTION_DAYS - 1)
    existing = []
    migrate = False
    exists = path.exists()
    if exists:
        with path.open("r", encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            # Accept only the exact previous schema; keep old observations.
            migrate = reader.fieldnames == list(fields[:-2])
            if not migrate and reader.fieldnames != list(fields):
                raise ValueError(f"Unexpected history CSV header: {path.name}")
            existing = list(reader)
            if migrate:
                for row in existing:
                    status = "VALID_UNVERIFIED_INAV" if row.get("inav_time_et") == "" else "VALID"
                    row.update(status=status, reason="")

    rows = []
    for row in existing:
        if None in row or any(row.get(field) is None for field in fields):
            raise ValueError(f"Invalid history CSV row: {path.name}")
        recorded = date.fromisoformat(row["date_et"])
        if recorded > today:
            raise ValueError(f"Future history date: {path.name}")
        if recorded >= cutoff:
            rows.append(row)

    if new_row is not None:
        key = (new_row["run_id"], new_row["run_attempt"])
        rows = [
            row for row in rows
            if (row["run_id"], row["run_attempt"]) != key
        ]
        rows.append(new_row)

    rows.sort(key=lambda row: (row["run_time_et"], row["run_id"], row["run_attempt"]))
    if exists and not migrate and rows == existing:
        return

    temporary = path.with_suffix(".csv.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class RunPriceHistory:
    def __init__(self, now):
        self.now = now
        self.run = {
            "date_et": now.date().isoformat(),
            "run_time_et": now.isoformat(),
            "run_id": os.getenv("GITHUB_RUN_ID") or f"local-{now.isoformat()}",
            "run_attempt": os.getenv("GITHUB_RUN_ATTEMPT") or "1",
        }
        self.gold_row = None
        self.nav_row = None

    def record_gold(self, mnt, zgld, mnt_time, zgld_time, *, status="VALID", reason=""):
        valid = status == "VALID"
        self.gold_row = {
            **self.run,
            "mnt_price_cad": _price(mnt),
            "zgld_price_cad": _price(zgld),
            "difference_cad": format(mnt - zgld, "f") if valid else "",
            "mnt_quote_time_et": _timestamp(mnt_time, self.now.tzinfo),
            "zgld_quote_time_et": _timestamp(zgld_time, self.now.tzinfo),
            "status": status,
            "reason": reason,
        }

    def record_nav(self, premium, price, nav, nav_time, quote_time, *, status="VALID", reason=""):
        if status == "VALID" and nav_time is None:
            status = "VALID_UNVERIFIED_INAV"
        self.nav_row = {
            **self.run,
            "mnt_price_cad": _price(price),
            "mnt_inav_cad": _price(nav),
            "premium_discount_pct": format(premium, ".4f") if premium is not None and status.startswith("VALID") else "",
            "mnt_quote_time_et": _timestamp(quote_time, self.now.tzinfo),
            "inav_time_et": _timestamp(nav_time, self.now.tzinfo),
            "status": status,
            "reason": reason,
        }

    def persist(self):
        # Persist the two independent observations even if the other file fails.
        failures = []
        for path, fields, row in (
            (GOLD_HISTORY_FILE, GOLD_FIELDS, self.gold_row),
            (NAV_HISTORY_FILE, NAV_FIELDS, self.nav_row),
        ):
            try:
                _update_csv(path, fields, self.now.date(), row)
            except (ValueError, OSError, csv.Error) as exc:
                print(f"Price history error ({path.name}): {type(exc).__name__}")
                failures.append(path.name)
        if failures:
            raise RuntimeError("Unable to save price history: " + ", ".join(failures))
