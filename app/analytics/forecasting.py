"""Predictive Stockout Intelligence Engine.

Uses Ridge regression (time trend + cyclical weekday features) blended with
exponentially weighted moving average (EWMA) to forecast daily medicine demand
and simulate exact stockout trajectories.
"""

from datetime import date, timedelta
import math
from typing import Any, Dict, List
import sqlite3

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge

from app.config import (
    STOCKOUT_CRITICAL_DAYS,
    STOCKOUT_HIGH_DAYS,
    STOCKOUT_MODERATE_DAYS,
)


def _classify_risk(days_to_stockout: float, safety_days: int) -> str:
    if days_to_stockout <= STOCKOUT_CRITICAL_DAYS:
        return "CRITICAL"
    if days_to_stockout <= STOCKOUT_HIGH_DAYS:
        return "HIGH"
    if days_to_stockout <= max(STOCKOUT_MODERATE_DAYS, safety_days + 5):
        return "MODERATE"
    if days_to_stockout >= 35:
        return "SURPLUS"
    return "HEALTHY"


def forecast_pair(
    history_rows: List[sqlite3.Row],
    usable_stock: float,
    safety_days: int,
    reference_date: date | None = None,
    demand_multiplier: float = 1.0,
    horizon_days: int = 30,
) -> Dict[str, Any]:
    """Compute ML demand forecast and depletion curve for a single facility-medicine pair."""
    today = reference_date or date.today()

    if not history_rows:
        daily_demand = 1.0 * demand_multiplier
        days_to_stockout = round(usable_stock / daily_demand, 1) if daily_demand > 0 else 999.0
        return {
            "predicted_daily_demand": round(daily_demand, 2),
            "baseline_daily_demand": round(daily_demand, 2),
            "trend_pct": 0.0,
            "demand_std": 0.2,
            "days_to_stockout": days_to_stockout,
            "stockout_date": (today + timedelta(days=int(math.ceil(days_to_stockout)))).isoformat()
            if days_to_stockout < 365
            else None,
            "risk_level": _classify_risk(days_to_stockout, safety_days),
            "confidence": 0.5,
            "daily_forecast_series": [round(daily_demand, 2)] * horizon_days,
            "depletion_curve": [
                {
                    "day": d,
                    "date": (today + timedelta(days=d)).isoformat(),
                    "projected_stock": round(max(0.0, usable_stock - daily_demand * d), 2),
                }
                for d in range(0, horizon_days + 1)
            ],
        }

    df = pd.DataFrame([dict(r) for r in history_rows])
    df["date_dt"] = pd.to_datetime(df["date"])
    df = df.sort_values("date_dt").reset_index(drop=True)

    y = df["units_consumed"].to_numpy(dtype=float)
    n = len(y)
    t = np.arange(n, dtype=float)
    weekdays = df["date_dt"].dt.weekday.to_numpy(dtype=float)

    # Feature matrix: linear time trend + cyclical weekday encoding
    X = np.column_stack(
        [
            t,
            np.sin(2.0 * math.pi * weekdays / 7.0),
            np.cos(2.0 * math.pi * weekdays / 7.0),
        ]
    )

    model = Ridge(alpha=5.0)
    model.fit(X, y)

    # EWMA captures recent shifts smoothly
    ewma_val = float(df["units_consumed"].ewm(span=10, adjust=False).mean().iloc[-1])
    baseline_mean = float(np.mean(y[-30:])) if n >= 30 else float(np.mean(y))
    early_mean = float(np.mean(y[: max(1, n // 3)]))
    recent_mean = float(np.mean(y[-max(1, n // 3) :]))
    trend_pct = ((recent_mean - early_mean) / max(0.01, early_mean)) * 100.0

    # Residual volatility
    preds_in_sample = model.predict(X)
    residuals = y - preds_in_sample
    demand_std = float(np.std(residuals)) if n > 2 else float(np.std(y))
    demand_std = max(0.05, demand_std)

    # Predict next `horizon_days` daily demand (65% Ridge trend+seasonality, 35% EWMA)
    future_series: List[float] = []
    for d in range(1, horizon_days + 1):
        fut_date = today + timedelta(days=d)
        wd = float(fut_date.weekday())
        x_fut = np.array([[n - 1 + d, math.sin(2.0 * math.pi * wd / 7.0), math.cos(2.0 * math.pi * wd / 7.0)]])
        ridge_pred = float(model.predict(x_fut)[0])
        blended = max(0.1, (0.65 * ridge_pred + 0.35 * ewma_val) * demand_multiplier)
        future_series.append(round(blended, 3))

    avg_pred_7d = float(np.mean(future_series[:7]))

    # Simulate exact days-to-stockout using the daily forecast series (extending with steady mean beyond horizon)
    remaining = float(usable_stock)
    days_to_stockout = 0.0
    steady_tail = float(np.mean(future_series[-7:]))
    depletion_curve = [
        {
            "day": 0,
            "date": today.isoformat(),
            "projected_stock": round(remaining, 2),
        }
    ]

    if remaining <= 0:
        days_to_stockout = 0.0
    else:
        sim_rem = remaining
        found_zero = False
        for d in range(1, 366):
            day_demand = future_series[d - 1] if d <= horizon_days else steady_tail
            day_demand = max(0.05, day_demand)
            if sim_rem <= day_demand and not found_zero:
                days_to_stockout = (d - 1) + (sim_rem / day_demand)
                found_zero = True
                sim_rem = 0.0
            else:
                sim_rem = max(0.0, sim_rem - day_demand)

            if d <= horizon_days:
                depletion_curve.append(
                    {
                        "day": d,
                        "date": (today + timedelta(days=d)).isoformat(),
                        "projected_stock": round(sim_rem, 2),
                    }
                )
        if not found_zero:
            days_to_stockout = 365.0

    # Fill depletion_curve if horizon had 0 early? (already filled for d=1..horizon_days)
    days_to_stockout = round(days_to_stockout, 1)
    stockout_date = (
        (today + timedelta(days=int(math.ceil(days_to_stockout)))).isoformat()
        if days_to_stockout < 365.0
        else None
    )

    cv = demand_std / max(0.1, avg_pred_7d)
    confidence = round(max(0.55, min(0.97, 0.95 - 0.35 * cv)), 2)

    return {
        "predicted_daily_demand": round(avg_pred_7d, 2),
        "baseline_daily_demand": round(baseline_mean, 2),
        "trend_pct": round(trend_pct, 1),
        "demand_std": round(demand_std * demand_multiplier, 2),
        "days_to_stockout": days_to_stockout,
        "stockout_date": stockout_date,
        "risk_level": _classify_risk(days_to_stockout, safety_days),
        "confidence": confidence,
        "daily_forecast_series": [round(v, 2) for v in future_series],
        "depletion_curve": depletion_curve,
    }


def compute_network_forecasts(
    conn: sqlite3.Connection,
    reference_date: date | None = None,
    overrides: Dict[str, Dict[str, float]] | None = None,
) -> List[Dict[str, Any]]:
    """Compute stockout forecasts across all facility-medicine pairs."""
    today = reference_date or date.today()
    today_iso = today.isoformat()

    facilities = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM facilities ORDER BY id").fetchall()}
    medicines = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM medicines ORDER BY id").fetchall()}

    batches = conn.execute("SELECT * FROM inventory_batches ORDER BY expiry_date ASC").fetchall()
    batch_map: Dict[tuple, List[Dict[str, Any]]] = {}
    for b in batches:
        key = (b["facility_id"], b["medicine_id"])
        batch_map.setdefault(key, []).append(dict(b))

    history_all = conn.execute("SELECT * FROM consumption_history ORDER BY date ASC").fetchall()
    hist_map: Dict[tuple, List[sqlite3.Row]] = {}
    for h in history_all:
        key = (h["facility_id"], h["medicine_id"])
        hist_map.setdefault(key, []).append(h)

    results: List[Dict[str, Any]] = []
    for fac_id, fac in facilities.items():
        for med_id, med in medicines.items():
            pair_batches = batch_map.get((fac_id, med_id), [])
            usable_stock = sum(b["quantity"] for b in pair_batches if b["expiry_date"] >= today_iso and b["quantity"] > 0)
            expired_stock = sum(b["quantity"] for b in pair_batches if b["expiry_date"] < today_iso and b["quantity"] > 0)

            demand_mult = 1.0
            if overrides and f"{fac_id}:{med_id}" in overrides:
                ov = overrides[f"{fac_id}:{med_id}"]
                demand_mult = ov.get("demand_multiplier", 1.0)
                if "stock_override" in ov and ov["stock_override"] is not None:
                    usable_stock = float(ov["stock_override"])

            fc = forecast_pair(
                history_rows=hist_map.get((fac_id, med_id), []),
                usable_stock=usable_stock,
                safety_days=med["safety_days"],
                reference_date=today,
                demand_multiplier=demand_mult,
            )

            results.append(
                {
                    "facility_id": fac_id,
                    "facility_name": fac["name"],
                    "facility_short": fac["short_code"],
                    "medicine_id": med_id,
                    "medicine_name": med["name"],
                    "unit": med["unit"],
                    "unit_cost": med["unit_cost"],
                    "criticality": med["criticality"],
                    "cold_chain_required": bool(med["cold_chain_required"]),
                    "supplier_lead_time_days": med["supplier_lead_time_days"],
                    "safety_days": med["safety_days"],
                    "current_stock": round(usable_stock, 2),
                    "expired_stock": round(expired_stock, 2),
                    "batches": pair_batches,
                    **fc,
                }
            )

    return results
