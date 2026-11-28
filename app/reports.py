"""Daily rental monitoring and the manager reports (utilization and revenue), with CSV/PDF export."""

import csv
from datetime import date, timedelta
import io
from pathlib import Path

from app.database import get_connection

REPORT_GROUPS = {"model": "Vehicle model", "vehicle_type": "Vehicle type", "category": "Category"}


def default_report_period() -> tuple[date, date]:
    today = date.today()
    return today - timedelta(days=29), today


def daily_activity(database: Path, branch: str, day: date) -> dict[str, list[dict]]:
    """One branch's confirmed bookings grouped for one day.

    Each booking appears in a single group. A return recorded on the day wins over
    the pickup, pickup over the scheduled return, and everything else is on rent.
    """
    day_text = day.isoformat()
    with get_connection(database) as connection:
        rows = connection.execute(
            "SELECT reservations.*, users.name AS customer_name FROM reservations "
            "JOIN users ON users.id = reservations.user_id "
            "WHERE reservations.status = 'confirmed' AND reservations.branch = ? COLLATE NOCASE "
            "AND (substr(reservations.pickup, 1, 10) <= ? AND substr(reservations.return_time, 1, 10) >= ? "
            "OR substr(reservations.returned_at, 1, 10) = ?) "
            "ORDER BY reservations.pickup", (branch, day_text, day_text, day_text)).fetchall()
    groups: dict[str, list[dict]] = {"pickups": [], "active": [], "returns": [], "returned": []}
    for row in rows:
        item = dict(row)
        if item["returned_at"]:
            if item["returned_at"][:10] == day_text:
                groups["returned"].append(item)
        elif item["pickup"][:10] == day_text:
            groups["pickups"].append(item)
        elif item["return_time"][:10] == day_text:
            groups["returns"].append(item)
        else:
            groups["active"].append(item)
    groups["pickups"].sort(key=lambda item: item["pickup"])
    groups["returns"].sort(key=lambda item: item["return_time"])
    groups["returned"].sort(key=lambda item: item["returned_at"])
    return groups


def utilization_report(database: Path, branch: str, start: date, end: date, group_by: str) -> list[dict]:
    """Confirmed bookings picked up inside the period, grouped and ranked by rentals."""
    column = {"model": "reservations.vehicle_name", "vehicle_type": "vehicles.vehicle_type",
              "category": "vehicles.category"}[group_by]
    clauses = ["reservations.status = 'confirmed'", "substr(reservations.pickup, 1, 10) BETWEEN ? AND ?"]
    args: list = [start.isoformat(), end.isoformat()]
    if branch:
        clauses.append("reservations.branch = ? COLLATE NOCASE")
        args.append(branch)
    with get_connection(database) as connection:
        rows = connection.execute(
            f"SELECT {column} AS label, COUNT(*) AS rentals, SUM(reservations.charged_days) AS rental_days "
            "FROM reservations JOIN vehicles ON vehicles.id = reservations.vehicle_id "
            "WHERE " + " AND ".join(clauses) + f" GROUP BY {column} ORDER BY rentals DESC, label",
            args).fetchall()
    return [dict(row) for row in rows]


# ---- REP-01: CSV export ----------------------------------------------------------

def utilization_csv(rows: list[dict], group_label: str, branch: str, start: str, end: str) -> str:
    """REP-01 backlog: report available in CSV format for executive review.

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
    """REP-02 / FR9.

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


def revenue_csv(rows: list[dict], granularity: str, branch: str, start: str, end: str) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Revenue summary"])
    writer.writerow(["Branch", branch or "All branches"])
    writer.writerow(["Period", f"{start} to {end}"])
    writer.writerow(["Totals", REVENUE_GRANULARITY[granularity]])
    writer.writerow([])
    writer.writerow(["Day" if granularity == "daily" else "Month", "Bookings", "Revenue ($)"])
    for row in rows:
        writer.writerow([row["period"], row["bookings"], f"{row['revenue_cents'] / 100:.2f}"])
    writer.writerow(["Total", sum(row["bookings"] for row in rows),
                     f"{sum(row['revenue_cents'] for row in rows) / 100:.2f}"])
    return out.getvalue()


def utilization_pdf(rows: list[dict], group_label: str, branch: str, start: str, end: str, generated: str) -> bytes:
    from app.pdf import build_pdf, table_lines
    total = sum(row["rentals"] for row in rows)
    table = table_lines(["Rank", group_label, "Rentals", "Rental days", "Share"],
                        [[rank, row["display"], row["rentals"], row["rental_days"], f"{row['share']}%"]
                         for rank, row in enumerate(rows, start=1)], {0, 2, 3, 4})
    if not rows:
        table = ["No rentals in this period."]
    return build_pdf("Vehicle utilization report",
                     [f"Branch: {branch or 'All branches'}", f"Period: {start} to {end}",
                      f"Total rentals: {total}   Grouped by: {group_label.lower()}"],
                     table, f"Car Rental System - generated {generated} - confirmed bookings only, no customer data")


def revenue_pdf(rows: list[dict], granularity: str, branch: str, start: str, end: str, generated: str) -> bytes:
    from app.pdf import build_pdf, table_lines
    total_cents = sum(row["revenue_cents"] for row in rows)
    bookings = sum(row["bookings"] for row in rows)
    table = table_lines(["Day" if granularity == "daily" else "Month", "Bookings", "Revenue"],
                        [[row["period"], row["bookings"], f"${row['revenue_cents'] / 100:,.2f}"] for row in rows]
                        + [["Total", bookings, f"${total_cents / 100:,.2f}"]], {1, 2})
    return build_pdf("Revenue summary",
                     [f"Branch: {branch or 'All branches'}", f"Period: {start} to {end}",
                      f"{REVENUE_GRANULARITY[granularity]} totals   Bookings: {bookings}   Revenue: ${total_cents / 100:,.2f}"],
                     table, f"Car Rental System - generated {generated} - cancelled bookings excluded")
