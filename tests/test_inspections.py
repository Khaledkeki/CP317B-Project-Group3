"""Pickup and return inspections, damage review, photo privacy, and vehicle photos."""

from datetime import date, datetime, timedelta
from pathlib import Path
import re
import secrets
import tempfile
import unittest

from fastapi.testclient import TestClient
from app import auth, fleet, reservations
from app.database import get_connection
from app.main import create_app

PHOTOS = Path(__file__).resolve().parent.parent / "demo" / "photos"
ANGLES = ("front", "driver_side", "passenger_side", "rear")


def at(hours: float) -> str:
    return (datetime.now().replace(second=0, microsecond=0) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")


def photo_files(stage: str, only=ANGLES) -> dict:
    return {angle: (f"{angle}.jpg", (PHOTOS / "inspection" / stage / f"{angle}.jpg").read_bytes(), "image/jpeg")
            for angle in only}


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "rentals.db"
        self.key = "inspection-tests-secret-" * 3
        self.client = TestClient(create_app(self.database, self.key), follow_redirects=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.customer = auth.register_user(self.database, "Dana Customer", "dana@example.test", "dana", "Password123!")
        self.other = auth.register_user(self.database, "Sam Other", "sam@example.test", "sam", "Password123!")
        self.staff = auth.register_user(self.database, "Pat Staff", "pat@example.test", "pat", "Password123!", role="staff")
        self.car = fleet.save_vehicle(self.database, {
            "fleet_code": "CAR-001", "name": "Toyota Corolla", "branch": "Waterloo", "vehicle_type": "sedan",
            "category": "economy", "seats": "5", "transmission": "automatic", "fuel_type": "gasoline",
            "daily_rate": "50.00", "status": "available"})
        self.reference = "CR-" + secrets.token_hex(8).upper()
        with get_connection(self.database) as connection:
            connection.execute(
                "INSERT INTO reservations (reference, request_key, user_id, vehicle_id, vehicle_name, branch, pickup, "
                "return_time, daily_rate_cents, charged_days, total_cents) VALUES (?, ?, ?, ?, ?, 'Waterloo', ?, ?, 5000, 2, 10000)",
                (self.reference, secrets.token_urlsafe(32), self.customer.id, self.car.id, self.car.name,
                 f"{date.today().isoformat()}T00:00", at(30)))

    def as_user(self, user):
        self.client.cookies.set(auth.SESSION_COOKIE, auth.create_session(self.database, self.key, user))

    def csrf(self, html: str) -> str:
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def submit(self, stage: str, photos: dict, mileage="24310", fuel="8"):
        token = self.csrf(self.client.get(f"/staff/bookings/{self.reference}/{stage}").text)
        return self.client.post(f"/staff/bookings/{self.reference}/{stage}",
                                data={"csrf_token": token, "mileage": mileage, "fuel": fuel}, files=photos)

    def one(self, sql, *args):
        with get_connection(self.database) as connection:
            return connection.execute(sql, args).fetchone()

    def pick_up(self):
        self.as_user(self.staff)
        response = self.submit("pickup", photo_files("pickup"))
        self.assertEqual(response.status_code, 303, response.text[:300])

    # ---- Pickup -----------------------------------------------------------------------------
    def test_pickup_requires_all_four_photos_and_details(self):
        self.as_user(self.staff)
        form = self.client.get(f"/staff/bookings/{self.reference}/pickup").text
        for angle in ANGLES:
            self.assertIn(f'name="{angle}" type="file"', form)
        response = self.submit("pickup", photo_files("pickup", only=("front",)), mileage="abc", fuel="")
        self.assertEqual(response.status_code, 400)
        for message in ("Add the driver side photo.", "Add the rear photo.", "Enter the odometer reading",
                        "Choose the fuel level."):
            self.assertIn(message, response.text)
        self.assertIsNone(self.one("SELECT picked_up_at FROM reservations")["picked_up_at"])
        self.assertIsNone(self.one("SELECT 1 FROM inspections"))

    def test_pickup_saves_photos_and_marks_the_car_rented(self):
        self.pick_up()
        self.assertIsNotNone(self.one("SELECT picked_up_at FROM reservations")["picked_up_at"])
        self.assertEqual(fleet.get_vehicle(self.database, self.car.id).status, "rented")
        inspection = self.one("SELECT * FROM inspections")
        self.assertEqual((inspection["stage"], inspection["mileage"], inspection["fuel_eighths"]), ("pickup", 24310, 8))
        with get_connection(self.database) as connection:
            names = [row["photo"] for row in connection.execute("SELECT photo FROM inspection_photos")]
        self.assertEqual(len(names), 4)
        for name in names:
            self.assertTrue((self.database.parent / "uploads" / "inspections" / name).is_file())

    def test_non_image_upload_is_rejected(self):
        self.as_user(self.staff)
        files = photo_files("pickup")
        files["rear"] = ("rear.jpg", b"definitely not a photo", "image/jpeg")
        response = self.submit("pickup", files)
        self.assertEqual(response.status_code, 400)
        self.assertIn("isn&#39;t a usable photo", response.text)

    # ---- Return and automated comparison ------------------------------------------------------
    def test_return_compares_photos_and_marks_new_damage(self):
        self.pick_up()
        response = self.submit("return", photo_files("return"), mileage="24712", fuel="5")
        self.assertEqual(response.status_code, 303, response.text[:300])
        self.assertEqual(response.headers["location"], f"/staff/bookings/{self.reference}/inspection?completed=1")
        report = self.client.get(response.headers["location"]).text
        self.assertIn("Possible new damage: 3 areas marked", report)
        self.assertIn("Confirm damage and send for repair", report)
        self.assertIn("402 km", report)
        returned = self.one("SELECT * FROM inspections WHERE stage = 'return'")
        self.assertEqual(returned["damage_status"], "detected")
        with get_connection(self.database) as connection:
            results = dict(connection.execute(
                "SELECT angle, result FROM inspection_photos WHERE inspection_id = ?", (returned["id"],)).fetchall())
        self.assertEqual(results, {"front": "damage", "driver_side": "damage", "passenger_side": "clear",
                                   "rear": "clear"})
        self.assertEqual(fleet.get_vehicle(self.database, self.car.id).status, "available")
        email = self.one("SELECT * FROM emails WHERE kind = 'inspection_report'")
        self.assertIn("possible new damage was detected", email["body"])

    def test_clean_return_is_clear_and_needs_no_review(self):
        self.pick_up()
        self.submit("return", photo_files("pickup"), mileage="24400")
        report = self.client.get(f"/staff/bookings/{self.reference}/inspection").text
        self.assertIn("No new damage", report)
        self.assertNotIn("Confirm damage", report)
        self.assertEqual(self.one("SELECT damage_status FROM inspections WHERE stage = 'return'")[0], "clear")

    def test_return_mileage_cannot_go_backwards(self):
        self.pick_up()
        response = self.submit("return", photo_files("return"), mileage="100")
        self.assertEqual(response.status_code, 400)
        self.assertIn("can&#39;t be lower than at pickup (24,310 km)", response.text)
        self.assertIsNone(self.one("SELECT returned_at FROM reservations")["returned_at"])

    def test_return_without_pickup_photos_is_saved_but_not_compared(self):
        reservations.record_pickup(self.database, self.reference)
        self.as_user(self.staff)
        self.assertEqual(self.submit("return", photo_files("return")).status_code, 303)
        self.assertEqual(self.one("SELECT damage_status FROM inspections WHERE stage = 'return'")[0], "not_compared")

    # ---- Staff review --------------------------------------------------------------------------
    def test_confirming_damage_sends_the_car_to_repair_and_emails_the_customer(self):
        self.pick_up()
        self.submit("return", photo_files("return"), mileage="24712")
        page = self.client.get(f"/staff/bookings/{self.reference}/inspection")
        token = self.csrf(page.text)
        response = self.client.post(f"/staff/bookings/{self.reference}/inspection/review",
                                    data={"csrf_token": token, "decision": "confirm"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(fleet.get_vehicle(self.database, self.car.id).status, "under_repair")
        self.assertEqual(self.one("SELECT damage_status FROM inspections WHERE stage = 'return'")[0], "confirmed")
        self.assertIsNotNone(self.one("SELECT 1 FROM emails WHERE kind = 'damage_confirmed'"))
        again = self.client.post(f"/staff/bookings/{self.reference}/inspection/review",
                                 data={"csrf_token": token, "decision": "dismiss"})
        self.assertEqual(again.status_code, 409)

    def test_dismissing_damage_keeps_the_car_available(self):
        self.pick_up()
        self.submit("return", photo_files("return"), mileage="24712")
        token = self.csrf(self.client.get(f"/staff/bookings/{self.reference}/inspection").text)
        self.client.post(f"/staff/bookings/{self.reference}/inspection/review",
                         data={"csrf_token": token, "decision": "dismiss"})
        self.assertEqual(fleet.get_vehicle(self.database, self.car.id).status, "available")
        self.assertEqual(self.one("SELECT damage_status FROM inspections WHERE stage = 'return'")[0], "dismissed")

    # ---- Privacy and access ---------------------------------------------------------------------
    def test_customer_sees_own_report_and_photos_but_no_one_else_does(self):
        self.pick_up()
        self.submit("return", photo_files("return"), mileage="24712")
        name = self.one("SELECT annotated FROM inspection_photos WHERE annotated IS NOT NULL")["annotated"]
        self.assertEqual(self.client.get(f"/media/inspections/{name}").status_code, 200)  # staff
        self.as_user(self.customer)
        report = self.client.get(f"/reservations/{self.reference}/inspection")
        self.assertEqual(report.status_code, 200)
        self.assertIn("Our staff are reviewing the marked areas", report.text)
        self.assertNotIn("Confirm damage", report.text)
        self.assertEqual(self.client.get(f"/media/inspections/{name}").status_code, 200)
        self.assertEqual(self.client.get(f"/staff/bookings/{self.reference}/inspection").status_code, 403)
        self.as_user(self.other)
        self.assertEqual(self.client.get(f"/reservations/{self.reference}/inspection").status_code, 404)
        self.assertEqual(self.client.get(f"/media/inspections/{name}").status_code, 404)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(f"/media/inspections/{name}").status_code, 404)
        self.assertEqual(self.client.get("/media/inspections/../rentals.db").status_code, 404)

    def test_customers_cannot_record_inspections(self):
        self.as_user(self.customer)
        self.assertEqual(self.client.get(f"/staff/bookings/{self.reference}/pickup").status_code, 403)
        self.assertEqual(self.client.post(f"/staff/bookings/{self.reference}/pickup",
                                          files=photo_files("pickup")).status_code, 403)

    # ---- Vehicle photos -------------------------------------------------------------------------
    def test_staff_can_add_a_vehicle_photo_shown_in_fleet_and_search(self):
        self.as_user(self.staff)
        token = self.csrf(self.client.get("/staff/vehicles/new").text)
        values = {"csrf_token": token, "fleet_code": "CAR-002", "name": "Honda Civic", "branch": "Waterloo",
                  "vehicle_type": "sedan", "category": "standard", "seats": "5", "transmission": "automatic",
                  "fuel_type": "gasoline", "daily_rate": "55.00", "status": "available"}
        image = (PHOTOS / "vehicles" / "honda-civic.jpg").read_bytes()
        response = self.client.post("/staff/vehicles/new", data=values,
                                    files={"photo": ("civic.jpg", image, "image/jpeg")})
        self.assertEqual(response.status_code, 303)
        photo = self.one("SELECT photo FROM vehicles WHERE fleet_code = 'CAR-002'")["photo"]
        self.assertRegex(photo, r"^[0-9a-f]{32}\.jpg$")
        self.assertIn(f"/media/vehicles/{photo}", self.client.get("/staff/fleet").text)
        self.client.cookies.clear()
        search = self.client.get("/search", params={"branch": "Waterloo", "pickup": at(48), "return_time": at(72)})
        self.assertIn(f"/media/vehicles/{photo}", search.text)
        self.assertEqual(self.client.get(f"/media/vehicles/{photo}").status_code, 200)

    def test_invalid_vehicle_photo_creates_nothing(self):
        self.as_user(self.staff)
        token = self.csrf(self.client.get("/staff/vehicles/new").text)
        values = {"csrf_token": token, "fleet_code": "CAR-003", "name": "Bad Photo", "branch": "Waterloo",
                  "vehicle_type": "sedan", "category": "standard", "seats": "5", "transmission": "automatic",
                  "fuel_type": "gasoline", "daily_rate": "55.00", "status": "available"}
        response = self.client.post("/staff/vehicles/new", data=values,
                                    files={"photo": ("x.jpg", b"not an image", "image/jpeg")})
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.one("SELECT 1 FROM vehicles WHERE fleet_code = 'CAR-003'"))


if __name__ == "__main__":
    unittest.main()
