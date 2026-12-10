"""Final delivery checks: tokenized payment and receipts (UI-02/UI-03), email outbox
(UI-04), server-side 24-hour cancellation rule, pickup and automatic vehicle status
(ADMIN-02), and PDF/CSV report exports (REP-01/REP-02)."""

from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
import re
import secrets
import tempfile
import unittest

from fastapi.testclient import TestClient
from app import auth, fleet, payments, reservations
from app.database import get_connection
from app.main import create_app

CARD = {"cardholder": "Dana Customer", "card_number": "4242 4242 4242 4242", "expiry": "12/39", "cvc": "123"}


def at(hours: float) -> str:
    return (datetime.now().replace(second=0, microsecond=0) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")


class HiddenInputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("type") == "hidden" and attrs.get("name"):
            self.values[attrs["name"]] = attrs.get("value", "")


class FinalDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "rentals.db"
        self.key = "final-delivery-secret-" * 4
        self.client = TestClient(create_app(self.database, self.key), follow_redirects=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.customer = auth.register_user(self.database, "Dana Customer", "dana@example.test", "dana", "Password123!")
        self.other = auth.register_user(self.database, "Sam Other", "sam@example.test", "sam", "Password123!")
        self.staff = auth.register_user(self.database, "Pat Staff", "pat@example.test", "pat", "Password123!", role="staff")
        self.manager = auth.register_user(self.database, "Morgan Manager", "mo@example.test", "morgan", "Password123!", role="manager")
        self.car = fleet.save_vehicle(self.database, {
            "fleet_code": "CAR-001", "name": "Toyota Corolla", "branch": "Waterloo", "vehicle_type": "sedan",
            "category": "economy", "seats": "5", "transmission": "automatic", "fuel_type": "gasoline",
            "daily_rate": "50.00", "status": "available"})
        self.trip = {"vehicle_id": self.car.id, "branch": "Waterloo", "pickup": "2099-07-01T09:00",
                     "return_time": "2099-07-03T09:00"}

    def as_user(self, user):
        self.client.cookies.set(auth.SESSION_COOKIE, auth.create_session(self.database, self.key, user))

    def csrf(self, html):
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def book_through_pages(self, card=CARD, trip=None):
        review = self.client.get("/reservations/review", params=trip or self.trip)
        self.assertEqual(review.status_code, 200)
        parser = HiddenInputs()
        parser.feed(review.text)
        return self.client.post("/reservations/confirm", data={**parser.values, **card})

    def insert_booking(self, pickup, return_time, user=None):
        reference = "CR-" + secrets.token_hex(8).upper()
        with get_connection(self.database) as connection:
            connection.execute(
                "INSERT INTO reservations (reference, request_key, user_id, vehicle_id, vehicle_name, branch, pickup, "
                "return_time, daily_rate_cents, charged_days, total_cents) VALUES (?, ?, ?, ?, ?, 'Waterloo', ?, ?, 5000, 1, 5000)",
                (reference, secrets.token_urlsafe(32), (user or self.customer).id, self.car.id, self.car.name,
                 pickup, return_time))
        return reference

    def one(self, sql, *args):
        with get_connection(self.database) as connection:
            return connection.execute(sql, args).fetchone()

    # ---- Payment and receipts ------------------------------------------------------
    def test_booking_takes_a_tokenized_payment_and_never_stores_the_card_number(self):
        self.as_user(self.customer)
        review = self.client.get("/reservations/review", params=self.trip).text
        self.assertIn("Pay $100.00 and confirm", review)
        self.assertIn('autocomplete="cc-number"', review)
        response = self.book_through_pages()
        self.assertEqual(response.status_code, 303)
        payment = self.one("SELECT * FROM payments")
        self.assertEqual((payment["card_brand"], payment["card_last4"], payment["amount_cents"], payment["status"]),
                         ("Visa", "4242", 10000, "captured"))
        self.assertTrue(payment["token"].startswith("tok_"))
        with get_connection(self.database) as connection:
            dump = "\n".join(connection.iterdump())
        self.assertNotIn("4242424242424242", dump)
        self.assertNotIn("4242 4242 4242 4242", dump)

    def test_invalid_expired_and_declined_cards_create_no_booking(self):
        self.as_user(self.customer)
        cases = [({"card_number": "4242 4242 4242 4241"}, "Enter a valid card number."),
                 ({"expiry": "01/20"}, "This card has expired."),
                 ({"cvc": "12"}, "Enter the 3-digit security code."),
                 ({"card_number": payments.DECLINED_CARD}, "Your card was declined.")]
        for change, message in cases:
            with self.subTest(change=change):
                response = self.book_through_pages(card={**CARD, **change})
                self.assertEqual(response.status_code, 400)
                self.assertIn(message, response.text)
                card_input = re.search(r'<input id="card_number"[^>]*>', response.text).group(0)
                cvc_input = re.search(r'<input id="cvc"[^>]*>', response.text).group(0)
                self.assertNotIn("value=", card_input)  # the card number is never sent back to the browser
                self.assertNotIn("value=", cvc_input)
        self.assertIsNone(self.one("SELECT 1 FROM reservations"))
        self.assertIsNone(self.one("SELECT 1 FROM payments"))

    def test_card_validation_rules(self):
        token = payments.tokenize_card("Dana", "3782 822463 10005", "12/39", "1234")
        self.assertEqual((token.brand, token.last4), ("American Express", "0005"))
        self.assertEqual(payments.tokenize_card("Dana", "5555555555554444", "12/2039", "123").brand, "Mastercard")
        with self.assertRaises(payments.PaymentError) as error:
            payments.tokenize_card("", "1234", "13/30", "x")
        self.assertEqual(set(error.exception.errors), {"cardholder", "card_number", "expiry", "cvc"})

    def test_receipt_shows_payment_is_private_and_shows_refund_after_cancel(self):
        self.as_user(self.customer)
        reference = self.book_through_pages().headers["location"].rsplit("/", 1)[1]
        receipt = self.client.get(f"/reservations/{reference}/receipt")
        self.assertEqual(receipt.status_code, 200)
        self.assertIn("Visa ending 4242", receipt.text)
        self.assertIn("Total paid", receipt.text)
        self.assertIn("$100.00", receipt.text)
        self.assertIn(f"/reservations/{reference}/receipt", self.client.get("/account").text)
        page = self.client.get(f"/reservations/{reference}/cancel")
        self.client.post(f"/reservations/{reference}/cancel", data={"csrf_token": self.csrf(page.text)})
        refunded = self.client.get(f"/reservations/{reference}/receipt").text
        self.assertIn("Refunded.", refunded)
        self.assertIn("Total after refund", refunded)
        self.assertEqual(self.one("SELECT status FROM payments")["status"], "refunded")
        self.as_user(self.other)
        self.assertEqual(self.client.get(f"/reservations/{reference}/receipt").status_code, 404)

    # ---- Email outbox --------------------------------------------------------------
    def test_booking_and_cancellation_emails_are_recorded_and_shown(self):
        self.as_user(self.customer)
        location = self.book_through_pages().headers["location"]
        reference = location.rsplit("/", 1)[1]
        self.assertIn("A confirmation email was sent to dana@example.test", self.client.get(location).text)
        page = self.client.get(f"/reservations/{reference}/cancel")
        self.client.post(f"/reservations/{reference}/cancel", data={"csrf_token": self.csrf(page.text)})
        with get_connection(self.database) as connection:
            emails = connection.execute("SELECT * FROM emails ORDER BY id").fetchall()
        self.assertEqual([email["kind"] for email in emails], ["booking_confirmed", "booking_cancelled"])
        self.assertEqual(emails[0]["to_address"], "dana@example.test")
        self.assertIn(reference, emails[1]["subject"])
        self.assertIn("A refund of $100.00 has been issued", emails[1]["body"])
        self.assertEqual(self.client.get("/staff/emails").status_code, 403)
        self.as_user(self.staff)
        outbox = self.client.get("/staff/emails").text
        self.assertIn(f"Reservation cancelled: {reference}", outbox)
        detail = self.client.get(f"/staff/emails/{emails[1]['id']}")
        self.assertIn("has been cancelled", detail.text)
        self.assertEqual(self.client.get("/staff/emails/999").status_code, 404)

    # ---- 24-hour rule enforced on the server ---------------------------------------
    def test_backend_refuses_cancellation_inside_24_hours(self):
        soon = self.insert_booking(at(5), at(30))
        with self.assertRaisesRegex(reservations.CancellationError, "24 hours before pickup"):
            reservations.cancel_reservation(self.database, self.customer.id, soon)
        self.assertEqual(self.one("SELECT status FROM reservations WHERE reference = ?", soon)["status"], "confirmed")
        later = self.insert_booking(at(50), at(70))
        reservations.cancel_reservation(self.database, self.customer.id, later)
        self.assertEqual(self.one("SELECT status FROM reservations WHERE reference = ?", later)["status"], "cancelled")

    # ---- Pickup and automatic vehicle status ---------------------------------------
    def test_pickup_marks_rented_and_return_marks_available(self):
        # Pickup at the start of today, so the booking is in today's Pickups list at any hour.
        reference = self.insert_booking(f"{date.today().isoformat()}T00:00", at(30))
        self.as_user(self.staff)
        page = self.client.get("/staff/daily", params={"branch": "Waterloo"})
        self.assertIn("Record pickup", page.text)
        token = self.csrf(page.text)
        response = self.client.post("/staff/daily/pickup", data={"csrf_token": token, "reference": reference,
                                                                  "branch": "Waterloo", "day": date.today().isoformat()})
        self.assertIn(f"picked_up={reference}", response.headers["location"])
        self.assertEqual(fleet.get_vehicle(self.database, self.car.id).status, "rented")
        self.assertIsNotNone(self.one("SELECT picked_up_at FROM reservations")["picked_up_at"])
        again = self.client.post("/staff/daily/pickup", data={"csrf_token": token, "reference": reference})
        self.assertIn("already+recorded", again.headers["location"])
        self.client.post("/staff/daily/return", data={"csrf_token": token, "reference": reference})
        self.assertEqual(fleet.get_vehicle(self.database, self.car.id).status, "available")

    def test_car_out_on_a_recorded_rental_can_still_be_booked_for_later_dates(self):
        reference = self.insert_booking(at(-1), at(30))
        reservations.record_pickup(self.database, reference)
        later = {"branch": "Waterloo", "pickup": at(48), "return_time": at(72)}
        overlapping = {"branch": "Waterloo", "pickup": at(10), "return_time": at(20)}
        self.assertIn("Toyota Corolla", self.client.get("/search", params=later).text)
        self.assertNotIn("Toyota Corolla", self.client.get("/search", params=overlapping).text)
        self.as_user(self.customer)
        response = self.book_through_pages(trip={"vehicle_id": self.car.id, **later})
        self.assertEqual(response.status_code, 303)

    def test_pickup_rules(self):
        future = self.insert_booking(at(72), at(96))
        with self.assertRaisesRegex(reservations.ReturnError, "pickup day hasn't arrived"):
            reservations.record_pickup(self.database, future)
        today = self.insert_booking(at(-1), at(30), user=self.other)
        with get_connection(self.database) as connection:
            connection.execute("UPDATE vehicles SET status = 'under_repair' WHERE id = ?", (self.car.id,))
        with self.assertRaisesRegex(reservations.ReturnError, "under repair"):
            reservations.record_pickup(self.database, today)
        self.as_user(self.customer)
        self.assertEqual(self.client.post("/staff/daily/pickup", data={"reference": today}).status_code, 403)

    # ---- Report exports ------------------------------------------------------------
    def test_pdf_and_csv_exports_are_manager_only_and_well_formed(self):
        self.insert_booking(at(-100), at(-80))
        self.as_user(self.manager)
        for url, title in (("/manager/reports/utilization.pdf", b"Vehicle utilization report"),
                           ("/manager/reports/revenue.pdf", b"Revenue summary")):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["content-type"], "application/pdf")
                self.assertTrue(response.content.startswith(b"%PDF-1.4"))
                self.assertTrue(response.content.rstrip().endswith(b"%%EOF"))
                self.assertIn(title, response.content)
                self.assertIn(b"Toyota Corolla" if "utilization" in url else b"$50.00", response.content)
        csv_text = self.client.get("/manager/reports/revenue.csv").text
        self.assertIn("Total,1,50.00", csv_text)
        page = self.client.get("/manager/reports/revenue").text
        self.assertIn('href="/manager/reports/revenue.pdf?', page)
        self.assertIn('href="/manager/reports/utilization.pdf?', self.client.get("/manager/reports/utilization").text)
        self.as_user(self.staff)
        for url in ("/manager/reports/utilization.pdf", "/manager/reports/revenue.pdf", "/manager/reports/revenue.csv"):
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_long_pdf_reports_flow_onto_more_pages(self):
        from app.pdf import build_pdf
        data = build_pdf("Long", ["subtitle"], [f"row {n}" for n in range(200)], "footer")
        self.assertEqual(data.count(b"/Type /Page "), 5)
        self.assertIn(b"Page 5 of 5", data)


if __name__ == "__main__":
    unittest.main()
