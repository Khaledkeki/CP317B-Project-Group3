"""Edge cases for inspections: repeats, failures part-way through, bad uploads, and file cleanup."""

from datetime import date, datetime, timedelta
from pathlib import Path
import re
import secrets
import tempfile
import unittest

from fastapi.testclient import TestClient
from app import auth, fleet, inspections, media
from app.database import get_connection
from app.main import create_app

PHOTOS = Path(__file__).resolve().parent.parent / "demo" / "photos"
ANGLES = ("front", "driver_side", "passenger_side", "rear")


def at(hours: float) -> str:
    return (datetime.now().replace(second=0, microsecond=0) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")


def photo_bytes(stage: str) -> dict[str, bytes]:
    return {angle: (PHOTOS / "inspection" / stage / f"{angle}.jpg").read_bytes() for angle in ANGLES}


def as_files(photos: dict[str, bytes]) -> dict:
    return {angle: (f"{angle}.jpg", data, "image/jpeg") for angle, data in photos.items()}


class InspectionEdgeCaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "rentals.db"
        self.key = "inspection-edge-secret-" * 3
        self.client = TestClient(create_app(self.database, self.key), follow_redirects=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.customer = auth.register_user(self.database, "Dana Customer", "dana@example.test", "dana", "Password123!")
        self.staff = auth.register_user(self.database, "Pat Staff", "pat@example.test", "pat", "Password123!", role="staff")
        self.car = fleet.save_vehicle(self.database, {
            "fleet_code": "CAR-001", "name": "Toyota Corolla", "branch": "Waterloo", "vehicle_type": "sedan",
            "category": "economy", "seats": "5", "transmission": "automatic", "fuel_type": "gasoline",
            "daily_rate": "50.00", "status": "available"})
        self.today = self.book(f"{date.today().isoformat()}T00:00", at(30))
        self.client.cookies.set(auth.SESSION_COOKIE, auth.create_session(self.database, self.key, self.staff))

    def book(self, pickup: str, return_time: str) -> str:
        reference = "CR-" + secrets.token_hex(8).upper()
        with get_connection(self.database) as connection:
            connection.execute(
                "INSERT INTO reservations (reference, request_key, user_id, vehicle_id, vehicle_name, branch, pickup, "
                "return_time, daily_rate_cents, charged_days, total_cents) VALUES (?, ?, ?, ?, ?, 'Waterloo', ?, ?, 5000, 1, 5000)",
                (reference, secrets.token_urlsafe(32), self.customer.id, self.car.id, self.car.name, pickup, return_time))
        return reference

    def stored_files(self) -> set[str]:
        folder = self.database.parent / "uploads" / "inspections"
        return {p.name for p in folder.glob("*.jpg")} if folder.exists() else set()

    def referenced_files(self) -> set[str]:
        with get_connection(self.database) as connection:
            return {name for row in connection.execute("SELECT photo, annotated FROM inspection_photos")
                    for name in row if name}

    def post(self, reference: str, stage: str, photos: dict, mileage="24310", fuel="8", token=None):
        if token is None:
            token = re.search(r'name="csrf_token" value="([^"]+)"',
                              self.client.get(f"/staff/bookings/{reference}/{stage}").text).group(1)
        return self.client.post(f"/staff/bookings/{reference}/{stage}",
                                data={"csrf_token": token, "mileage": mileage, "fuel": fuel}, files=as_files(photos))

    def test_submitting_pickup_twice_records_it_once_and_leaves_no_stray_files(self):
        token = re.search(r'name="csrf_token" value="([^"]+)"',
                          self.client.get(f"/staff/bookings/{self.today}/pickup").text).group(1)
        self.assertEqual(self.post(self.today, "pickup", photo_bytes("pickup"), token=token).status_code, 303)
        again = self.post(self.today, "pickup", photo_bytes("pickup"), token=token)
        self.assertEqual(again.status_code, 409)
        self.assertIn("already recorded", again.text)
        self.assertEqual(self.stored_files(), self.referenced_files())
        self.assertEqual(len(self.referenced_files()), 4)

    def test_submitting_return_twice_compares_once(self):
        self.post(self.today, "pickup", photo_bytes("pickup"))
        token = re.search(r'name="csrf_token" value="([^"]+)"',
                          self.client.get(f"/staff/bookings/{self.today}/return").text).group(1)
        self.assertEqual(self.post(self.today, "return", photo_bytes("return"), "24700", token=token).status_code, 303)
        again = self.post(self.today, "return", photo_bytes("return"), "24700", token=token)
        self.assertEqual(again.status_code, 409)
        with get_connection(self.database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM inspections").fetchone()[0], 2)
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM emails WHERE kind = 'inspection_report'").fetchone()[0], 1)
        self.assertEqual(self.stored_files(), self.referenced_files())

    def test_pickup_before_the_pickup_day_is_blocked_and_cleans_up(self):
        future = self.book(at(72), at(96))
        form = self.client.get(f"/staff/bookings/{future}/pickup")
        self.assertEqual(form.status_code, 409)
        self.assertIn("pickup day hasn&#39;t arrived", form.text)
        self.assertNotIn('type="file"', form.text)  # no form to fill in
        token = re.search(r'name="csrf_token" value="([^"]+)"', form.text).group(1)
        response = self.post(future, "pickup", photo_bytes("pickup"), token=token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.stored_files(), set())  # photos saved before the check were removed

    def test_return_for_a_cancelled_booking_is_refused(self):
        with get_connection(self.database) as connection:
            connection.execute("UPDATE reservations SET status = 'cancelled' WHERE reference = ?", (self.today,))
        self.assertEqual(self.client.get(f"/staff/bookings/{self.today}/return").status_code, 409)

    def test_oversized_upload_is_refused(self):
        photos = photo_bytes("pickup")
        photos["front"] = photos["front"] + b"\0" * (media.MAX_UPLOAD_BYTES + 1)
        response = self.post(self.today, "pickup", photos)
        self.assertEqual(response.status_code, 413)
        self.assertIn("12 MB or smaller", response.text)
        self.assertEqual(self.stored_files(), set())

    def test_missing_csrf_token_is_refused(self):
        response = self.client.post(f"/staff/bookings/{self.today}/pickup",
                                    data={"mileage": "1", "fuel": "8"}, files=as_files(photo_bytes("pickup")))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.stored_files(), set())

    def test_invalid_review_decision_and_unknown_booking(self):
        token = re.search(r'name="csrf_token" value="([^"]+)"',
                          self.client.get(f"/staff/bookings/{self.today}/inspection").text).group(1)
        self.assertEqual(self.client.post(f"/staff/bookings/{self.today}/inspection/review",
                                          data={"csrf_token": token, "decision": "maybe"}).status_code, 400)
        self.assertEqual(self.client.get("/staff/bookings/CR-0000000000000000/inspection").status_code, 404)
        self.assertEqual(self.client.get("/staff/bookings/not-a-reference/inspection").status_code, 422)

    def test_media_names_must_be_random_jpeg_names(self):
        for name in ("..%2Frentals.db", "abc.jpg", "0" * 32 + ".png", "0" * 32 + ".jpg"):
            self.assertEqual(self.client.get(f"/media/inspections/{name}").status_code, 404, name)
            self.assertEqual(self.client.get(f"/media/vehicles/{name}").status_code, 404, name)

    def test_replacing_a_vehicle_photo_deletes_the_old_file(self):
        first = fleet.set_photo(self.database, self.car.id, (PHOTOS / "vehicles" / "toyota-corolla.jpg").read_bytes())
        second = fleet.set_photo(self.database, self.car.id, (PHOTOS / "vehicles" / "honda-civic.jpg").read_bytes())
        self.assertIsNone(media.path_for(self.database, "vehicles", first))
        self.assertIsNotNone(media.path_for(self.database, "vehicles", second))

    def test_mileage_and_fuel_validation(self):
        for mileage, fuel, field in (("-5", "8", "mileage"), ("3000000", "8", "mileage"), ("12.5", "8", "mileage"),
                                     ("100", "9", "fuel"), ("100", "x", "fuel")):
            with self.assertRaises(inspections.InspectionError) as error:
                inspections.record_pickup_inspection(self.database, self.today, self.staff.id, mileage, fuel,
                                                     photo_bytes("pickup"))
            self.assertIn(field, error.exception.errors)
        self.assertEqual(self.stored_files(), set())


if __name__ == "__main__":
    unittest.main()
