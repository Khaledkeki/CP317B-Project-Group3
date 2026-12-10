"""Vehicle inspections at pickup and return, with automated damage detection.

At pickup, staff photograph the car from four fixed angles and record mileage and fuel.
At return, they photograph the same four angles; each return photo is compared with
the pickup photo of the same angle (app.damage) and any new damage is marked on it.
Staff then confirm the damage (the car goes to repair) or dismiss it (e.g. dirt).
"""

import json
from pathlib import Path

from app import damage, media, notifications
from app.database import get_connection
from app.reservations import ReturnError, check_pickup, check_return, now_minute, record_pickup_on, record_return_on

ANGLES = {"front": "Front", "driver_side": "Driver side", "passenger_side": "Passenger side", "rear": "Rear"}
ANGLE_HINTS = {
    "front": "Stand in front of the car, centred, with the whole bumper and both headlights in the frame.",
    "driver_side": "Stand level with the driver's door, far enough back to fit the whole side of the car.",
    "passenger_side": "Stand level with the passenger door, far enough back to fit the whole side of the car.",
    "rear": "Stand behind the car, centred, with the whole rear bumper and both tail lights in the frame.",
}
FUEL_LEVELS = {0: "Empty", 1: "1/8", 2: "1/4", 3: "3/8", 4: "1/2", 5: "5/8", 6: "3/4", 7: "7/8", 8: "Full"}
STATUS_LABELS = {"clear": "No new damage", "detected": "Possible new damage", "confirmed": "Damage confirmed",
                 "dismissed": "Reviewed: no damage", "not_compared": "Not compared (no pickup photos)"}
RESULT_LABELS = {"clear": "No new damage", "damage": "Possible new damage", "unaligned": "Could not compare",
                 "not_compared": "No pickup photo"}


class InspectionError(ValueError):
    def __init__(self, errors: dict[str, str], status_code: int = 400):
        self.errors, self.status_code = errors, status_code
        super().__init__(" ".join(errors.values()))


def _details(mileage: str, fuel: str, errors: dict) -> tuple[int, int]:
    mileage, fuel = str(mileage).strip().replace(",", ""), str(fuel).strip()
    if not mileage.isdigit() or not 0 <= int(mileage) <= 2_000_000:
        errors["mileage"] = "Enter the odometer reading in kilometres (whole number)."
    if not fuel.isdigit() or int(fuel) not in FUEL_LEVELS:
        errors["fuel"] = "Choose the fuel level."
    return (int(mileage) if "mileage" not in errors else 0), (int(fuel) if "fuel" not in errors else 0)


def _photos(uploads: dict[str, bytes], errors: dict) -> dict[str, bytes]:
    cleaned = {}
    for angle, label in ANGLES.items():
        try:
            if not uploads.get(angle):
                raise damage.ImageError(f"Add the {label.lower()} photo.")
            cleaned[angle] = damage.normalise_upload(uploads[angle])
        except damage.ImageError as error:
            errors[angle] = str(error)
    return cleaned


def _booking(connection, reference: str):
    row = connection.execute("SELECT * FROM reservations WHERE reference = ?", (reference,)).fetchone()
    if row is None:
        raise InspectionError({"form": "Booking not found."}, 404)
    return row


def _insert(connection, booking_id: int, stage: str, mileage: int, fuel: int, staff_id: int, now: str,
            damage_status: str | None, photos: list[tuple]) -> None:
    if connection.execute("SELECT 1 FROM inspections WHERE reservation_id = ? AND stage = ?",
                          (booking_id, stage)).fetchone():
        raise InspectionError({"form": f"The {stage} inspection for this booking was already recorded."}, 409)
    cursor = connection.execute(
        "INSERT INTO inspections (reservation_id, stage, mileage, fuel_eighths, inspected_by, created_at, damage_status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)", (booking_id, stage, mileage, fuel, staff_id, now, damage_status))
    connection.executemany(
        "INSERT INTO inspection_photos (inspection_id, angle, photo, annotated, result, similarity, regions) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)", [(cursor.lastrowid, *photo) for photo in photos])


