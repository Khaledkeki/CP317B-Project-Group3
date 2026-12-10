"""Atomic reservation creation and customer-owned reservation queries."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import re
import secrets

from app import notifications
from app.database import get_connection
from app.payments import CardToken, get_payment, record_payment, refund_payment
from app.search import BOOKABLE_VEHICLE, validate_dates

CANCEL_CUTOFF_HOURS = 24


class ReservationError(ValueError):
    pass


class CancellationError(ValueError):
    """Raised with a customer-facing message when a booking cannot be cancelled."""


class ReturnError(ValueError):
    """Raised with a staff-facing message when a return cannot be recorded."""


@dataclass(frozen=True)
class Quote:
    vehicle_id: int
    version: int
    name: str
    branch: str
    pickup: str
    return_time: str
    rate_cents: int
    days: int
    total_cents: int

    @property
    def rate(self):
        return money(self.rate_cents)

    @property
    def total(self):
        return money(self.total_cents)


def money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def quote_on_connection(connection, vehicle_id: int, branch: str, pickup: str, return_time: str) -> Quote:
    dates, errors = validate_dates({"pickup": pickup, "return_time": return_time})
    if errors:
        raise ReservationError(" ".join(errors.values()))
    vehicle = connection.execute("SELECT * FROM vehicles WHERE id = ? AND " + BOOKABLE_VEHICLE,
                                 (vehicle_id,)).fetchone()
    if (vehicle is None or vehicle["retired_at"] is not None
            or not branch or vehicle["branch"].casefold() != branch.strip().casefold()):
        raise ReservationError("This vehicle is no longer available at the selected branch. Please search again.")
    overlap = connection.execute(
        "SELECT 1 FROM reservations WHERE vehicle_id = ? AND status = 'confirmed' "
        "AND pickup < ? AND return_time > ? LIMIT 1", (vehicle_id, return_time, pickup),
    ).fetchone()
    if overlap:
        raise ReservationError("This vehicle is no longer available for those dates. Please search again.")
    duration = dates["return_time"] - dates["pickup"]
    days = (duration // timedelta(days=1)) + (1 if duration % timedelta(days=1) else 0)
    return Quote(vehicle_id, vehicle["version"], vehicle["name"], vehicle["branch"], pickup, return_time,
                 vehicle["daily_rate_cents"], days, vehicle["daily_rate_cents"] * days)


def get_quote(database: Path, vehicle_id: int, branch: str, pickup: str, return_time: str) -> Quote:
    with get_connection(database) as connection:
        return quote_on_connection(connection, vehicle_id, branch, pickup, return_time)


def create_reservation(database: Path, user_id: int, vehicle_id: int, branch: str, pickup: str,
                       return_time: str, version: str, request_key: str, card: CardToken | None = None) -> str:
    """Book the vehicle, take the tokenized payment, and email a confirmation, all in one transaction.

    The booking pages always pass a card; card=None is for administrative and test bookings.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,80}", request_key):
        raise ReservationError("This booking form has expired. Please review the vehicle again.")
    with get_connection(database) as connection:
        # Reserve the SQLite write lock before checking availability, rate, and user role.
        connection.execute("BEGIN IMMEDIATE")
        user = connection.execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user or user["role"] != "customer":
            raise ReservationError("Please sign in with a customer account to reserve a car.")
        prior = connection.execute("SELECT * FROM reservations WHERE request_key = ?", (request_key,)).fetchone()
        if prior:
            if (prior["user_id"] == user_id and prior["vehicle_id"] == vehicle_id and prior["pickup"] == pickup
                    and prior["return_time"] == return_time and prior["branch"].casefold() == branch.strip().casefold()):
                return prior["reference"]
            raise ReservationError("This booking form was already used. Please search and review again.")
        quote = quote_on_connection(connection, vehicle_id, branch, pickup, return_time)
        if not re.fullmatch(r"[0-9]{1,18}", version) or int(version) != quote.version:
            raise ReservationError("The vehicle details or rate changed. Please search and review the updated details.")
        reference = "CR-" + secrets.token_hex(8).upper()
        cursor = connection.execute(
            "INSERT INTO reservations (reference, request_key, user_id, vehicle_id, vehicle_name, branch, "
            "pickup, return_time, daily_rate_cents, charged_days, total_cents) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (reference, request_key, user_id, quote.vehicle_id, quote.name, quote.branch, quote.pickup,
             quote.return_time, quote.rate_cents, quote.days, quote.total_cents),
        )
        now = now_minute()
        if card:
            record_payment(connection, cursor.lastrowid, card, quote.total_cents, now)
        booking = connection.execute("SELECT * FROM reservations WHERE id = ?", (cursor.lastrowid,)).fetchone()
        notifications.booking_confirmed(
            connection, booking, f"{card.brand} ending {card.last4}" if card else "no payment taken", now)
        return reference


