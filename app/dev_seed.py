"""LOCAL DEMO DATA ONLY. Run: python -m app.dev_seed

Adds fictitious demo accounts, vehicles, and bookings to your local database so every
page has something to show. Safe to re-run: if the demo data already exists it only fills in
missing payments and recorded pickups/returns. Use --reset to rebuild the demo fleet and
bookings relative to today. Never run against a shared or real database.
"""

from datetime import datetime, timedelta
import secrets
import sys

import json
from pathlib import Path

from app import damage, media
from app.auth import register_user
from app.database import DATABASE_PATH, get_connection, initialize_database

PASSWORD = "demo-pass-123"
ACCOUNTS = [("Dana Customer", "dana@example.com", "demo_customer", "customer"),
            ("Sam Rivera", "sam@example.com", "demo_customer2", "customer"),
            ("Pat Staff", "pat@example.com", "demo_staff", "staff"),
            ("Morgan Manager", "morgan@example.com", "demo_manager", "manager")]
VEHICLES = [  # fleet_code, name, branch, type, category, seats, transmission, fuel, cents
    ("DEMO-01", "Toyota Corolla", "Waterloo", "sedan", "economy", 5, "automatic", "gasoline", 4900),
    ("DEMO-02", "Honda Civic", "Waterloo", "sedan", "standard", 5, "automatic", "gasoline", 5500),
    ("DEMO-03", "Toyota RAV4 Hybrid", "Waterloo", "suv", "standard", 5, "automatic", "hybrid", 7900),
    ("DEMO-04", "Tesla Model 3", "Waterloo", "sedan", "premium", 5, "automatic", "electric", 10900),
    ("DEMO-05", "Chrysler Pacifica", "Waterloo", "minivan", "standard", 7, "automatic", "gasoline", 9500),
    ("DEMO-06", "Mazda 3 Hatch", "Kitchener", "hatchback", "economy", 5, "manual", "gasoline", 4500),
    ("DEMO-07", "Ford F-150", "Kitchener", "truck", "standard", 5, "automatic", "gasoline", 11900),
    ("DEMO-08", "BMW 5 Series", "Kitchener", "sedan", "luxury", 5, "automatic", "gasoline", 18900),
]
# (username, fleet_code, pickup offset in hours from now, length in hours, status)
BOOKINGS = [
    ("demo_customer", "DEMO-01", -24 * 20, 72, "confirmed"),   # past
    ("demo_customer", "DEMO-03", -24 * 9, 48, "confirmed"),    # past
    ("demo_customer", "DEMO-02", -30, 24 * 3, "confirmed"),    # current (on rent)
    ("demo_customer", "DEMO-04", 24 * 6, 72, "confirmed"),     # upcoming (cancellable)
    ("demo_customer", "DEMO-05", 24 * 14, 48, "confirmed"),    # upcoming
    ("demo_customer", "DEMO-06", 24 * 3, 24, "cancelled"),     # cancelled
    ("demo_customer", "DEMO-08", 10, 48, "confirmed"),         # upcoming, inside 24h cancel cutoff
    ("demo_customer2", "DEMO-05", 3, 48, "confirmed"),         # pickup today
    ("demo_customer2", "DEMO-01", -48, None, "confirmed"),     # Corolla due back today: test the damage check
    ("demo_customer2", "DEMO-01", -24 * 25, 48, "confirmed"),
    ("demo_customer2", "DEMO-04", -24 * 15, 96, "confirmed"),
    ("demo_customer2", "DEMO-01", -24 * 5, 24, "confirmed"),
    ("demo_customer2", "DEMO-07", -24 * 12, 72, "confirmed"),
    ("demo_customer2", "DEMO-08", -24 * 4, 48, "confirmed"),
]