def pickup_form_check(database: Path, reference: str) -> None:
    """Raise ReturnError if this booking cannot be picked up now (shown before the form)."""
    with get_connection(database) as connection:
        check_pickup(connection, reference, now_minute())


def return_form_check(database: Path, reference: str) -> None:
    with get_connection(database) as connection:
        check_return(connection, reference, now_minute())


def record_pickup_inspection(database: Path, reference: str, staff_id: int, mileage: str, fuel: str,
                             uploads: dict[str, bytes]) -> None:
    """Save the pickup photos and details, and record the pickup, in one transaction."""
    errors = {}
    mileage_value, fuel_value = _details(mileage, fuel, errors)
    photos = _photos(uploads, errors)
    if errors:
        raise InspectionError(errors)
    names = {angle: media.store(database, "inspections", data) for angle, data in photos.items()}
    try:
        with get_connection(database) as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = now_minute()
            booking = record_pickup_on(connection, reference, now)
            _insert(connection, booking["id"], "pickup", mileage_value, fuel_value, staff_id, now, None,
                    [(angle, name, None, None, None, "[]") for angle, name in names.items()])
    except Exception:
        media.remove(database, "inspections", names.values())
        raise


def record_return_inspection(database: Path, reference: str, staff_id: int, mileage: str, fuel: str,
                             uploads: dict[str, bytes]) -> str:
    """Save the return photos, compare each with its pickup photo, and record the return.

    Returns the overall damage status: clear, detected, or not_compared.
    """
    errors = {}
    mileage_value, fuel_value = _details(mileage, fuel, errors)
    photos = _photos(uploads, errors)
    with get_connection(database) as connection:
        booking = _booking(connection, reference)
        check_return(connection, reference, now_minute())
        pickup = connection.execute("SELECT * FROM inspections WHERE reservation_id = ? AND stage = 'pickup'",
                                    (booking["id"],)).fetchone()
        pickup_photos = {row["angle"]: row["photo"] for row in connection.execute(
            "SELECT angle, photo FROM inspection_photos WHERE inspection_id = ?", (pickup["id"],))} if pickup else {}
    if pickup and "mileage" not in errors and mileage_value < pickup["mileage"]:
        errors["mileage"] = f"The reading can't be lower than at pickup ({pickup['mileage']:,} km)."
    if errors:
        raise InspectionError(errors)

    # Run the comparison before taking the write lock: it takes a second or two per angle.
    stored, rows, results = [], [], []
    try:
        for angle, data in photos.items():
            name = media.store(database, "inspections", data)
            stored.append(name)
            if angle in pickup_photos:
                result = damage.compare(media.read(database, "inspections", pickup_photos[angle]), data)
                annotated = media.store(database, "inspections", result.annotated)
                stored.append(annotated)
                regions = json.dumps([region.__dict__ for region in result.regions])
                rows.append((angle, name, annotated, result.status, result.similarity, regions))
                results.append(result.status)
            else:
                rows.append((angle, name, None, "not_compared", None, "[]"))
                results.append("not_compared")
        if not pickup:
            status = "not_compared"
        else:
            status = "detected" if "damage" in results else "clear"
        with get_connection(database) as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = now_minute()
            booking = record_return_on(connection, reference, now)
            _insert(connection, booking["id"], "return", mileage_value, fuel_value, staff_id, now, status, rows)
            unaligned = results.count("unaligned")
            summary = {"clear": "no new damage was detected.",
                       "detected": "possible new damage was detected and is being reviewed by our staff.",
                       "not_compared": "no pickup photos were on file, so no comparison was made."}[status]
            if unaligned and status != "detected":
                summary += f" {unaligned} photo{'s' if unaligned > 1 else ''} could not be compared automatically."
            notifications.inspection_report(connection, booking, "Return inspection complete: " + summary, now)
        return status
    except Exception:
        media.remove(database, "inspections", stored)
        raise


