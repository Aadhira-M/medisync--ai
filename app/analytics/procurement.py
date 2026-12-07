"""Intelligent Procurement Planning Engine.

Computes Reorder Points (ROP), statistical safety stock, and recommended
Purchase Order quantities net of current inventory AND planned/approved
inter-facility transfers.
"""

from datetime import date, datetime, timedelta, timezone
import math
from typing import Any, Dict, List, Tuple
import sqlite3

from app.config import SERVICE_LEVEL_Z


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def generate_procurement_plan(
    conn: sqlite3.Connection,
    forecasts: List[Dict[str, Any]],
    transfer_proposals: List[Dict[str, Any]],
    blocked_routes: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Evaluate procurement needs after accounting for viable redistribution transfers."""
    meds = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM medicines").fetchall()}
    now = _now_iso()

    # Net planned inbound/outbound from PENDING_APPROVAL, APPROVED, IN_TRANSIT transfers
    net_transfer_delta: Dict[Tuple[str, str], float] = {}
    for tp in transfer_proposals:
        if tp["status"] in ("PENDING_APPROVAL", "APPROVED", "IN_TRANSIT"):
            k_in = (tp["to_facility_id"], tp["medicine_id"])
            k_out = (tp["from_facility_id"], tp["medicine_id"])
            net_transfer_delta[k_in] = net_transfer_delta.get(k_in, 0.0) + tp["quantity"]
            net_transfer_delta[k_out] = net_transfer_delta.get(k_out, 0.0) - tp["quantity"]

    blocked_by_target: Dict[Tuple[str, str], List[str]] = {}
    for b in blocked_routes:
        blocked_by_target.setdefault((b["to_facility_id"], b["medicine_id"]), []).append(b["reason"])

    # Preserve APPROVED or RECEIVED procurement orders; refresh RECOMMENDED ones
    conn.execute("DELETE FROM procurement_orders WHERE status = 'RECOMMENDED'")
    existing_active = {
        (r["facility_id"], r["medicine_id"])
        for r in conn.execute(
            "SELECT facility_id, medicine_id FROM procurement_orders WHERE status IN ('APPROVED')"
        ).fetchall()
    }

    for fc in forecasts:
        fac_id = fc["facility_id"]
        med_id = fc["medicine_id"]
        if (fac_id, med_id) in existing_active:
            continue

        med = meds[med_id]
        lead_time = int(med["supplier_lead_time_days"])
        demand = max(0.1, float(fc["predicted_daily_demand"]))
        std = float(fc["demand_std"])

        safety_stock = SERVICE_LEVEL_Z * std * math.sqrt(lead_time)
        rop = demand * lead_time + safety_stock

        # Effective inventory position including recommended/approved transfers
        transfer_adj = net_transfer_delta.get((fac_id, med_id), 0.0)
        net_position = fc["current_stock"] + transfer_adj
        net_days_cover = net_position / demand

        # Trigger procurement if net position falls below ROP or cover < lead_time + safety_days
        trigger_threshold = max(rop, demand * (lead_time + med["safety_days"] * 0.6))
        if net_position < trigger_threshold or net_days_cover < (lead_time + 4):
            target_cover_days = lead_time + med["safety_days"] + 14
            raw_qty = max(0.0, target_cover_days * demand - net_position)
            order_qty = max(int(med["min_order_qty"]), int(math.ceil(raw_qty / 5.0) * 5))
            est_cost = round(order_qty * med["unit_cost"], 2)

            if fc["days_to_stockout"] <= lead_time and transfer_adj <= 0:
                urgency = "IMMEDIATE"
            elif net_days_cover <= lead_time + 5:
                urgency = "HIGH"
            else:
                urgency = "PLANNED"

            reasons = [
                f"Projected demand is {demand:.2f} {med['unit']}/day with a {lead_time}-day supplier lead time (ROP: {rop:.0f} {med['unit']}).",
                f"Current stock ({fc['current_stock']:.0f}) plus net network transfers ({transfer_adj:+.0f}) yields {net_days_cover:.1f}d cover.",
            ]
            if (fac_id, med_id) in blocked_by_target:
                reasons.append("Local transfer constraint: " + blocked_by_target[(fac_id, med_id)][0])

            po_id = f"PO-{med_id.replace('MED-', '')}-{fac_id.replace('FAC-', '')}"
            conn.execute(
                """
                INSERT INTO procurement_orders (
                    id, facility_id, medicine_id, recommended_qty, estimated_cost,
                    lead_time_days, urgency, status, rationale, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'RECOMMENDED', ?, ?, ?)
                """,
                (
                    po_id,
                    fac_id,
                    med_id,
                    order_qty,
                    est_cost,
                    lead_time,
                    urgency,
                    " ".join(reasons),
                    now,
                    now,
                ),
            )

    rows = conn.execute(
        """
        SELECT po.*, f.short_code AS facility_short, f.name AS facility_name,
               m.name AS medicine_name, m.unit, m.unit_cost
        FROM procurement_orders po
        JOIN facilities f ON f.id = po.facility_id
        JOIN medicines m ON m.id = po.medicine_id
        ORDER BY
            CASE po.status WHEN 'RECOMMENDED' THEN 0 WHEN 'APPROVED' THEN 1 WHEN 'RECEIVED' THEN 2 ELSE 3 END,
            CASE po.urgency WHEN 'IMMEDIATE' THEN 0 WHEN 'HIGH' THEN 1 ELSE 2 END,
            po.estimated_cost DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def apply_procurement_action(
    conn: sqlite3.Connection,
    order_id: str,
    action: str,
    reviewer: str,
) -> Dict[str, Any]:
    """Approve, dismiss, or mark a procurement order as received into stock."""
    row = conn.execute("SELECT * FROM procurement_orders WHERE id = ?", (order_id,)).fetchone()
    if not row:
        raise ValueError(f"Procurement order '{order_id}' not found.")

    po = dict(row)
    now = _now_iso()

    if action == "approve":
        if po["status"] != "RECOMMENDED":
            raise ValueError(f"Order '{order_id}' is already {po['status']}.")
        new_status = "APPROVED"
    elif action == "dismiss":
        new_status = "DISMISSED"
    elif action == "receive":
        if po["status"] not in ("RECOMMENDED", "APPROVED"):
            raise ValueError(f"Cannot receive order in status '{po['status']}'.")
        batch_code = f"PO-{order_id.replace('PO-', '')}-{date.today().strftime('%m%d')}"
        exp_date = (date.today() + timedelta(days=270)).isoformat()
        existing = conn.execute(
            "SELECT * FROM inventory_batches WHERE facility_id = ? AND medicine_id = ? AND batch_code = ?",
            (po["facility_id"], po["medicine_id"], batch_code),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE inventory_batches SET quantity = quantity + ? WHERE id = ?",
                (po["recommended_qty"], existing["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO inventory_batches (facility_id, medicine_id, batch_code, quantity, expiry_date, received_date)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (po["facility_id"], po["medicine_id"], batch_code, po["recommended_qty"], exp_date, date.today().isoformat()),
            )
        new_status = "RECEIVED"
    else:
        raise ValueError(f"Unsupported action '{action}'.")

    conn.execute(
        "UPDATE procurement_orders SET status = ?, reviewer = ?, updated_at = ? WHERE id = ?",
        (new_status, reviewer, now, order_id),
    )
    updated = conn.execute("SELECT * FROM procurement_orders WHERE id = ?", (order_id,)).fetchone()
    return dict(updated)
