"""Sprint 3 page checks: utilization top 5 and CSV export (REP-01), revenue
summary (REP-02), and the 24-hour cancellation rule (UI-04).

These test the pages against the placeholder layer (app.sprint3_placeholders).
"""

import csv
from datetime import date, datetime, timedelta
import io
from pathlib import Path
import re
import secrets
import tempfile
import unittest

from fastapi.testclient import TestClient
from app import auth, fleet
from app.database import get_connection
from app.main import create_app


def at(hours: float) -> str:
    return (datetime.now().replace(second=0, microsecond=0) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")


class Sprint3PageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "rentals.db"
        self.key = "sprint3-tests-secret-" * 4
        self.client = TestClient(create_app(self.database, self.key), follow_redirects=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.customer = auth.register_user(self.database, "Dana Customer", "dana@example.test", "dana", "Password123!")
        self.staff = auth.register_user(self.database, "Pat Staff", "pat@example.test", "pat", "Password123!", role="staff")
        self.manager = auth.register_user(self.database, "Morgan Manager", "mo@example.test", "morgan", "Password123!", role="manager")
        base = {"branch": "Waterloo", "vehicle_type": "sedan", "category": "economy", "seats": "5",
                "transmission": "automatic", "fuel_type": "gasoline", "daily_rate": "50.00", "status": "available"}
        self.cars = [fleet.save_vehicle(self.database, {**base, "fleet_code": f"CAR-{n:03}", "name": f"Model {n}"})
                     for n in range(1, 8)]
        self.kitchener = fleet.save_vehicle(self.database, {**base, "fleet_code": "KIT-001", "name": "Kitchener Van",
                                                            "branch": "Kitchener"})

    def book(self, vehicle, pickup, return_time, total_cents=5000, status="confirmed"):
        reference = "CR-" + secrets.token_hex(8).upper()
        with get_connection(self.database) as connection:
            connection.execute(
                "INSERT INTO reservations (reference, request_key, user_id, vehicle_id, vehicle_name, branch, pickup, "
                "return_time, daily_rate_cents, charged_days, total_cents, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 5000, 1, ?, ?)",
                (reference, secrets.token_urlsafe(32), self.customer.id, vehicle.id, vehicle.name, vehicle.branch,
                 pickup, return_time, total_cents, status))
        return reference

    def as_user(self, user):
        self.client.cookies.set(auth.SESSION_COOKIE, auth.create_session(self.database, self.key, user))

    def csrf(self, html):
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def seed_rankings(self):
        # Model n is rented n times in the past week, so Model 7 ranks first.
        for index, car in enumerate(self.cars, start=1):
            for repeat in range(index):
                self.book(car, at(-150 + repeat), at(-140 + repeat))

    # ---- REP-01: top 5 and CSV export ---------------------------------------------
    def test_utilization_defaults_to_top_five_with_totals_from_all_rows(self):
        self.seed_rankings()
        self.as_user(self.manager)
        html = self.client.get("/manager/reports/utilization").text
        names = re.findall(r'<th scope="row"[^>]*>(Model \d)</th>', html)
        self.assertEqual(names, ["Model 7", "Model 6", "Model 5", "Model 4", "Model 3"])
        self.assertIn("Showing the top 5 of 7", html)
        self.assertIn('<span class="stat-value">28</span>', html)  # 1+2+...+7 rentals, all rows
        all_rows = self.client.get("/manager/reports/utilization", params={"view": "all"}).text
        self.assertEqual(len(re.findall(r'<th scope="row"[^>]*>Model \d</th>', all_rows)), 7)

    def test_csv_export_matches_filters_and_has_no_customer_data(self):
        self.seed_rankings()
        self.as_user(self.manager)
        response = self.client.get("/manager/reports/utilization.csv", params={"group_by": "model"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/csv"))
        self.assertIn("attachment", response.headers["content-disposition"])
        rows = list(csv.reader(io.StringIO(response.text)))
        header = rows.index(["Rank", "Vehicle model", "Rentals", "Rental days", "Share of rentals (%)"])
        data = rows[header + 1:]
        self.assertEqual(len(data), 7)  # export includes every row, not only the top 5
        self.assertEqual(data[0][:3], ["1", "Model 7", "7"])
        self.assertNotIn("Dana", response.text)
        page = self.client.get("/manager/reports/utilization").text
        self.assertIn('href="/manager/reports/utilization.csv?', page)

    def test_csv_export_is_manager_only_and_rejects_bad_filters(self):
        self.as_user(self.staff)
        self.assertEqual(self.client.get("/manager/reports/utilization.csv").status_code, 403)
        self.as_user(self.manager)
        bad = self.client.get("/manager/reports/utilization.csv", params={"start": "2026-12-01", "end": "2026-01-01"})
        self.assertEqual(bad.status_code, 400)

    # ---- REP-02: revenue summary --------------------------------------------------
    def test_revenue_daily_totals_exclude_cancelled_and_fill_empty_days(self):
        today = date.today()
        three_days_ago = (today - timedelta(days=3)).isoformat()
        self.book(self.cars[0], f"{three_days_ago}T09:00", f"{three_days_ago}T18:00", total_cents=12000)
        self.book(self.cars[1], f"{three_days_ago}T10:00", f"{three_days_ago}T19:00", total_cents=8050)
        self.book(self.cars[2], f"{three_days_ago}T11:00", f"{three_days_ago}T20:00", total_cents=99900, status="cancelled")
        self.as_user(self.manager)
        start = (today - timedelta(days=6)).isoformat()
        html = self.client.get("/manager/reports/revenue", params={"start": start, "end": today.isoformat()}).text
        self.assertIn("$200.50", html)  # 120.00 + 80.50, cancelled 999.00 excluded
        self.assertNotIn("$999.00", html)
        self.assertEqual(len(re.findall(r'<tr(?: class="row-empty")?>\s*<th scope="row"', html)), 7)
        self.assertIn('class="row-empty"', html)

    def test_revenue_monthly_and_branch_filter(self):
        this_month = date.today().replace(day=1)
        self.book(self.cars[0], f"{this_month.isoformat()}T09:00", f"{this_month.isoformat()}T18:00", total_cents=10000)
        self.book(self.kitchener, f"{this_month.isoformat()}T09:00", f"{this_month.isoformat()}T18:00", total_cents=40000)
        self.as_user(self.manager)
        params = {"granularity": "monthly", "start": this_month.isoformat(), "end": date.today().isoformat()}
        everything = self.client.get("/manager/reports/revenue", params=params).text
        self.assertIn("$500.00", everything)
        self.assertIn(this_month.strftime("%B %Y"), everything)
        waterloo = self.client.get("/manager/reports/revenue", params={**params, "branch": "Waterloo"}).text
        self.assertIn("$100.00", waterloo)
        self.assertNotIn("$500.00", waterloo)

    def test_revenue_is_manager_only_and_handles_empty_and_invalid_input(self):
        self.as_user(self.staff)
        self.assertEqual(self.client.get("/manager/reports/revenue").status_code, 403)
        self.as_user(self.manager)
        self.assertIn("No revenue in this period", self.client.get("/manager/reports/revenue").text)
        bad = self.client.get("/manager/reports/revenue", params={"granularity": "weekly"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("Choose daily or monthly totals.", bad.text)
        self.assertEqual(self.client.get("/manager/reports/revenue", params={"branch": "Nowhere"}).status_code, 400)

    # ---- UI-04: 24-hour cancellation rule -----------------------------------------
    def test_bookings_inside_24_hours_cannot_be_cancelled(self):
        soon = self.book(self.cars[0], at(10), at(40))
        self.as_user(self.customer)
        account = self.client.get("/account").text
        self.assertNotIn(f"/reservations/{soon}/cancel", account)
        self.assertIn("Cancellation closed (within 24 hours of pickup)", account)
        page = self.client.get(f"/reservations/{soon}/cancel")
        self.assertIn("Online cancellation closes 24 hours before pickup", page.text)
        response = self.client.post(f"/reservations/{soon}/cancel", data={"csrf_token": self.csrf(page.text)})
        self.assertEqual(response.status_code, 409)
        with get_connection(self.database) as connection:
            status = connection.execute("SELECT status FROM reservations WHERE reference = ?", (soon,)).fetchone()[0]
        self.assertEqual(status, "confirmed")

    def test_bookings_more_than_24_hours_away_show_deadline_and_can_be_cancelled(self):
        later = self.book(self.cars[0], at(72), at(96))
        deadline = at(72 - 24).replace("T", " ")
        self.as_user(self.customer)
        self.assertIn(f"Free cancellation until {deadline}", self.client.get("/account").text)
        page = self.client.get(f"/reservations/{later}/cancel")
        self.assertIn(deadline, page.text)
        response = self.client.post(f"/reservations/{later}/cancel", data={"csrf_token": self.csrf(page.text)})
        self.assertEqual(response.status_code, 303)

    def test_report_tabs_link_both_reports(self):
        self.as_user(self.manager)
        for url in ("/manager/reports/utilization", "/manager/reports/revenue"):
            html = self.client.get(url).text
            self.assertIn('href="/manager/reports/revenue"', html)
            self.assertIn('href="/manager/reports/utilization"', html)
            self.assertEqual(html.count('aria-current="page"'), 1)


if __name__ == "__main__":
    unittest.main()