def fmt(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M")


def complete_demo_history(connection) -> int:
    """Give demo bookings a payment, recorded pickups/returns, and matching vehicle status.

    Safe to repeat: it only fills in what is missing. Returns how many payments were added.
    """
    now = fmt(datetime.now())
    rows = connection.execute(
        "SELECT reservations.*, users.name AS customer_name FROM reservations "
        "JOIN vehicles ON vehicles.id = reservations.vehicle_id JOIN users ON users.id = reservations.user_id "
        "WHERE vehicles.fleet_code LIKE 'DEMO-%'").fetchall()
    added = 0
    for row in rows:
        if not connection.execute("SELECT 1 FROM payments WHERE reservation_id = ?", (row["id"],)).fetchone():
            refunded = row["status"] == "cancelled"
            connection.execute(
                "INSERT INTO payments (reservation_id, token, card_brand, card_last4, exp_month, exp_year, cardholder, "
                "amount_cents, status, created_at, refunded_at) VALUES (?, ?, 'Visa', '4242', 12, 2030, ?, ?, ?, ?, ?)",
                (row["id"], "tok_" + secrets.token_hex(12), row["customer_name"], row["total_cents"],
                 "refunded" if refunded else "captured", now, now if refunded else None))
            added += 1
        if row["status"] == "confirmed" and row["pickup"] <= now:
            connection.execute("UPDATE reservations SET picked_up_at = COALESCE(picked_up_at, pickup) WHERE id = ?",
                               (row["id"],))
        if row["status"] == "confirmed" and row["return_time"] <= now:
            connection.execute("UPDATE reservations SET returned_at = COALESCE(returned_at, return_time) WHERE id = ?",
                               (row["id"],))
    connection.execute(
        "UPDATE vehicles SET status = CASE WHEN EXISTS (SELECT 1 FROM reservations r WHERE r.vehicle_id = vehicles.id "
        "AND r.status = 'confirmed' AND r.picked_up_at IS NOT NULL AND r.returned_at IS NULL) "
        "THEN 'rented' ELSE 'available' END WHERE fleet_code LIKE 'DEMO-%' AND status IN ('available', 'rented')")
    return added


DEMO_PHOTOS = Path(__file__).resolve().parent.parent / "demo" / "photos"
VEHICLE_PHOTOS = {"DEMO-01": "toyota-corolla", "DEMO-02": "honda-civic", "DEMO-03": "toyota-rav4-hybrid",
                  "DEMO-04": "tesla-model-3", "DEMO-05": "chrysler-pacifica", "DEMO-06": "mazda-3-hatch",
                  "DEMO-07": "ford-f-150", "DEMO-08": "bmw-5-series"}
ANGLES = ("front", "driver_side", "passenger_side", "rear")


def demo_photo(*parts: str) -> bytes:
    return damage.normalise_upload((DEMO_PHOTOS.joinpath(*parts)).read_bytes())


def add_vehicle_photos() -> None:
    with get_connection() as connection:
        missing = connection.execute("SELECT id, fleet_code FROM vehicles WHERE fleet_code LIKE 'DEMO-%' "
                                     "AND photo IS NULL").fetchall()
    for row in missing:
        if row["fleet_code"] in VEHICLE_PHOTOS:
            name = media.store(DATABASE_PATH, "vehicles", demo_photo("vehicles", VEHICLE_PHOTOS[row["fleet_code"]] + ".jpg"))
            with get_connection() as connection:
                connection.execute("UPDATE vehicles SET photo = ? WHERE id = ?", (name, row["id"]))


def _inspect(booking_id: int, stage: str, staff_id: int, when: str, mileage: int, fuel: int) -> None:
    """Record a demo inspection from the demo photo set; return photos are compared for real."""
    with get_connection() as connection:
        if connection.execute("SELECT 1 FROM inspections WHERE reservation_id = ? AND stage = ?",
                              (booking_id, stage)).fetchone():
            return
    rows, results = [], []
    for angle in ANGLES:
        name = media.store(DATABASE_PATH, "inspections", demo_photo("inspection", stage, angle + ".jpg"))
        if stage == "pickup":
            rows.append((angle, name, None, None, None, "[]"))
            continue
        pickup = demo_photo("inspection", "pickup", angle + ".jpg")
        result = damage.compare(pickup, media.read(DATABASE_PATH, "inspections", name))
        annotated = media.store(DATABASE_PATH, "inspections", result.annotated)
        rows.append((angle, name, annotated, result.status, result.similarity,
                     json.dumps([region.__dict__ for region in result.regions])))
        results.append(result.status)
    status = None if stage == "pickup" else ("detected" if "damage" in results else "clear")
    with get_connection() as connection:
        cursor = connection.execute(
            "INSERT INTO inspections (reservation_id, stage, mileage, fuel_eighths, inspected_by, created_at, "
            "damage_status) VALUES (?, ?, ?, ?, ?, ?, ?)", (booking_id, stage, mileage, fuel, staff_id, when, status))
        connection.executemany(
            "INSERT INTO inspection_photos (inspection_id, angle, photo, annotated, result, similarity, regions) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", [(cursor.lastrowid, *row) for row in rows])


def add_demo_inspections() -> None:
    """Corolla (DEMO-01): one finished inspection with damage found, and one car due back today
    with pickup photos on file, so the return check can be tried with demo/photos/inspection/return."""
    with get_connection() as connection:
        staff = connection.execute("SELECT id FROM users WHERE username = 'demo_staff'").fetchone()
        bookings = connection.execute(
            "SELECT reservations.*, users.username FROM reservations JOIN vehicles ON vehicles.id = vehicle_id "
            "JOIN users ON users.id = reservations.user_id WHERE vehicles.fleet_code = 'DEMO-01' "
            "AND reservations.status = 'confirmed' ORDER BY pickup").fetchall()
    if staff is None:
        return
    for booking in bookings:
        if booking["username"] == "demo_customer" and booking["returned_at"]:
            _inspect(booking["id"], "pickup", staff["id"], booking["picked_up_at"], 23480, 8)
            _inspect(booking["id"], "return", staff["id"], booking["returned_at"], 23912, 5)
        elif booking["picked_up_at"] and not booking["returned_at"]:
            _inspect(booking["id"], "pickup", staff["id"], booking["picked_up_at"], 24310, 8)


def remove_demo_fleet(connection) -> None:
    """Delete the demo vehicles and everything booked on them (demo accounts are kept)."""
    bookings = ("SELECT reservations.id FROM reservations JOIN vehicles ON vehicles.id = reservations.vehicle_id "
                "WHERE vehicles.fleet_code LIKE 'DEMO-%'")
    inspections = f"SELECT id FROM inspections WHERE reservation_id IN ({bookings})"
    files = [name for row in connection.execute(
        f"SELECT photo, annotated FROM inspection_photos WHERE inspection_id IN ({inspections})")
        for name in row if name]
    media.remove(DATABASE_PATH, "inspections", files)
    media.remove(DATABASE_PATH, "vehicles", [row["photo"] for row in connection.execute(
        "SELECT photo FROM vehicles WHERE fleet_code LIKE 'DEMO-%' AND photo IS NOT NULL")])
    connection.execute(f"DELETE FROM inspection_photos WHERE inspection_id IN ({inspections})")
    connection.execute(f"DELETE FROM inspections WHERE reservation_id IN ({bookings})")
    connection.execute(f"DELETE FROM emails WHERE reservation_id IN ({bookings})")
    connection.execute(f"DELETE FROM payments WHERE reservation_id IN ({bookings})")
    connection.execute(f"DELETE FROM reservations WHERE id IN ({bookings})")
    connection.execute("DELETE FROM vehicles WHERE fleet_code LIKE 'DEMO-%'")


def main():
    initialize_database()
    if "--reset" in sys.argv:
        with get_connection() as connection:
            remove_demo_fleet(connection)
        print("Removed the old demo vehicles and bookings.")
    added = None
    with get_connection() as connection:
        if connection.execute("SELECT 1 FROM vehicles WHERE fleet_code = 'DEMO-01'").fetchone():
            added = complete_demo_history(connection)
        if added is not None:
            add_vehicle_photos()
            add_demo_inspections()
            print(f"Demo data already exists. Updated it for payments, pickups, photos, and inspections "
                  f"({added} payments added).")
            return
    users = {}
    for name, email, username, role in ACCOUNTS:
        with get_connection() as connection:
            row = connection.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        users[username] = row["id"] if row else register_user(DATABASE_PATH, name, email, username, PASSWORD, role=role).id
    now = datetime.now().replace(second=0, microsecond=0)
    end_of_today = now.replace(hour=20, minute=0)
    with get_connection() as connection:
        vehicles = {}
        for code, name, branch, kind, category, seats, transmission, fuel, cents in VEHICLES:
            cursor = connection.execute(
                "INSERT INTO vehicles (fleet_code, name, branch, vehicle_type, category, seats, transmission, "
                "fuel_type, daily_rate_cents, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'available')",
                (code, name, branch, kind, category, seats, transmission, fuel, cents))
            vehicles[code] = (cursor.lastrowid, name, branch, cents)
        for username, code, offset, hours, status in BOOKINGS:
            vehicle_id, name, branch, cents = vehicles[code]
            pickup = now + timedelta(hours=offset)
            if 0 < offset <= 3:  # "pickup today": keep it on today's date even when seeded late at night
                pickup = max(min(pickup, now.replace(hour=23, minute=55)), now + timedelta(minutes=5))
            return_time = pickup + timedelta(hours=hours) if hours else max(end_of_today, now + timedelta(hours=1))
            days = -(-(return_time - pickup) // timedelta(days=1))
            connection.execute(
                "INSERT INTO reservations (reference, request_key, user_id, vehicle_id, vehicle_name, branch, pickup, "
                "return_time, daily_rate_cents, charged_days, total_cents, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("CR-" + secrets.token_hex(8).upper(), secrets.token_urlsafe(32), users[username], vehicle_id, name,
                 branch, fmt(pickup), fmt(return_time), cents, days, cents * days, status))
        complete_demo_history(connection)
    add_vehicle_photos()
    add_demo_inspections()
    print("Demo data added. Sign in at http://127.0.0.1:8000/login with any of these (password: " + PASSWORD + "):")
    for _, _, username, role in ACCOUNTS:
        print(f"  {username:16} {role}")
    print("To try the damage check: sign in as demo_staff, open Daily rentals (Waterloo), choose Record return\n"
          "on the Toyota Corolla, and upload the four photos in demo/photos/inspection/return.")


if __name__ == "__main__":
    main()
