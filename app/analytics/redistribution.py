"""Smart Resource Redistribution Engine.

Matches facilities facing predicted stockouts with facilities holding surplus
or expiry-at-risk inventory while enforcing donor safety stock, batch shelf-life,
route availability, cold-chain compliance, and capacity constraints.
"""

from datetime import date, datetime, timezone
import math
from typing import Any, Dict, List, Tuple
import sqlite3

from app.config import (
    DONOR_MIN_SAFETY_DAYS,
    MIN_REMAINING_SHELF_LIFE_AFTER_TRANSIT_DAYS,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def generate_redistribution_plan(
    conn: sqlite3.Connection,
    forecasts: List[Dict[str, Any]],
    expiry_alerts: List[Dict[str, Any]],
    reference_date: date | None = None,
) -> Dict[str, Any]:
    """Compute optimal redistribution proposals and constraint diagnostics."""
    today = reference_date or date.today()
    routes = {
        (r["from_facility_id"], r["to_facility_id"]): dict(r)
        for r in conn.execute("SELECT * FROM transport_routes").fetchall()
    }
    expiry_waste_by_batch = {
        (a["facility_id"], a["medicine_id"], a["batch_code"]): a["projected_wasted_units"]
        for a in expiry_alerts
    }

    # Include active inbound/outbound transfers already approved or in transit
    active_transfers = conn.execute(
        "SELECT * FROM transfer_proposals WHERE status IN ('APPROVED', 'IN_TRANSIT')"
    ).fetchall()
    inbound_qty: Dict[Tuple[str, str], float] = {}
    outbound_qty: Dict[Tuple[str, str], float] = {}
    for t in active_transfers:
        inbound_qty[(t["to_facility_id"], t["medicine_id"])] = (
            inbound_qty.get((t["to_facility_id"], t["medicine_id"]), 0.0) + t["quantity"]
        )
        outbound_qty[(t["from_facility_id"], t["medicine_id"])] = (
            outbound_qty.get((t["from_facility_id"], t["medicine_id"]), 0.0) + t["quantity"]
        )

    # Group forecasts by medicine
    by_med: Dict[str, List[Dict[str, Any]]] = {}
    for fc in forecasts:
        by_med.setdefault(fc["medicine_id"], []).append(fc)

    candidates: List[Dict[str, Any]] = []
    blocked_diagnostics: List[Dict[str, Any]] = []

    for med_id, items in by_med.items():
        # Recipients: facilities whose effective cover (including approved inbound) is below target safety threshold
        recipients = []
        donors = []

        for item in items:
            fac_id = item["facility_id"]
            demand = max(0.1, item["predicted_daily_demand"])
            eff_stock = item["current_stock"] + inbound_qty.get((fac_id, med_id), 0.0) - outbound_qty.get((fac_id, med_id), 0.0)
            eff_days = eff_stock / demand
            target_cover_days = max(21.0, float(item["safety_days"] + item["supplier_lead_time_days"]))

            if eff_days < item["safety_days"] + 4 or item["risk_level"] in ("CRITICAL", "HIGH"):
                needed_units = max(0.0, target_cover_days * demand - eff_stock)
                if needed_units >= 2.0:
                    recipients.append(
                        {
                            "item": item,
                            "effective_days": eff_days,
                            "needed_units": round(needed_units, 1),
                        }
                    )

            # Check donor eligibility: either surplus beyond donor safety days OR batches with expiry waste
            donor_reserve = DONOR_MIN_SAFETY_DAYS * demand
            surplus_pool = max(0.0, eff_stock - donor_reserve)

            # Inspect batches (earliest expiry first — transfer at-risk batches first!)
            eligible_batches = []
            for b in item["batches"]:
                if b["quantity"] <= 0:
                    continue
                exp_d = date.fromisoformat(b["expiry_date"])
                days_rem = (exp_d - today).days
                if days_rem <= MIN_REMAINING_SHELF_LIFE_AFTER_TRANSIT_DAYS:
                    continue
                wasted = expiry_waste_by_batch.get((fac_id, med_id, b["batch_code"]), 0.0)
                if surplus_pool >= 3.0 or wasted >= 2.0:
                    # Can donate up to wasted units even if tight, or surplus_pool
                    donatable = max(min(b["quantity"], surplus_pool), min(b["quantity"], wasted))
                    if donatable >= 2.0:
                        eligible_batches.append(
                            {
                                **b,
                                "days_until_expiry": days_rem,
                                "projected_waste": wasted,
                                "donatable_qty": donatable,
                            }
                        )

            if eligible_batches:
                donors.append(
                    {
                        "item": item,
                        "surplus_pool": surplus_pool,
                        "batches": eligible_batches,
                    }
                )

        # Sort recipients by urgency (lowest effective_days first)
        recipients.sort(key=lambda r: r["effective_days"])

        for rec in recipients:
            rec_item = rec["item"]
            rec_fac = rec_item["facility_id"]
            rec_demand = max(0.1, rec_item["predicted_daily_demand"])
            remaining_need = rec["needed_units"]

            # Score all valid donor batches for this recipient
            scored_options = []
            for don in donors:
                don_item = don["item"]
                don_fac = don_item["facility_id"]
                if don_fac == rec_fac:
                    continue

                route = routes.get((don_fac, rec_fac))
                if not route:
                    blocked_diagnostics.append(
                        {
                            "medicine_id": med_id,
                            "medicine_name": rec_item["medicine_name"],
                            "from_facility_id": don_fac,
                            "to_facility_id": rec_fac,
                            "reason": "No transport route defined between facilities.",
                        }
                    )
                    continue

                if rec_item["cold_chain_required"] and not route["cold_chain_supported"]:
                    blocked_diagnostics.append(
                        {
                            "medicine_id": med_id,
                            "medicine_name": rec_item["medicine_name"],
                            "from_facility_id": don_fac,
                            "to_facility_id": rec_fac,
                            "reason": (
                                f"Route {don_fac} -> {rec_fac} lacks validated cold-chain transport "
                                f"required for {rec_item['medicine_name']}."
                            ),
                        }
                    )
                    continue

                transit_days = route["transit_hours"] / 24.0
                for b in don["batches"]:
                    if b["donatable_qty"] < 2.0:
                        continue
                    shelf_after_transit = b["days_until_expiry"] - transit_days
                    if shelf_after_transit < MIN_REMAINING_SHELF_LIFE_AFTER_TRANSIT_DAYS:
                        continue

                    # Cap transfer so recipient can actually consume the batch before it expires
                    max_consumable_by_rec = max(0.0, shelf_after_transit * rec_demand * 0.9)
                    transfer_qty = min(
                        remaining_need,
                        b["donatable_qty"],
                        route["max_units_per_trip"],
                        max_consumable_by_rec,
                    )
                    transfer_qty = float(math.floor(transfer_qty))
                    if transfer_qty < 2:
                        continue

                    waste_saved = min(transfer_qty, b["projected_waste"])
                    days_gained = transfer_qty / rec_demand
                    crit_weight = 1.4 if rec_item["criticality"] == "CRITICAL" else (1.15 if rec_item["criticality"] == "HIGH" else 1.0)
                    urgency_bonus = max(0.0, (12.0 - rec["effective_days"]) * 4.5)
                    waste_bonus = waste_saved * 2.5
                    cost_penalty = route["transport_cost"] * 0.15 + route["transit_hours"] * 1.5
                    score = round(min(99.5, max(10.0, (days_gained * 2.2 + urgency_bonus + waste_bonus) * crit_weight - cost_penalty)), 1)

                    scored_options.append(
                        {
                            "don": don,
                            "batch": b,
                            "route": route,
                            "qty": transfer_qty,
                            "waste_saved": round(waste_saved, 1),
                            "days_gained": round(days_gained, 1),
                            "score": score,
                        }
                    )

            scored_options.sort(key=lambda o: -o["score"])
            for opt in scored_options:
                if remaining_need < 2:
                    break
                b = opt["batch"]
                don = opt["don"]
                don_item = don["item"]
                route = opt["route"]
                qty = min(opt["qty"], float(math.floor(remaining_need)), float(math.floor(b["donatable_qty"])))
                if qty < 2:
                    continue

                waste_saved = round(min(qty, b["projected_waste"]), 1)
                days_gained = round(qty / rec_demand, 1)
                new_rec_days = round(rec["effective_days"] + days_gained, 1)

                rationale = (
                    f"{rec_item['facility_short']} faces stockout in {rec_item['days_to_stockout']:.1f}d "
                    f"(demand {rec_demand:.2f} {rec_item['unit']}/day). "
                    f"{don_item['facility_short']} holds {don_item['current_stock']:.0f} {rec_item['unit']} "
                    f"including batch {b['batch_code']} expiring in {b['days_until_expiry']}d. "
                    f"Transferring {qty:.0f} {rec_item['unit']} extends {rec_item['facility_short']} cover to "
                    f"{new_rec_days:.1f}d"
                )
                if waste_saved > 0:
                    rationale += (
                        f" and prevents {waste_saved:.0f} {rec_item['unit']} of expiry wastage "
                        f"(${waste_saved * rec_item['unit_cost']:,.2f} saved)."
                    )
                else:
                    rationale += "."

                candidates.append(
                    {
                        "from_facility_id": don_item["facility_id"],
                        "to_facility_id": rec_fac,
                        "medicine_id": med_id,
                        "batch_code": b["batch_code"],
                        "quantity": qty,
                        "priority_score": opt["score"],
                        "expiry_date": b["expiry_date"],
                        "transit_hours": route["transit_hours"],
                        "distance_km": route["distance_km"],
                        "estimated_cost": route["transport_cost"],
                        "wastage_prevented_units": waste_saved,
                        "days_gained": days_gained,
                        "rationale": rationale,
                    }
                )

                remaining_need -= qty
                b["donatable_qty"] -= qty
                b["projected_waste"] = max(0.0, b["projected_waste"] - waste_saved)

    return {
        "recommended": candidates,
        "blocked_routes": blocked_diagnostics,
    }


def sync_transfer_proposals(
    conn: sqlite3.Connection,
    recommended: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Sync fresh PENDING_APPROVAL proposals while preserving user-reviewed ones."""
    now = _now_iso()
    # Remove stale auto-generated pending proposals so recommendations always reflect current inventory
    conn.execute("DELETE FROM transfer_proposals WHERE status = 'PENDING_APPROVAL'")

    existing_active = conn.execute(
        "SELECT from_facility_id, to_facility_id, medicine_id, batch_code FROM transfer_proposals WHERE status IN ('APPROVED', 'IN_TRANSIT')"
    ).fetchall()
    active_keys = {
        (r["from_facility_id"], r["to_facility_id"], r["medicine_id"], r["batch_code"])
        for r in existing_active
    }

    for idx, rec in enumerate(recommended, start=1):
        key = (rec["from_facility_id"], rec["to_facility_id"], rec["medicine_id"], rec["batch_code"])
        if key in active_keys:
            continue
        prop_id = f"TRF-{rec['medicine_id'].replace('MED-', '')}-{rec['from_facility_id'].replace('FAC-', '')}{rec['to_facility_id'].replace('FAC-', '')}-{idx:02d}"
        conn.execute(
            """
            INSERT INTO transfer_proposals (
                id, from_facility_id, to_facility_id, medicine_id, batch_code, quantity,
                status, priority_score, expiry_date, transit_hours, distance_km,
                estimated_cost, wastage_prevented_units, rationale, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING_APPROVAL', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prop_id,
                rec["from_facility_id"],
                rec["to_facility_id"],
                rec["medicine_id"],
                rec["batch_code"],
                rec["quantity"],
                rec["priority_score"],
                rec["expiry_date"],
                rec["transit_hours"],
                rec["distance_km"],
                rec["estimated_cost"],
                rec["wastage_prevented_units"],
                rec["rationale"],
                now,
                now,
            ),
        )

    rows = conn.execute(
        """
        SELECT tp.*,
               ff.short_code AS from_short, ff.name AS from_name,
               tf.short_code AS to_short, tf.name AS to_name,
               m.name AS medicine_name, m.unit, m.unit_cost, m.cold_chain_required
        FROM transfer_proposals tp
        JOIN facilities ff ON ff.id = tp.from_facility_id
        JOIN facilities tf ON tf.id = tp.to_facility_id
        JOIN medicines m ON m.id = tp.medicine_id
        ORDER BY
            CASE tp.status
                WHEN 'PENDING_APPROVAL' THEN 0
                WHEN 'APPROVED' THEN 1
                WHEN 'IN_TRANSIT' THEN 2
                WHEN 'COMPLETED' THEN 3
                ELSE 4
            END,
            tp.priority_score DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def apply_transfer_action(
    conn: sqlite3.Connection,
    proposal_id: str,
    action: str,
    reviewer: str,
    note: str | None = None,
) -> Dict[str, Any]:
    """Advance transfer workflow and execute real batch movement upon completion."""
    row = conn.execute("SELECT * FROM transfer_proposals WHERE id = ?", (proposal_id,)).fetchone()
    if not row:
        raise ValueError(f"Transfer proposal '{proposal_id}' not found.")

    prop = dict(row)
    now = _now_iso()

    if action == "approve":
        if prop["status"] != "PENDING_APPROVAL":
            raise ValueError(f"Cannot approve transfer in status '{prop['status']}'.")
        new_status = "APPROVED"
    elif action == "reject":
        if prop["status"] not in ("PENDING_APPROVAL", "APPROVED"):
            raise ValueError(f"Cannot reject transfer in status '{prop['status']}'.")
        new_status = "REJECTED"
    elif action == "dispatch":
        if prop["status"] != "APPROVED":
            raise ValueError("Transfer must be APPROVED before dispatch.")
        new_status = "IN_TRANSIT"
    elif action == "complete":
        if prop["status"] not in ("APPROVED", "IN_TRANSIT"):
            raise ValueError("Transfer must be APPROVED or IN_TRANSIT before completion.")
        # Move real stock from donor batch to recipient batch
        donor_batch = conn.execute(
            """
            SELECT * FROM inventory_batches
            WHERE facility_id = ? AND medicine_id = ? AND batch_code = ?
            """,
            (prop["from_facility_id"], prop["medicine_id"], prop["batch_code"]),
        ).fetchone()
        if not donor_batch or donor_batch["quantity"] < prop["quantity"]:
            raise ValueError("Insufficient stock remaining in donor batch to complete transfer.")

        conn.execute(
            """
            UPDATE inventory_batches
            SET quantity = quantity - ?
            WHERE facility_id = ? AND medicine_id = ? AND batch_code = ?
            """,
            (prop["quantity"], prop["from_facility_id"], prop["medicine_id"], prop["batch_code"]),
        )

        rec_batch_code = f"{prop['batch_code']}-TR"
        existing_rec = conn.execute(
            """
            SELECT * FROM inventory_batches
            WHERE facility_id = ? AND medicine_id = ? AND batch_code = ?
            """,
            (prop["to_facility_id"], prop["medicine_id"], rec_batch_code),
        ).fetchone()
        if existing_rec:
            conn.execute(
                """
                UPDATE inventory_batches
                SET quantity = quantity + ?
                WHERE facility_id = ? AND medicine_id = ? AND batch_code = ?
                """,
                (prop["quantity"], prop["to_facility_id"], prop["medicine_id"], rec_batch_code),
            )
        else:
            conn.execute(
                """
                INSERT INTO inventory_batches (facility_id, medicine_id, batch_code, quantity, expiry_date, received_date)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    prop["to_facility_id"],
                    prop["medicine_id"],
                    rec_batch_code,
                    prop["quantity"],
                    prop["expiry_date"],
                    date.today().isoformat(),
                ),
            )
        new_status = "COMPLETED"
    else:
        raise ValueError(f"Unsupported action '{action}'.")

    conn.execute(
        """
        UPDATE transfer_proposals
        SET status = ?, reviewer = ?, review_note = ?, updated_at = ?
        WHERE id = ?
        """,
        (new_status, reviewer, note, now, proposal_id),
    )

    updated = conn.execute("SELECT * FROM transfer_proposals WHERE id = ?", (proposal_id,)).fetchone()
    return dict(updated)
