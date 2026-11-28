"""Sprint 3 pages: revenue summary report (REP-02) with CSV and PDF export."""

from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from app.accounts import page
from app.reports import REVENUE_GRANULARITY, revenue_csv, revenue_pdf, revenue_summary
from app.reservations import money, now_minute
from app.sprint2_routes import report_filters, require_manager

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
    query = urlencode({"branch": branch, "start": start or start_day.isoformat(), "end": end or end_day.isoformat(),
                       "granularity": granularity})
    return page(request, "revenue_report.html", branches=branches, branch=branch,
                start=start or start_day.isoformat(), end=end or end_day.isoformat(),
                granularity=granularity, granularities=REVENUE_GRANULARITY, rows=rows,
                total=money(total_cents), bookings=bookings,
                average=money(total_cents // bookings) if bookings else "0.00",
                best=best if best and best["revenue_cents"] else None,
                max_cents=max((row["revenue_cents"] for row in rows), default=0),
                csv_url="/manager/reports/revenue.csv?" + query, pdf_url="/manager/reports/revenue.pdf?" + query,
                errors=errors, status_code=400 if errors else 200)


def _revenue_export(request: Request, branch: str, start: str, end: str, granularity: str):
    start_day, end_day, _, errors = report_filters(request, branch, start, end)
    if granularity not in REVENUE_GRANULARITY:
        errors["granularity"] = "Choose daily or monthly totals."
    if errors:
        raise HTTPException(status_code=400, detail=" ".join(errors.values()))
    rows = revenue_summary(request.app.state.database_path, branch, start_day, end_day, granularity)
    return rows, start_day.isoformat(), end_day.isoformat()


@router.get("/manager/reports/revenue.csv", include_in_schema=False, dependencies=[Depends(require_manager)])
def revenue_csv_export(request: Request, branch: str = "", start: str = "", end: str = "", granularity: str = "daily"):
    rows, start_text, end_text = _revenue_export(request, branch, start, end, granularity)
    return Response(revenue_csv(rows, granularity, branch, start_text, end_text), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="revenue-{start_text}-to-{end_text}.csv"'})


@router.get("/manager/reports/revenue.pdf", include_in_schema=False, dependencies=[Depends(require_manager)])
def revenue_pdf_export(request: Request, branch: str = "", start: str = "", end: str = "", granularity: str = "daily"):
    rows, start_text, end_text = _revenue_export(request, branch, start, end, granularity)
    data = revenue_pdf(rows, granularity, branch, start_text, end_text, now_minute().replace("T", " "))
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="revenue-{start_text}-to-{end_text}.pdf"'})
