"""Customer email notifications, recorded in an outbox table.

The prototype has no mail server, so each email is saved in the emails table and
shown to staff on the Email outbox page instead of being delivered. Emails are
written in the same transaction as the booking change they describe, so an email
exists exactly when the change was saved. A real mail service can later deliver
pending outbox rows without changing the callers.
"""

from pathlib import Path

from app.database import get_connection


def money(cents: int) -> str:
    return f"{cents // 100:,}.{cents % 100:02d}"


def _when(value: str) -> str:
    return value.replace("T", " ")


def queue_email(connection, user_id: int, reservation_id: int | None, kind: str, subject: str,
                body: str, now: str) -> None:
    user = connection.execute("SELECT name, email FROM users WHERE id = ?", (user_id,)).fetchone()
    connection.execute(
        "INSERT INTO emails (user_id, reservation_id, to_address, kind, subject, body, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_id, reservation_id, user["email"], kind, subject, f"Hi {user['name']},\n\n{body}\n\nCar Rental System", now))


def booking_confirmed(connection, booking, card_text: str, now: str) -> None:
    queue_email(connection, booking["user_id"], booking["id"], "booking_confirmed",
                f"Reservation confirmed: {booking['reference']}",
                f"Your {booking['vehicle_name']} is reserved.\n\n"
                f"Reference: {booking['reference']}\nBranch: {booking['branch']}\n"
                f"Pickup: {_when(booking['pickup'])}\nReturn: {_when(booking['return_time'])}\n"
                f"Total charged: ${money(booking['total_cents'])} ({card_text})\n\n"
                "You can cancel online for free until 24 hours before pickup.", now)


def booking_cancelled(connection, booking, refunded: bool, now: str) -> None:
    refund = (f"A refund of ${money(booking['total_cents'])} has been issued to your card."
              if refunded else "No payment was taken for this booking, so there is nothing to refund.")
    queue_email(connection, booking["user_id"], booking["id"], "booking_cancelled",
                f"Reservation cancelled: {booking['reference']}",
                f"Your reservation for the {booking['vehicle_name']} has been cancelled.\n\n"
                f"Reference: {booking['reference']}\nBranch: {booking['branch']}\n"
                f"Pickup was: {_when(booking['pickup'])}\n\n{refund}", now)


def inspection_report(connection, booking, summary: str, now: str) -> None:
    queue_email(connection, booking["user_id"], booking["id"], "inspection_report",
                f"Return inspection report: {booking['reference']}",
                f"Thank you for returning the {booking['vehicle_name']}.\n\n"
                f"Reference: {booking['reference']}\nReturned: {_when(now)}\n\n"
                f"Inspection result: {summary}\n\n"
                "Your pickup and return photos, compared automatically, are in your account under this booking "
                f"(/reservations/{booking['reference']}/inspection).", now)


def damage_confirmed(connection, booking, now: str) -> None:
    queue_email(connection, booking["user_id"], booking["id"], "damage_confirmed",
                f"Damage confirmed after return: {booking['reference']}",
                f"After reviewing the return inspection for your {booking['vehicle_name']}, our staff confirmed "
                "new damage that was not present at pickup. The marked photos are in your account under this "
                f"booking (/reservations/{booking['reference']}/inspection). We will contact you about next steps.",
                now)


KINDS = {"booking_confirmed": "Booking confirmed", "booking_cancelled": "Booking cancelled",
         "inspection_report": "Inspection report", "damage_confirmed": "Damage confirmed"}


def list_emails(database: Path, limit: int = 200) -> list:
    with get_connection(database) as connection:
        return connection.execute(
            "SELECT emails.*, reservations.reference FROM emails "
            "LEFT JOIN reservations ON reservations.id = emails.reservation_id "
            "ORDER BY emails.created_at DESC, emails.id DESC LIMIT ?", (limit,)).fetchall()


def get_email(database: Path, email_id: int):
    with get_connection(database) as connection:
        return connection.execute(
            "SELECT emails.*, reservations.reference FROM emails "
            "LEFT JOIN reservations ON reservations.id = emails.reservation_id WHERE emails.id = ?",
            (email_id,)).fetchone()


def latest_email_for(database: Path, reservation_id: int, kind: str):
    with get_connection(database) as connection:
        return connection.execute("SELECT * FROM emails WHERE reservation_id = ? AND kind = ? ORDER BY id DESC LIMIT 1",
                                  (reservation_id, kind)).fetchone()
