"""Orchestration service combining all intelligence engines and mutations."""

import csv
from datetime import date, timedelta
import io
from pathlib import Path
from typing import Any, Dict, List, Optional
import sqlite3

from app.analytics.decision_ai import answer_supply_question, build_decision_insights
from app.analytics.expiry import analyze_expiry_risks
from app.analytics.forecasting import compute_network_forecasts
from app.analytics.procurement import apply_procurement_action, generate_procurement_plan
from app.analytics.redistribution import (
    apply_transfer_action,
    generate_redistribution_plan,
    sync_transfer_proposals,
)
from app.config import DB_PATH
from app.database import get_connection
from app.seed_data import seed_database


def compute_snapshot(
    conn: sqlite3.Connection,
    reference_date: date | None = None,
    overrides: Dict[str, Dict[str, float]] | None = None,
    sync_db: bool = True,
) -> Dict[str, Any]:
    """Run the full supply intelligence pipeline and assemble dashboard payload."""
    today = reference_date or date.today()
    forecasts = compute_network_forecasts(conn, reference_date=today, overrides=overrides)
    expiry_alerts = analyze_expiry_risks(conn, forecasts, reference_date=today)
    redist = generate_redistribution_plan(conn, forecasts, expiry_alerts, reference_date=today)

    if sync_db:
        transfers = sync_transfer_proposals(conn, redist["recommended"])
        procurement = generate_procurement_plan(conn, forecasts, transfers, redist["blocked_routes"])
    else:
        # Non-mutating simulation mode
        facilities = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM facilities").fetchall()}
        medicines = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM medicines").fetchall()}
        transfers = [
            {
                "id": f"SIM-TRF-{idx:02d}",
                "status": "SIMULATED",
                "from_short": facilities[r["from_facility_id"]]["short_code"],
                "from_name": facilities[r["from_facility_id"]]["name"],
                "to_short": facilities[r["to_facility_id"]]["short_code"],
                "to_name": facilities[r["to_facility_id"]]["name"],
                "medicine_name": medicines[r["medicine_id"]]["name"],
                "unit": medicines[r["medicine_id"]]["unit"],
                "unit_cost": medicines[r["medicine_id"]]["unit_cost"],
                "cold_chain_required": bool(medicines[r["medicine_id"]]["cold_chain_required"]),
                **r,
            }
            for idx, r in enumerate(redist["recommended"], start=1)
        ]
        procurement = []

    insights = build_decision_insights(
        forecasts=forecasts,
        expiry_alerts=expiry_alerts,
        transfers=transfers,
        procurement=procurement,
        blocked_routes=redist["blocked_routes"],
    )

    facilities_list = [dict(r) for r in conn.execute("SELECT * FROM facilities ORDER BY id").fetchall()]
    medicines_list = [dict(r) for r in conn.execute("SELECT * FROM medicines ORDER BY id").fetchall()]
    routes_list = [dict(r) for r in conn.execute("SELECT * FROM transport_routes ORDER BY from_facility_id, to_facility_id").fetchall()]

    # Build Facility x Medicine inventory matrix (mirroring Section 4 realistic example)
    fc_lookup = {(f["facility_id"], f["medicine_id"]): f for f in forecasts}
    matrix_rows = []
    for med in medicines_list:
        cells = {}
        for fac in facilities_list:
            cell = fc_lookup[(fac["id"], med["id"])]
            cells[fac["id"]] = {
                "facility_short": fac["short_code"],
                "stock": cell["current_stock"],
                "days_to_stockout": cell["days_to_stockout"],
                "daily_demand": cell["predicted_daily_demand"],
                "risk_level": cell["risk_level"],
            }
        matrix_rows.append(
            {
                "medicine_id": med["id"],
                "medicine_name": med["name"],
                "unit": med["unit"],
                "criticality": med["criticality"],
                "cold_chain_required": bool(med["cold_chain_required"]),
                "cells": cells,
            }
        )

    critical_count = sum(1 for f in forecasts if f["risk_level"] == "CRITICAL")
    high_count = sum(1 for f in forecasts if f["risk_level"] == "HIGH")
    wastage_value = round(sum(a["wastage_value"] for a in expiry_alerts), 2)
    wastage_units = round(sum(a["projected_wasted_units"] for a in expiry_alerts), 1)
    active_transfers = [t for t in transfers if t["status"] in ("PENDING_APPROVAL", "APPROVED", "IN_TRANSIT", "SIMULATED")]
    saved_value = round(
        sum(t["wastage_prevented_units"] * t.get("unit_cost", 0) for t in active_transfers),
        2,
    )
    procurement_total = round(
        sum(p["estimated_cost"] for p in procurement if p["status"] in ("RECOMMENDED", "APPROVED")),
        2,
    )

    total_pairs = max(1, len(forecasts))
    healthy_pairs = sum(1 for f in forecasts if f["risk_level"] in ("HEALTHY", "SURPLUS"))
    mitigated_pairs = len({(t["to_facility_id"], t["medicine_id"]) for t in active_transfers})
    resilience_score = round(min(99.0, ((healthy_pairs + 0.65 * mitigated_pairs) / total_pairs) * 100.0), 1)

    return {
        "generated_at": today.isoformat(),
        "kpis": {
            "critical_stockouts": critical_count,
            "high_risk_stockouts": high_count,
            "at_risk_total": critical_count + high_count,
            "expiry_wastage_units": wastage_units,
            "expiry_wastage_value": wastage_value,
            "active_transfer_proposals": len(active_transfers),
            "potential_savings_value": saved_value,
            "recommended_procurement_value": procurement_total,
            "network_resilience_score": resilience_score,
        },
        "facilities": facilities_list,
        "medicines": medicines_list,
        "routes": routes_list,
        "matrix": matrix_rows,
        "forecasts": forecasts,
        "expiry_alerts": expiry_alerts,
        "transfers": transfers,
        "blocked_routes": redist["blocked_routes"],
        "procurement": procurement,
        "insights": insights,
    }


