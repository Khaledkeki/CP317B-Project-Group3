"""Sprint 3 PLACEHOLDER backend for the frontend pages (REP-01 finish, REP-02, UI-04 24-hour rule).

BACKEND OWNER: these are minimal stand-ins so the pages can be built and demoed.
Keep the names, arguments, and return shapes (templates and routes depend on them)
and move the real logic where it belongs (e.g. app/reports.py, app/reservations.py).
"""

import csv
from datetime import date, datetime, timedelta
import io
from pathlib import Path

from app.database import get_connection

# ---- UI-04: 24-hour cancellation rule ---------------------------------------------

CANCEL_CUTOFF_HOURS = 24


def apply_cancel_policy(info: dict, booking) -> dict:
    """BACKEND: replace. UI-04 backlog: "Cancellations allowed up to 24 hours prior to pick-up."

    Takes a dict that already has "phase" and "can_cancel" (from booking_phase or
    rental_history) plus the booking row, and returns a copy with:
      "cancel_deadline": "YYYY-MM-DDTHH:MM" (pickup minus 24 hours),
      "cancel_closed": True when the booking is upcoming but inside the 24-hour window,
      "can_cancel": False when cancel_closed is True.
    The server must enforce the same rule in cancel_reservation (see is_cancel_closed).
    """
    pickup = datetime.fromisoformat(booking["pickup"])
    deadline = pickup - timedelta(hours=CANCEL_CUTOFF_HOURS)
    closed = info.get("phase") == "upcoming" and datetime.now() >= deadline
    return {**info, "cancel_deadline": deadline.strftime("%Y-%m-%dT%H:%M"), "cancel_closed": closed,
            "can_cancel": bool(info.get("can_cancel")) and not closed}


def is_cancel_closed(booking) -> bool:
    """BACKEND: replace. True when an upcoming booking is within 24 hours of pickup."""
    pickup = datetime.fromisoformat(booking["pickup"])
    return booking["status"] == "confirmed" and datetime.now() >= pickup - timedelta(hours=CANCEL_CUTOFF_HOURS)


# ---- REP-01: CSV export ----------------------------------------------------------

def utilization_csv(rows: list[dict], group_label: str, branch: str, start: str, end: str) -> str:
    """BACKEND: replace. REP-01 backlog: report available in CSV format for executive review.

    rows are the utilization rows shown on the page (label/display, rentals,
    rental_days, share). Returns the CSV file text. Aggregates only; no customer data.
    """
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Vehicle utilization report"])
    writer.writerow(["Branch", branch or "All branches"])
    writer.writerow(["Period", f"{start} to {end}"])
    writer.writerow([])
    writer.writerow(["Rank", group_label, "Rentals", "Rental days", "Share of rentals (%)"])
    for rank, row in enumerate(rows, start=1):
        writer.writerow([rank, _safe_cell(row["display"]), row["rentals"], row["rental_days"], row["share"]])
    return out.getvalue()


def _safe_cell(value: str) -> str:
    # Stop spreadsheet apps treating vehicle names as formulas.
    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


# ---- REP-02: revenue summary -----------------------------------------------------

REVENUE_GRANULARITY = {"daily": "Daily", "monthly": "Monthly"}


def revenue_summary(database: Path, branch: str, start: date, end: date, granularity: str) -> list[dict]:
    """BACKEND: replace. REP-02 / FR9.

    Revenue and booking counts per day or month for confirmed (not cancelled)
    bookings whose pickup falls in start..end inclusive, optionally for one branch
    ("" = all). Revenue basis: the booking's saved total_cents. Every period in the
    range is returned, including ones with no bookings, oldest first:
    {"period": "YYYY-MM-DD" or "YYYY-MM", "bookings": int, "revenue_cents": int}.
    """
    width = 10 if granularity == "daily" else 7
    clauses = ["status = 'confirmed'", "substr(pickup, 1, 10) BETWEEN ? AND ?"]
    args: list = [start.isoformat(), end.isoformat()]
    if branch:
        clauses.append("branch = ? COLLATE NOCASE")
        args.append(branch)
    with get_connection(database) as connection:
        found = {row["period"]: row for row in connection.execute(
            f"SELECT substr(pickup, 1, {width}) AS period, COUNT(*) AS bookings, SUM(total_cents) AS revenue_cents "
            "FROM reservations WHERE " + " AND ".join(clauses) + " GROUP BY period", args)}
    periods = []
    day = start
    while day <= end:
        key = day.isoformat()[:width]
        if not periods or periods[-1] != key:
            periods.append(key)
        day += timedelta(days=1)
    return [{"period": key, "bookings": found[key]["bookings"] if key in found else 0,
             "revenue_cents": found[key]["revenue_cents"] if key in found else 0} for key in periods]
