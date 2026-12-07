"""AI Decision Intelligence Engine.

Synthesizes root-cause shortage explanations, counterfactual impact analyses,
and natural-language executive Q&A (with optional Gemini API enrichment and a
complete deterministic fallback engine).
"""

import json
from typing import Any, Dict, List, Optional

import httpx

from app.config import GEMINI_API_KEY, GEMINI_MODEL


def build_decision_insights(
    forecasts: List[Dict[str, Any]],
    expiry_alerts: List[Dict[str, Any]],
    transfers: List[Dict[str, Any]],
    procurement: List[Dict[str, Any]],
    blocked_routes: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Generate structured Explainable AI (XAI) briefs for top supply-chain risks."""
    insights: List[Dict[str, Any]] = []

    transfers_by_target: Dict[tuple, List[Dict[str, Any]]] = {}
    for tp in transfers:
        if tp["status"] in ("PENDING_APPROVAL", "APPROVED", "IN_TRANSIT"):
            transfers_by_target.setdefault((tp["to_facility_id"], tp["medicine_id"]), []).append(tp)

    po_by_target: Dict[tuple, Dict[str, Any]] = {}
    for po in procurement:
        if po["status"] in ("RECOMMENDED", "APPROVED"):
            po_by_target[(po["facility_id"], po["medicine_id"])] = po

    blocked_by_target: Dict[tuple, List[str]] = {}
    for b in blocked_routes:
        blocked_by_target.setdefault((b["to_facility_id"], b["medicine_id"]), []).append(b["reason"])

    at_risk = [f for f in forecasts if f["risk_level"] in ("CRITICAL", "HIGH")]
    at_risk.sort(key=lambda x: x["days_to_stockout"])

    for fc in at_risk:
        key = (fc["facility_id"], fc["medicine_id"])
        matching_transfers = transfers_by_target.get(key, [])
        matching_po = po_by_target.get(key)
        blocked = blocked_by_target.get(key, [])

        # Root cause diagnosis
        causes = []
        if fc["current_stock"] <= fc["predicted_daily_demand"] * 6:
            causes.append(
                f"On-hand usable inventory is critically low ({fc['current_stock']:.0f} {fc['unit']})"
            )
        if fc["trend_pct"] > 5:
            causes.append(f"consumption velocity surged +{fc['trend_pct']:.1f}% vs early baseline")
        if fc["days_to_stockout"] < fc["supplier_lead_time_days"]:
            causes.append(
                f"predicted stockout ({fc['days_to_stockout']:.1f}d) occurs before standard supplier lead time ({fc['supplier_lead_time_days']}d)"
            )
        if blocked:
            causes.append(blocked[0].rstrip("."))
        if not causes:
            causes.append(
                f"steady consumption ({fc['predicted_daily_demand']:.2f} {fc['unit']}/day) will deplete stock in {fc['days_to_stockout']:.1f} days"
            )

        why_text = "; ".join(causes) + "."
        why_text = why_text[0].upper() + why_text[1:]

        # Recommended mitigation & counterfactual impact
        incoming_units = sum(t["quantity"] for t in matching_transfers)
        waste_avoided = sum(t["wastage_prevented_units"] for t in matching_transfers)
        after_days = round((fc["current_stock"] + incoming_units) / max(0.1, fc["predicted_daily_demand"]), 1)

        if matching_transfers:
            top_t = matching_transfers[0]
            action_summary = (
                f"Approve Transfer {top_t['id']} ({top_t['quantity']:.0f} {fc['unit']} from {top_t['from_short']} "
                f"in {top_t['transit_hours']}h)"
            )
            if matching_po:
                action_summary += f" + schedule PO {matching_po['id']} ({matching_po['recommended_qty']} {fc['unit']})"
            impact_text = (
                f"Extends {fc['facility_short']} stock runway from {fc['days_to_stockout']:.1f}d to {after_days:.1f}d"
                + (
                    f" and prevents {waste_avoided:.0f} {fc['unit']} of expiry waste at donor facility."
                    if waste_avoided > 0
                    else "."
                )
            )
        elif matching_po:
            action_summary = (
                f"Expedite Procurement {matching_po['id']} ({matching_po['recommended_qty']} {fc['unit']}, "
                f"${matching_po['estimated_cost']:,.2f})"
            )
            impact_text = (
                f"No compliant inter-facility transfer available; expedited order restores ~"
                f"{matching_po['recommended_qty'] / max(0.1, fc['predicted_daily_demand']):.0f}d buffer."
            )
        else:
            action_summary = "Monitor daily consumption and verify buffer thresholds."
            impact_text = "Coverage within manageable horizon."

        insights.append(
            {
                "id": f"INSIGHT-{fc['facility_id']}-{fc['medicine_id']}",
                "severity": fc["risk_level"],
                "facility_id": fc["facility_id"],
                "facility_short": fc["facility_short"],
                "medicine_id": fc["medicine_id"],
                "medicine_name": fc["medicine_name"],
                "days_to_stockout": fc["days_to_stockout"],
                "after_mitigation_days": after_days if matching_transfers else fc["days_to_stockout"],
                "why_happening": why_text,
                "affected_facilities": sorted(
                    list({fc["facility_short"], *[t["from_short"] for t in matching_transfers]})
                ),
                "recommended_action": action_summary,
                "expected_impact": impact_text,
                "wastage_avoided_units": waste_avoided,
            }
        )

    # Also add pure expiry-risk insights where wastage exists without a matched transfer
    matched_batches = {(t["from_facility_id"], t["medicine_id"], t["batch_code"]) for t in transfers if t["status"] != "REJECTED"}
    for alert in expiry_alerts:
        if alert["projected_wasted_units"] >= 2 and (alert["facility_id"], alert["medicine_id"], alert["batch_code"]) not in matched_batches:
            insights.append(
                {
                    "id": f"INSIGHT-EXP-{alert['facility_id']}-{alert['batch_code']}",
                    "severity": "AT_RISK",
                    "facility_id": alert["facility_id"],
                    "facility_short": alert["facility_short"],
                    "medicine_id": alert["medicine_id"],
                    "medicine_name": alert["medicine_name"],
                    "days_to_stockout": None,
                    "after_mitigation_days": None,
                    "why_happening": (
                        f"Batch {alert['batch_code']} ({alert['batch_quantity']:.0f} {alert['unit']}) expires in "
                        f"{alert['days_until_expiry']}d; {alert['facility_short']} only consumes "
                        f"{alert['predicted_daily_demand']:.2f}/day."
                    ),
                    "affected_facilities": [alert["facility_short"]],
                    "recommended_action": f"Enforce FEFO priority dispensing or initiate supplier credit return for ~{alert['projected_wasted_units']:.0f} {alert['unit']}.",
                    "expected_impact": f"Recovers up to ${alert['wastage_value']:,.2f} in avoidable expiry loss.",
                    "wastage_avoided_units": alert["projected_wasted_units"],
                }
            )

    return insights


def answer_supply_question(
    question: str,
    snapshot: Dict[str, Any],
    facility_id: Optional[str] = None,
    medicine_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Answer user supply-chain questions using Gemini API if configured, else deterministic AI."""
    # Filter context if focused on specific facility or medicine
    forecasts = snapshot["forecasts"]
    if facility_id:
        forecasts = [f for f in forecasts if f["facility_id"] == facility_id]
    if medicine_id:
        forecasts = [f for f in forecasts if f["medicine_id"] == medicine_id]

    compact_context = {
        "kpis": snapshot["kpis"],
        "at_risk_items": [
            {
                "facility": f["facility_short"],
                "medicine": f["medicine_name"],
                "stock": f["current_stock"],
                "daily_demand": f["predicted_daily_demand"],
                "trend_pct": f["trend_pct"],
                "days_to_stockout": f["days_to_stockout"],
                "risk": f["risk_level"],
            }
            for f in forecasts
            if f["risk_level"] in ("CRITICAL", "HIGH", "SURPLUS")
        ][:12],
        "expiry_alerts": snapshot["expiry_alerts"][:6],
        "top_transfers": [
            {
                "id": t["id"],
                "from": t["from_short"],
                "to": t["to_short"],
                "medicine": t["medicine_name"],
                "qty": t["quantity"],
                "status": t["status"],
                "waste_saved": t["wastage_prevented_units"],
                "rationale": t["rationale"],
            }
            for t in snapshot["transfers"][:6]
        ],
        "procurement": [
            {
                "id": p["id"],
                "facility": p["facility_short"],
                "medicine": p["medicine_name"],
                "qty": p["recommended_qty"],
                "urgency": p["urgency"],
                "cost": p["estimated_cost"],
                "rationale": p["rationale"],
            }
            for p in snapshot["procurement"][:6]
        ],
        "decision_insights": snapshot["insights"][:6],
    }

    if GEMINI_API_KEY:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
            prompt = (
                "You are MediSync AI, a healthcare supply-chain intelligence advisor. "
                "Answer the user's question concisely using ONLY the live telemetry JSON below. "
                "Cite specific facility codes, medicine names, quantities, days-to-stockout, and transfer IDs.\n\n"
                f"TELEMETRY:\n{json.dumps(compact_context, indent=2)}\n\n"
                f"QUESTION: {question}"
            )
            resp = httpx.post(
                url,
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=12.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                return {"answer": text, "engine": f"Gemini ({GEMINI_MODEL})"}
        except Exception:
            pass

    # Deterministic analytical copilot fallback (always fast, accurate, zero-hallucination)
    q_lower = question.lower()
    lines: List[str] = []

    if any(k in q_lower for k in ("expir", "waste", "shelf", "fefo")):
        alerts = [a for a in snapshot["expiry_alerts"] if a["projected_wasted_units"] > 0]
        if alerts:
            lines.append(f"**Expiry Risk Summary:** {len(alerts)} batch(es) have projected wastage under current consumption:")
            for a in alerts[:4]:
                lines.append(
                    f"- **{a['facility_short']} — {a['medicine_name']}** (Batch `{a['batch_code']}`): "
                    f"{a['projected_wasted_units']:.0f} {a['unit']} projected to expire in {a['days_until_expiry']}d "
                    f"(${a['wastage_value']:,.2f} at risk). Action: {a['recommended_action']}."
                )
        else:
            lines.append("No batches currently show projected expiry wastage before consumption.")

    if any(k in q_lower for k in ("transfer", "redistrib", "move", "surplus", "share")):
        pending = [t for t in snapshot["transfers"] if t["status"] in ("PENDING_APPROVAL", "APPROVED")]
        if pending:
            lines.append(f"**Recommended Redistribution Proposals ({len(pending)} active):**")
            for t in pending[:4]:
                lines.append(
                    f"- **{t['id']}**: Move **{t['quantity']:.0f} {t['unit']}** of {t['medicine_name']} "
                    f"from **{t['from_short']} -> {t['to_short']}** ({t['transit_hours']}h, score {t['priority_score']}). "
                    f"{t['rationale']}"
                )
        else:
            lines.append("No pending redistribution proposals right now.")

    if any(k in q_lower for k in ("procure", "buy", "order", "purchase", "lead time", "cold")):
        pos = [p for p in snapshot["procurement"] if p["status"] in ("RECOMMENDED", "APPROVED")]
        if pos:
            lines.append(f"**Procurement Recommendations ({len(pos)} active):**")
            for p in pos[:4]:
                lines.append(
                    f"- **{p['id']}** ({p['urgency']}): Order **{p['recommended_qty']} {p['unit']}** of {p['medicine_name']} "
                    f"for **{p['facility_short']}** (${p['estimated_cost']:,.2f}, {p['lead_time_days']}d lead time). {p['rationale']}"
                )
        if snapshot.get("blocked_routes"):
            lines.append("**Route / Cold-Chain Constraints Detected:**")
            for b in snapshot["blocked_routes"][:3]:
                lines.append(f"- {b['reason']}")

    if not lines or any(k in q_lower for k in ("why", "shortage", "risk", "run out", "facility", "medicine", "summary", "status")):
        if not lines:
            lines.append("**Live Network Risk & Action Intelligence:**")
        for ins in snapshot["insights"][:4]:
            lines.append(
                f"- **[{ins['severity']}] {ins['facility_short']} — {ins['medicine_name']}**: "
                f"Why: {ins['why_happening']} Action: {ins['recommended_action']}. Impact: {ins['expected_impact']}"
            )

    return {
        "answer": "\n".join(lines),
        "engine": "MediSync Deterministic Decision Engine",
    }