def get_reservation(database: Path, user_id: int, reference: str):
    with get_connection(database) as connection:
        return connection.execute("SELECT * FROM reservations WHERE user_id = ? AND reference = ?", (user_id, reference)).fetchone()


def now_minute() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M")


def phase(row, now: str) -> str:
    """Lifecycle group for one reservation row."""
    if row["status"] == "cancelled":
        return "cancelled"
    if row["returned_at"] or row["return_time"] <= now:
        return "past"
    return "current" if row["pickup"] <= now else "upcoming"


def cancel_deadline(pickup: str) -> str:
    """Online cancellation closes CANCEL_CUTOFF_HOURS before pickup."""
    return (datetime.fromisoformat(pickup) - timedelta(hours=CANCEL_CUTOFF_HOURS)).strftime("%Y-%m-%dT%H:%M")


def cancellation(booking, current: str, now: str) -> dict:
    deadline = cancel_deadline(booking["pickup"])
    closed = current == "upcoming" and now >= deadline
    return {"can_cancel": current == "upcoming" and not closed, "cancel_closed": closed, "cancel_deadline": deadline}


def booking_phase(booking) -> dict:
    now = now_minute()
    current = phase(booking, now)
    return {"phase": current, "returned_at": booking["returned_at"], **cancellation(booking, current, now)}


def rental_history(database: Path, user_id: int) -> dict[str, list[dict]]:
    """The customer's own bookings grouped into current, upcoming, past and cancelled."""
    now = now_minute()
    with get_connection(database) as connection:
        rows = connection.execute("SELECT * FROM reservations WHERE user_id = ?", (user_id,)).fetchall()
    groups: dict[str, list[dict]] = {"current": [], "upcoming": [], "past": [], "cancelled": []}
    for row in rows:
        current = phase(row, now)
        groups[current].append({**dict(row), "phase": current, **cancellation(row, current, now)})
    groups["current"].sort(key=lambda item: item["return_time"])
    groups["upcoming"].sort(key=lambda item: item["pickup"])
    groups["past"].sort(key=lambda item: item["return_time"], reverse=True)
    groups["cancelled"].sort(key=lambda item: item["pickup"], reverse=True)
    return groups


def cancel_reservation(database: Path, user_id: int, reference: str) -> None:
    """Cancel one of the customer's own future bookings."""
    now = now_minute()
    with get_connection(database) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM reservations WHERE user_id = ? AND reference = ?",
                                 (user_id, reference)).fetchone()
        if row is None:
            raise CancellationError("We couldn't find that reservation on your account.")
        if row["status"] == "cancelled":
            raise CancellationError("This reservation is already cancelled.")
        if row["returned_at"]:
            raise CancellationError("This rental has already been returned.")
        if row["pickup"] <= now or row["picked_up_at"]:
            raise CancellationError("This rental has already started, so it can no longer be cancelled online.")
        if now >= cancel_deadline(row["pickup"]):
            raise CancellationError("Online cancellation closes 24 hours before pickup.")
        updated = connection.execute(
            "UPDATE reservations SET status = 'cancelled' "
            "WHERE id = ? AND status = 'confirmed' AND returned_at IS NULL", (row["id"],))
        if updated.rowcount != 1:
            raise CancellationError("This reservation is already cancelled.")
        refunded = refund_payment(connection, row["id"], now)
        notifications.booking_cancelled(connection, row, refunded, now)


