"""SQLite connection helpers; no third-party database server is required."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from collections.abc import Iterator


PROJECT_DIR = Path(__file__).resolve().parent.parent
DATABASE_PATH = PROJECT_DIR / "data" / "car_rental.db"


@contextmanager
def get_connection(database_path: Path = DATABASE_PATH) -> Iterator[sqlite3.Connection]:
    """Open one connection, commit successful work, and always close it."""
    connection = sqlite3.connect(database_path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize_database(database_path: Path = DATABASE_PATH) -> None:
    """Create prototype tables while retaining existing records."""
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with get_connection(database_path) as connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL,
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'customer'
                    CHECK (role IN ('customer', 'staff', 'manager'))
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS vehicles (
                id INTEGER PRIMARY KEY,
                fleet_code TEXT NOT NULL COLLATE NOCASE UNIQUE,
                name TEXT NOT NULL,
                branch TEXT NOT NULL COLLATE NOCASE,
                vehicle_type TEXT NOT NULL,
                category TEXT NOT NULL,
                seats INTEGER NOT NULL CHECK (seats BETWEEN 1 AND 15),
                transmission TEXT NOT NULL CHECK (transmission IN ('automatic', 'manual')),
                fuel_type TEXT NOT NULL,
                daily_rate_cents INTEGER NOT NULL CHECK (daily_rate_cents BETWEEN 1 AND 999999),
                status TEXT NOT NULL CHECK (status IN ('available', 'rented', 'under_repair')),
                retired_at TEXT,
                version INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS reservations (
                id INTEGER PRIMARY KEY,
                reference TEXT NOT NULL UNIQUE,
                request_key TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL REFERENCES users(id),
                vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
                vehicle_name TEXT NOT NULL,
                branch TEXT NOT NULL,
                pickup TEXT NOT NULL,
                return_time TEXT NOT NULL,
                daily_rate_cents INTEGER NOT NULL CHECK (daily_rate_cents > 0),
                charged_days INTEGER NOT NULL CHECK (charged_days > 0),
                total_cents INTEGER NOT NULL CHECK (total_cents > 0),
                status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'cancelled')),
                returned_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CHECK (pickup < return_time)
            );
            CREATE INDEX IF NOT EXISTS reservations_availability
                ON reservations(vehicle_id, status, pickup, return_time);
            CREATE INDEX IF NOT EXISTS reservations_customer
                ON reservations(user_id, pickup);
            CREATE INDEX IF NOT EXISTS reservations_daily
                ON reservations(branch, pickup);
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY,
                reservation_id INTEGER NOT NULL UNIQUE REFERENCES reservations(id),
                token TEXT NOT NULL UNIQUE,
                card_brand TEXT NOT NULL,
                card_last4 TEXT NOT NULL CHECK (length(card_last4) = 4),
                exp_month INTEGER NOT NULL CHECK (exp_month BETWEEN 1 AND 12),
                exp_year INTEGER NOT NULL,
                cardholder TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                status TEXT NOT NULL DEFAULT 'captured' CHECK (status IN ('captured', 'refunded')),
                created_at TEXT NOT NULL,
                refunded_at TEXT
            );
            CREATE TABLE IF NOT EXISTS emails (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                reservation_id INTEGER REFERENCES reservations(id),
                to_address TEXT NOT NULL,
                kind TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS emails_recent ON emails(created_at);
            CREATE TABLE IF NOT EXISTS inspections (
                id INTEGER PRIMARY KEY,
                reservation_id INTEGER NOT NULL REFERENCES reservations(id),
                stage TEXT NOT NULL CHECK (stage IN ('pickup', 'return')),
                mileage INTEGER NOT NULL CHECK (mileage BETWEEN 0 AND 2000000),
                fuel_eighths INTEGER NOT NULL CHECK (fuel_eighths BETWEEN 0 AND 8),
                inspected_by INTEGER NOT NULL REFERENCES users(id),
                created_at TEXT NOT NULL,
                damage_status TEXT CHECK (damage_status IN
                    ('clear', 'detected', 'confirmed', 'dismissed', 'not_compared')),
                reviewed_by INTEGER REFERENCES users(id),
                reviewed_at TEXT,
                UNIQUE (reservation_id, stage)
            );
            CREATE TABLE IF NOT EXISTS inspection_photos (
                id INTEGER PRIMARY KEY,
                inspection_id INTEGER NOT NULL REFERENCES inspections(id),
                angle TEXT NOT NULL CHECK (angle IN ('front', 'driver_side', 'passenger_side', 'rear')),
                photo TEXT NOT NULL,
                annotated TEXT,
                result TEXT CHECK (result IN ('clear', 'damage', 'unaligned', 'not_compared')),
                similarity REAL,
                regions TEXT NOT NULL DEFAULT '[]',
                UNIQUE (inspection_id, angle)
            );
        """)
        # Serialize the check-and-alter so two workers starting on an older
        # database cannot both try to add the same column.
        connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(reservations)")}
        for column in ("returned_at", "picked_up_at"):
            if column not in columns:
                connection.execute(f"ALTER TABLE reservations ADD COLUMN {column} TEXT")
        if "photo" not in {row["name"] for row in connection.execute("PRAGMA table_info(vehicles)")}:
            connection.execute("ALTER TABLE vehicles ADD COLUMN photo TEXT")