def get_dashboard_snapshot(db_path: Path = DB_PATH) -> Dict[str, Any]:
    with get_connection(db_path) as conn:
        return compute_snapshot(conn, sync_db=True)


def run_what_if_simulation(
    facility_id: str,
    medicine_id: str,
    demand_multiplier: float,
    stock_override: Optional[float],
    db_path: Path = DB_PATH,
) -> Dict[str, Any]:
    overrides = {
        f"{facility_id}:{medicine_id}": {
            "demand_multiplier": demand_multiplier,
            **({"stock_override": stock_override} if stock_override is not None else {}),
        }
    }
    with get_connection(db_path) as conn:
        return compute_snapshot(conn, overrides=overrides, sync_db=False)


def upsert_inventory_batch(
    facility_id: str,
    medicine_id: str,
    batch_code: str,
    quantity: float,
    expiry_date: str,
    db_path: Path = DB_PATH,
) -> Dict[str, Any]:
    with get_connection(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM inventory_batches WHERE facility_id = ? AND medicine_id = ? AND batch_code = ?",
            (facility_id, medicine_id, batch_code),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE inventory_batches SET quantity = ?, expiry_date = ? WHERE id = ?",
                (quantity, expiry_date, existing["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO inventory_batches (facility_id, medicine_id, batch_code, quantity, expiry_date, received_date)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (facility_id, medicine_id, batch_code, quantity, expiry_date, date.today().isoformat()),
            )
        return compute_snapshot(conn, sync_db=True)


def import_csv_inventory(csv_text: str, db_path: Path = DB_PATH) -> Dict[str, Any]:
    """Import inventory batches from CSV (columns: facility_id,medicine_id,batch_code,quantity,expiry_date)."""
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    required = {"facility_id", "medicine_id", "batch_code", "quantity", "expiry_date"}
    if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
        raise ValueError(f"CSV must contain headers: {', '.join(sorted(required))}")

    imported = 0
    with get_connection(db_path) as conn:
        for row in reader:
            qty = float(row["quantity"])
            if qty < 0:
                raise ValueError("Quantity cannot be negative.")
            # Validate expiry ISO format
            date.fromisoformat(row["expiry_date"].strip())
            existing = conn.execute(
                "SELECT id FROM inventory_batches WHERE facility_id = ? AND medicine_id = ? AND batch_code = ?",
                (row["facility_id"].strip(), row["medicine_id"].strip(), row["batch_code"].strip()),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE inventory_batches SET quantity = ?, expiry_date = ? WHERE id = ?",
                    (qty, row["expiry_date"].strip(), existing["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO inventory_batches (facility_id, medicine_id, batch_code, quantity, expiry_date, received_date)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["facility_id"].strip(),
                        row["medicine_id"].strip(),
                        row["batch_code"].strip(),
                        qty,
                        row["expiry_date"].strip(),
                        date.today().isoformat(),
                    ),
                )
            imported += 1
        snapshot = compute_snapshot(conn, sync_db=True)
        snapshot["imported_count"] = imported
        return snapshot


def handle_transfer_action(
    proposal_id: str,
    action: str,
    reviewer: str,
    note: Optional[str] = None,
    db_path: Path = DB_PATH,
) -> Dict[str, Any]:
    with get_connection(db_path) as conn:
        updated = apply_transfer_action(conn, proposal_id, action, reviewer, note)
        snapshot = compute_snapshot(conn, sync_db=True)
        return {"updated_transfer": updated, "snapshot": snapshot}


def handle_procurement_action(
    order_id: str,
    action: str,
    reviewer: str,
    db_path: Path = DB_PATH,
) -> Dict[str, Any]:
    with get_connection(db_path) as conn:
        updated = apply_procurement_action(conn, order_id, action, reviewer)
        snapshot = compute_snapshot(conn, sync_db=True)
        return {"updated_order": updated, "snapshot": snapshot}


def handle_copilot_query(
    question: str,
    facility_id: Optional[str] = None,
    medicine_id: Optional[str] = None,
    db_path: Path = DB_PATH,
) -> Dict[str, Any]:
    snapshot = get_dashboard_snapshot(db_path)
    return answer_supply_question(question, snapshot, facility_id=facility_id, medicine_id=medicine_id)


def reset_demo_data(db_path: Path = DB_PATH) -> Dict[str, Any]:
    seed_database(db_path=db_path, force=True)
    return get_dashboard_snapshot(db_path)