def record_return(database: Path, reference: str) -> None:
    """Mark a confirmed booking's vehicle as returned now."""
    with get_connection(database) as connection:
        connection.execute("BEGIN IMMEDIATE")
        record_return_on(connection, reference, now_minute())


def check_return(connection, reference: str, now: str):
    """The booking row if a return can be recorded now; otherwise ReturnError."""
    row = connection.execute("SELECT * FROM reservations WHERE reference = ?", (reference,)).fetchone()
    if row is None or row["status"] != "confirmed":
        raise ReturnError("That booking can't be returned. Reload the page and try again.")
    if row["returned_at"]:
        raise ReturnError("This vehicle's return was already recorded.")
    if row["pickup"] > now:
        raise ReturnError("This rental hasn't started yet, so there is nothing to return.")
    return row


def record_return_on(connection, reference: str, now: str):
    """Record a return inside the caller's transaction. Returns the booking row."""
    row = check_return(connection, reference, now)
    updated = connection.execute(
        "UPDATE reservations SET returned_at = ?, picked_up_at = COALESCE(picked_up_at, pickup) "
        "WHERE id = ? AND returned_at IS NULL", (now, row["id"]))
    if updated.rowcount != 1:
        raise ReturnError("This vehicle's return was already recorded.")
    # Automatic status: a car that went out on this booking is available again.
    connection.execute("UPDATE vehicles SET status = 'available', version = version + 1 "
                       "WHERE id = ? AND status = 'rented'", (row["vehicle_id"],))
    return row


def record_pickup(database: Path, reference: str) -> None:
    """Hand the car to the customer: record the pickup and mark the vehicle rented."""
    with get_connection(database) as connection:
        connection.execute("BEGIN IMMEDIATE")
        record_pickup_on(connection, reference, now_minute())


def check_pickup(connection, reference: str, now: str):
    """The booking row if a pickup can be recorded now; otherwise ReturnError."""
    row = connection.execute("SELECT * FROM reservations WHERE reference = ?", (reference,)).fetchone()
    if row is None or row["status"] != "confirmed":
        raise ReturnError("That booking can't be picked up. Reload the page and try again.")
    if row["picked_up_at"] or row["returned_at"]:
        raise ReturnError("This pickup was already recorded.")
    if row["pickup"][:10] > now[:10]:
        raise ReturnError("This booking's pickup day hasn't arrived yet.")
    if row["return_time"] <= now:
        raise ReturnError("This booking's rental period has already ended.")
    vehicle = connection.execute("SELECT status FROM vehicles WHERE id = ?", (row["vehicle_id"],)).fetchone()
    if vehicle["status"] == "under_repair":
        raise ReturnError("This vehicle is marked under repair. Update it in the fleet before handing it over.")
    return row


def record_pickup_on(connection, reference: str, now: str):
    """Record a pickup inside the caller's transaction. Returns the booking row."""
    row = check_pickup(connection, reference, now)
    connection.execute("UPDATE reservations SET picked_up_at = ? WHERE id = ? AND picked_up_at IS NULL",
                       (now, row["id"]))
    connection.execute("UPDATE vehicles SET status = 'rented', version = version + 1 WHERE id = ?",
                       (row["vehicle_id"],))
    return row


def get_receipt(database: Path, user_id: int, reference: str):
    """The customer's own booking with its payment (payment is None if booked without one)."""
    with get_connection(database) as connection:
        booking = connection.execute(
            "SELECT reservations.*, users.name AS customer_name, users.email AS customer_email "
            "FROM reservations JOIN users ON users.id = reservations.user_id "
            "WHERE reservations.user_id = ? AND reference = ?", (user_id, reference)).fetchone()
        return (booking, get_payment(connection, booking["id"])) if booking else (None, None)
