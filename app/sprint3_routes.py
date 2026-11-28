"""Sprint 3 pages: revenue summary report (REP-02).

Data comes from app.sprint3_placeholders, which the backend owner will replace.
"""

from datetime import date

from fastapi import APIRouter, Depends, Request

from app.accounts import page
from app.reservations import money
from app.sprint2_routes import report_filters, require_manager
from app.sprint3_placeholders import REVENUE_GRANULARITY, revenue_summary

router = APIRouter()


def period_label(period: str, granularity: str) -> str:
    parsed = date.fromisoformat(period if granularity == "daily" else period + "-01")
    return parsed.strftime("%a %b %d, %Y" if granularity == "daily" else "%B %Y")


@router.get("/manager/reports/revenue", include_in_schema=False, dependencies=[Depends(require_manager)])
def revenue(request: Request, branch: str = "", start: str = "", end: str = "", granularity: str = "daily"):
    start_day, end_day, branches, errors = report_filters(request, branch, start, end)
    if granularity not in REVENUE_GRANULARITY:
        errors["granularity"] = "Choose daily or monthly totals."
        granularity = "daily"
    rows = [] if errors else revenue_summary(request.app.state.database_path, branch, start_day, end_day, granularity)
    for row in rows:
        row["label"] = period_label(row["period"], granularity)
        row["revenue"] = money(row["revenue_cents"])
    total_cents = sum(row["revenue_cents"] for row in rows)
    bookings = sum(row["bookings"] for row in rows)
    best = max(rows, key=lambda row: row["revenue_cents"], default=None)
    return page(request, "revenue_report.html", branches=branches, branch=branch,
                start=start or start_day.isoformat(), end=end or end_day.isoformat(),
                granularity=granularity, granularities=REVENUE_GRANULARITY, rows=rows,
                total=money(total_cents), bookings=bookings,
                average=money(total_cents // bookings) if bookings else "0.00",
                best=best if best and best["revenue_cents"] else None,
                max_cents=max((row["revenue_cents"] for row in rows), default=0),
                errors=errors, status_code=400 if errors else 200)