def review_damage(database: Path, reference: str, staff_id: int, decision: str) -> None:
    """Staff confirm detected damage (vehicle goes to repair) or dismiss it."""
    if decision not in ("confirm", "dismiss"):
        raise InspectionError({"form": "Choose confirm or dismiss."})
    with get_connection(database) as connection:
        connection.execute("BEGIN IMMEDIATE")
        booking = _booking(connection, reference)
        row = connection.execute("SELECT * FROM inspections WHERE reservation_id = ? AND stage = 'return'",
                                 (booking["id"],)).fetchone()
        if row is None or row["damage_status"] != "detected":
            raise InspectionError({"form": "This inspection has no damage waiting for review."}, 409)
        now = now_minute()
        connection.execute("UPDATE inspections SET damage_status = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?",
                           ("confirmed" if decision == "confirm" else "dismissed", staff_id, now, row["id"]))
        if decision == "confirm":
            connection.execute("UPDATE vehicles SET status = 'under_repair', version = version + 1 "
                               "WHERE id = ? AND retired_at IS NULL", (booking["vehicle_id"],))
            notifications.damage_confirmed(connection, booking, now)


def report(database: Path, reference: str, user_id: int | None = None) -> dict | None:
    """Everything the inspection report page shows. With user_id, only that customer's booking."""
    with get_connection(database) as connection:
        sql = ("SELECT reservations.*, users.name AS customer_name, vehicles.fleet_code, vehicles.status AS vehicle_status "
               "FROM reservations JOIN users ON users.id = reservations.user_id "
               "JOIN vehicles ON vehicles.id = reservations.vehicle_id WHERE reference = ?")
        args = [reference]
        if user_id is not None:
            sql += " AND reservations.user_id = ?"
            args.append(user_id)
        booking = connection.execute(sql, args).fetchone()
        if booking is None:
            return None
        stages = {}
        for row in connection.execute(
                "SELECT inspections.*, users.name AS inspector FROM inspections JOIN users ON users.id = inspected_by "
                "WHERE reservation_id = ?", (booking["id"],)):
            photos = {p["angle"]: {**dict(p), "regions": json.loads(p["regions"])} for p in connection.execute(
                "SELECT * FROM inspection_photos WHERE inspection_id = ?", (row["id"],))}
            stages[row["stage"]] = {**dict(row), "photos": photos}
    pickup, returned = stages.get("pickup"), stages.get("return")
    return {
        "booking": booking, "pickup": pickup, "return": returned,
        "distance": returned["mileage"] - pickup["mileage"] if pickup and returned else None,
        "fuel_change": returned["fuel_eighths"] - pickup["fuel_eighths"] if pickup and returned else None,
        "damage_count": sum(len(p["regions"]) for p in returned["photos"].values()) if returned else 0,
    }


def photo_owner(database: Path, name: str):
    """The customer id and booking for an inspection photo (original or annotated), or None."""
    with get_connection(database) as connection:
        return connection.execute(
            "SELECT reservations.user_id FROM inspection_photos "
            "JOIN inspections ON inspections.id = inspection_photos.inspection_id "
            "JOIN reservations ON reservations.id = inspections.reservation_id "
            "WHERE inspection_photos.photo = ? OR inspection_photos.annotated = ?", (name, name)).fetchone()


def inspection_states(database: Path, booking_ids: list[int]) -> dict[int, dict]:
    """Which inspections exist for each booking, for the daily rentals page."""
    if not booking_ids:
        return {}
    marks = ",".join("?" for _ in booking_ids)
    states: dict[int, dict] = {}
    with get_connection(database) as connection:
        for row in connection.execute(
                f"SELECT reservation_id, stage, damage_status FROM inspections WHERE reservation_id IN ({marks})",
                booking_ids):
            states.setdefault(row["reservation_id"], {})[row["stage"]] = row["damage_status"] or "done"
    return states
