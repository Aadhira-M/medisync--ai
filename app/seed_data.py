"""Realistic seed data generator for MediSync AI.

Includes the exact 3-facility example scenario (Facility A, B, C with Medicine X, Y, Z)
plus additional essential clinical medicines with cold-chain constraints and 45 days of
historical consumption time-series.
"""

from datetime import date, timedelta
import math
from pathlib import Path
import random

from app.config import DB_PATH
from app.database import get_connection, init_db


def seed_database(db_path: Path = DB_PATH, reference_date: date | None = None, force: bool = False) -> bool:
    """Populate SQLite database with realistic facilities, medicines, batches, routes, and history.

    Returns True if seeded, False if data already existed and force=False.
    """
    init_db(db_path)
    today = reference_date or date.today()

    with get_connection(db_path) as conn:
        existing = conn.execute("SELECT COUNT(*) FROM facilities").fetchone()[0]
        if existing > 0 and not force:
            return False

        if force:
            conn.executescript(
                """
                DELETE FROM transfer_proposals;
                DELETE FROM procurement_orders;
                DELETE FROM consumption_history;
                DELETE FROM inventory_batches;
                DELETE FROM transport_routes;
                DELETE FROM medicines;
                DELETE FROM facilities;
                """
            )

        facilities = [
            ("FAC-A", "Facility A — Metro General Hospital", "FAC-A", "Tertiary Hospital", "Central District", 12.9716, 77.5946, 1, 8000),
            ("FAC-B", "Facility B — Riverside Regional Clinic", "FAC-B", "Community Hospital", "East Riverside", 12.9850, 77.6600, 1, 5000),
            ("FAC-C", "Facility C — Northside Medical Center", "FAC-C", "Specialty Center", "North Corridor", 13.0350, 77.5970, 1, 6000),
        ]
        conn.executemany(
            """
            INSERT INTO facilities (id, name, short_code, facility_type, city, latitude, longitude, cold_chain_capable, storage_capacity_units)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            facilities,
        )

        medicines = [
            ("MED-X", "Medicine X (Ceftriaxone 1g IV)", "Ceftriaxone Sodium", "Essential Antibiotic", "vials", 18.50, "CRITICAL", 0, 8, 40, 10),
            ("MED-Y", "Medicine Y (Epinephrine 0.3mg)", "Epinephrine Auto-Injector", "Emergency / ICU", "pens", 65.00, "CRITICAL", 0, 10, 25, 12),
            ("MED-Z", "Medicine Z (Paracetamol 1g IV)", "Acetaminophen IV", "Analgesic / Antipyretic", "bottles", 6.20, "HIGH", 0, 6, 50, 10),
            ("MED-INS", "Insulin Glargine 100U/mL", "Insulin Glargine", "Endocrine / Cold-Chain", "pens", 28.00, "CRITICAL", 1, 9, 30, 12),
            ("MED-AMX", "Amoxicillin 500mg Cap", "Amoxicillin Trihydrate", "Primary Care Antibiotic", "packs", 4.80, "MODERATE", 0, 5, 60, 10),
        ]
        conn.executemany(
            """
            INSERT INTO medicines (id, name, generic_name, category, unit, unit_cost, criticality, cold_chain_required, supplier_lead_time_days, min_order_qty, safety_days)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            medicines,
        )

        # Bidirectional transport routes between facilities
        routes = [
            ("FAC-A", "FAC-B", 14.5, 1.5, 42.0, 1, 300),
            ("FAC-B", "FAC-A", 14.5, 1.5, 42.0, 1, 300),
            ("FAC-A", "FAC-C", 11.2, 1.2, 35.0, 1, 300),
            ("FAC-C", "FAC-A", 11.2, 1.2, 35.0, 1, 300),
            ("FAC-B", "FAC-C", 19.8, 2.2, 55.0, 0, 250),  # Non-cold-chain courier route between B & C
            ("FAC-C", "FAC-B", 19.8, 2.2, 55.0, 0, 250),
        ]
        conn.executemany(
            """
            INSERT INTO transport_routes (from_facility_id, to_facility_id, distance_km, transit_hours, transport_cost, cold_chain_supported, max_units_per_trip)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            routes,
        )

        # Exact inventory totals from Section 4 for Medicine X, Y, Z:
        # Med X: A=5, B=100, C=20
        # Med Y: A=80, B=10, C=15
        # Med Z: A=20, B=15, C=120
        # Plus Insulin & Amoxicillin batches
        batches = [
            # Medicine X
            ("FAC-A", "MED-X", "CX-A01", 5.0, (today + timedelta(days=90)).isoformat(), (today - timedelta(days=40)).isoformat()),
            ("FAC-B", "MED-X", "CX-B01-EXP", 40.0, (today + timedelta(days=18)).isoformat(), (today - timedelta(days=90)).isoformat()),
            ("FAC-B", "MED-X", "CX-B02", 60.0, (today + timedelta(days=180)).isoformat(), (today - timedelta(days=20)).isoformat()),
            ("FAC-C", "MED-X", "CX-C01", 20.0, (today + timedelta(days=120)).isoformat(), (today - timedelta(days=30)).isoformat()),
            # Medicine Y
            ("FAC-A", "MED-Y", "EP-A01-EXP", 35.0, (today + timedelta(days=22)).isoformat(), (today - timedelta(days=110)).isoformat()),
            ("FAC-A", "MED-Y", "EP-A02", 45.0, (today + timedelta(days=210)).isoformat(), (today - timedelta(days=15)).isoformat()),
            ("FAC-B", "MED-Y", "EP-B01", 10.0, (today + timedelta(days=140)).isoformat(), (today - timedelta(days=45)).isoformat()),
            ("FAC-C", "MED-Y", "EP-C01", 15.0, (today + timedelta(days=95)).isoformat(), (today - timedelta(days=35)).isoformat()),
            # Medicine Z
            ("FAC-A", "MED-Z", "PZ-A01", 20.0, (today + timedelta(days=130)).isoformat(), (today - timedelta(days=25)).isoformat()),
            ("FAC-B", "MED-Z", "PZ-B01", 15.0, (today + timedelta(days=110)).isoformat(), (today - timedelta(days=30)).isoformat()),
            ("FAC-C", "MED-Z", "PZ-C01-EXP", 55.0, (today + timedelta(days=24)).isoformat(), (today - timedelta(days=95)).isoformat()),
            ("FAC-C", "MED-Z", "PZ-C02", 65.0, (today + timedelta(days=240)).isoformat(), (today - timedelta(days=10)).isoformat()),
            # Insulin Glargine (Cold-Chain): A has low stock, B has surplus (no cold-chain B->C, but B->A has cold-chain!)
            ("FAC-A", "MED-INS", "IN-A01", 8.0, (today + timedelta(days=75)).isoformat(), (today - timedelta(days=25)).isoformat()),
            ("FAC-B", "MED-INS", "IN-B01-EXP", 28.0, (today + timedelta(days=20)).isoformat(), (today - timedelta(days=65)).isoformat()),
            ("FAC-B", "MED-INS", "IN-B02", 42.0, (today + timedelta(days=160)).isoformat(), (today - timedelta(days=12)).isoformat()),
            ("FAC-C", "MED-INS", "IN-C01", 6.0, (today + timedelta(days=85)).isoformat(), (today - timedelta(days=30)).isoformat()),
            # Amoxicillin 500mg
            ("FAC-A", "MED-AMX", "AM-A01", 95.0, (today + timedelta(days=190)).isoformat(), (today - timedelta(days=20)).isoformat()),
            ("FAC-B", "MED-AMX", "AM-B01", 65.0, (today + timedelta(days=150)).isoformat(), (today - timedelta(days=18)).isoformat()),
            ("FAC-C", "MED-AMX", "AM-C01", 12.0, (today + timedelta(days=110)).isoformat(), (today - timedelta(days=40)).isoformat()),
        ]
        conn.executemany(
            """
            INSERT INTO inventory_batches (facility_id, medicine_id, batch_code, quantity, expiry_date, received_date)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            batches,
        )

        # 45-day consumption history calibrated so Facility A runs out of Med X in ~4 days (5 / 1.25 = 4d),
        # Facility B consumes Med X at ~1.45/day (so 40 units expiring in 18d will waste ~14 units!),
        # Facility B runs out of Med Y in ~4.5 days, Facility C is low on Insulin & Amoxicillin, etc.
        demand_profiles = {
            ("FAC-A", "MED-X"): (1.10, 0.008, 0.12),   # Rising trend -> ~1.25/day => 5 / 1.25 = 4 days!
            ("FAC-B", "MED-X"): (1.50, -0.002, 0.14),  # Steady/slightly falling -> ~1.45/day => expiry waste!
            ("FAC-C", "MED-X"): (1.40, 0.001, 0.15),
            ("FAC-A", "MED-Y"): (1.30, -0.001, 0.14),  # 80 units, 35 expiring in 22d => ~6 units waste!
            ("FAC-B", "MED-Y"): (1.95, 0.012, 0.16),   # Rising -> ~2.2/day => 10 / 2.2 = ~4.5 days!
            ("FAC-C", "MED-Y"): (1.75, 0.002, 0.15),   # 15 units => ~8.5 days
            ("FAC-A", "MED-Z"): (2.90, 0.015, 0.22),   # 20 units / ~3.2 = ~6.2 days
            ("FAC-B", "MED-Z"): (1.45, 0.002, 0.15),   # 15 units => ~10 days
            ("FAC-C", "MED-Z"): (1.75, -0.002, 0.14),  # 120 units (55 exp 24d) => ~13 units waste!
            ("FAC-A", "MED-INS"): (1.85, 0.012, 0.15), # 8 units / ~2.0 = ~4 days!
            ("FAC-B", "MED-INS"): (1.10, 0.000, 0.10), # 70 units (28 exp 20d) => ~6 units waste!
            ("FAC-C", "MED-INS"): (1.50, 0.010, 0.15), # 6 units / ~1.7 = ~3.5 days (no cold chain B->C!)
            ("FAC-A", "MED-AMX"): (3.10, 0.004, 0.25),
            ("FAC-B", "MED-AMX"): (2.40, 0.002, 0.20),
            ("FAC-C", "MED-AMX"): (2.80, 0.014, 0.22), # 12 units / ~3.1 = ~3.9 days
        }

        rng = random.Random(42)
        history_rows = []
        days_back = 45
        for (fac_id, med_id), (base, slope, noise_scale) in demand_profiles.items():
            for d_idx in range(days_back, 0, -1):
                day = today - timedelta(days=d_idx)
                t = days_back - d_idx  # 0 .. 44
                # Gentle weekday effect (slightly lower on Sunday)
                weekday_factor = 0.88 if day.weekday() == 6 else (0.95 if day.weekday() == 5 else 1.03)
                wave = 1.0 + 0.04 * math.sin(t * 0.45)
                val = max(0.2, (base + slope * t) * weekday_factor * wave + rng.gauss(0, noise_scale))
                history_rows.append((fac_id, med_id, day.isoformat(), round(val, 2)))

        conn.executemany(
            """
            INSERT INTO consumption_history (facility_id, medicine_id, date, units_consumed)
            VALUES (?, ?, ?, ?)
            """,
            history_rows,
        )

    return True
