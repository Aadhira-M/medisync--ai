"""Medicine Expiry Intelligence Engine.

Performs First-Expired, First-Out (FEFO) consumption simulation across all
inventory batches to quantify exact units projected to expire before usage
and recommend wastage-prevention actions.
"""

from datetime import date
from typing import Any, Dict, List
import sqlite3

from app.config import EXPIRY_AT_RISK_DAYS, EXPIRY_URGENT_DAYS, EXPIRY_WATCH_DAYS


def analyze_expiry_risks(
    conn: sqlite3.Connection,
    forecasts: List[Dict[str, Any]],
    reference_date: date | None = None,
) -> List[Dict[str, Any]]:
    """Simulate FEFO batch consumption and return batch-level expiry risk intelligence."""
    today = reference_date or date.today()
    forecast_map = {(f["facility_id"], f["medicine_id"]): f for f in forecasts}

    batches = conn.execute(
        """
        SELECT b.*, f.name AS facility_name, f.short_code AS facility_short,
               m.name AS medicine_name, m.unit, m.unit_cost, m.cold_chain_required
        FROM inventory_batches b
        JOIN facilities f ON f.id = b.facility_id
        JOIN medicines m ON m.id = b.medicine_id
        WHERE b.quantity > 0
        ORDER BY b.facility_id, b.medicine_id, b.expiry_date ASC
        """
    ).fetchall()

    # Group batches by (facility, medicine) for cumulative FEFO simulation
    grouped: Dict[tuple, List[Dict[str, Any]]] = {}
    for row in batches:
        key = (row["facility_id"], row["medicine_id"])
        grouped.setdefault(key, []).append(dict(row))

    alerts: List[Dict[str, Any]] = []
    for key, pair_batches in grouped.items():
        fc = forecast_map.get(key)
        daily_demand = fc["predicted_daily_demand"] if fc else 1.0

        # Track cumulative days of demand already absorbed by earlier-expiring batches
        cumulative_days_consumed = 0.0

        for batch in pair_batches:
            exp_date = date.fromisoformat(batch["expiry_date"])
            days_until_expiry = (exp_date - today).days
            qty = float(batch["quantity"])

            if days_until_expiry <= 0:
                projected_consumed = 0.0
                projected_wasted = qty
                urgency = "EXPIRED"
                action = "QUARANTINE_AND_DISPOSE"
                recommendation = (
                    f"Batch {batch['batch_code']} ({qty:.0f} {batch['unit']}) has expired. "
                    "Quarantine immediately and remove from active dispensing."
                )
            else:
                # Under FEFO, this batch starts being consumed after earlier batches run out
                available_dispensing_days = max(0.0, float(days_until_expiry) - cumulative_days_consumed)
                max_consumable_before_exp = available_dispensing_days * daily_demand
                projected_consumed = min(qty, max_consumable_before_exp)
                projected_wasted = max(0.0, qty - projected_consumed)

                # Advance cumulative days absorbed by what IS consumed from this batch
                if daily_demand > 0:
                    cumulative_days_consumed += projected_consumed / daily_demand

                if projected_wasted >= 1.0 and days_until_expiry <= EXPIRY_URGENT_DAYS:
                    urgency = "CRITICAL"
                elif projected_wasted >= 1.0 and days_until_expiry <= EXPIRY_AT_RISK_DAYS:
                    urgency = "AT_RISK"
                elif days_until_expiry <= EXPIRY_WATCH_DAYS:
                    urgency = "WATCH"
                else:
                    urgency = "SAFE"

                if projected_wasted >= 1.0:
                    action = "TRANSFER_SURPLUS"
                    recommendation = (
                        f"{projected_wasted:.0f} of {qty:.0f} {batch['unit']} in batch {batch['batch_code']} "
                        f"will expire in {days_until_expiry}d before {batch['facility_short']} can consume them "
                        f"(at {daily_demand:.2f}/day). Prioritize redistribution to high-demand facilities."
                    )
                elif days_until_expiry <= EXPIRY_AT_RISK_DAYS:
                    action = "PRIORITY_FEFO_DISPENSE"
                    recommendation = (
                        f"Batch {batch['batch_code']} expires in {days_until_expiry}d, but current demand "
                        f"({daily_demand:.2f}/day) will consume it in time under strict FEFO rotation."
                    )
                else:
                    action = "MONITOR"
                    recommendation = "Shelf life well within consumption horizon."

            if urgency in ("EXPIRED", "CRITICAL", "AT_RISK", "WATCH"):
                alerts.append(
                    {
                        "facility_id": batch["facility_id"],
                        "facility_name": batch["facility_name"],
                        "facility_short": batch["facility_short"],
                        "medicine_id": batch["medicine_id"],
                        "medicine_name": batch["medicine_name"],
                        "unit": batch["unit"],
                        "unit_cost": batch["unit_cost"],
                        "batch_code": batch["batch_code"],
                        "batch_quantity": round(qty, 2),
                        "expiry_date": batch["expiry_date"],
                        "days_until_expiry": days_until_expiry,
                        "predicted_daily_demand": round(daily_demand, 2),
                        "projected_consumed_before_expiry": round(projected_consumed, 1),
                        "projected_wasted_units": round(projected_wasted, 1),
                        "wastage_value": round(projected_wasted * batch["unit_cost"], 2),
                        "urgency": urgency,
                        "recommended_action": action,
                        "recommendation": recommendation,
                    }
                )

    urgency_rank = {"EXPIRED": 0, "CRITICAL": 1, "AT_RISK": 2, "WATCH": 3, "SAFE": 4}
    alerts.sort(key=lambda x: (urgency_rank.get(x["urgency"], 9), -x["projected_wasted_units"], x["days_until_expiry"]))
    return alerts
