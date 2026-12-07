"""SQLite persistence layer for MediSync AI."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Iterator

from app.config import DB_PATH


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS facilities (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    short_code TEXT NOT NULL,
    facility_type TEXT NOT NULL,
    city TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    cold_chain_capable INTEGER NOT NULL DEFAULT 1,
    storage_capacity_units INTEGER NOT NULL DEFAULT 5000
);

CREATE TABLE IF NOT EXISTS medicines (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    generic_name TEXT NOT NULL,
    category TEXT NOT NULL,
    unit TEXT NOT NULL,
    unit_cost REAL NOT NULL,
    criticality TEXT NOT NULL,
    cold_chain_required INTEGER NOT NULL DEFAULT 0,
    supplier_lead_time_days INTEGER NOT NULL DEFAULT 7,
    min_order_qty INTEGER NOT NULL DEFAULT 20,
    safety_days INTEGER NOT NULL DEFAULT 10
);

CREATE TABLE IF NOT EXISTS inventory_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id TEXT NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    medicine_id TEXT NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    batch_code TEXT NOT NULL,
    quantity REAL NOT NULL,
    expiry_date TEXT NOT NULL,
    received_date TEXT NOT NULL,
    UNIQUE(facility_id, medicine_id, batch_code)
);

CREATE TABLE IF NOT EXISTS consumption_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id TEXT NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    medicine_id TEXT NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    units_consumed REAL NOT NULL,
    UNIQUE(facility_id, medicine_id, date)
);

CREATE TABLE IF NOT EXISTS transport_routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_facility_id TEXT NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    to_facility_id TEXT NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    distance_km REAL NOT NULL,
    transit_hours REAL NOT NULL,
    transport_cost REAL NOT NULL,
    cold_chain_supported INTEGER NOT NULL DEFAULT 1,
    max_units_per_trip INTEGER NOT NULL DEFAULT 500,
    UNIQUE(from_facility_id, to_facility_id)
);

CREATE TABLE IF NOT EXISTS transfer_proposals (
    id TEXT PRIMARY KEY,
    from_facility_id TEXT NOT NULL REFERENCES facilities(id),
    to_facility_id TEXT NOT NULL REFERENCES facilities(id),
    medicine_id TEXT NOT NULL REFERENCES medicines(id),
    batch_code TEXT NOT NULL,
    quantity REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING_APPROVAL',
    priority_score REAL NOT NULL,
    expiry_date TEXT NOT NULL,
    transit_hours REAL NOT NULL,
    distance_km REAL NOT NULL,
    estimated_cost REAL NOT NULL,
    wastage_prevented_units REAL NOT NULL DEFAULT 0,
    rationale TEXT NOT NULL,
    reviewer TEXT,
    review_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS procurement_orders (
    id TEXT PRIMARY KEY,
    facility_id TEXT NOT NULL REFERENCES facilities(id),
    medicine_id TEXT NOT NULL REFERENCES medicines(id),
    recommended_qty INTEGER NOT NULL,
    estimated_cost REAL NOT NULL,
    lead_time_days INTEGER NOT NULL,
    urgency TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'RECOMMENDED',
    rationale TEXT NOT NULL,
    reviewer TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


@contextmanager
def get_connection(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    """Yield a configured SQLite connection with row factory enabled."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path = DB_PATH) -> None:
    """Initialize all database tables."""
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
