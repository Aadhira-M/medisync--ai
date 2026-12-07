# MediSync AI — Medicine Supply Intelligence Platform

An AI-powered healthcare supply-chain platform that predicts medicine stockouts, identifies expiry risks via FEFO simulation, recommends constraint-aware inter-facility redistribution, plans intelligent procurement, and explains decisions in plain language.

## Core Capabilities

1. **Predictive Stockout Intelligence (`app/analytics/forecasting.py`)**: Blends `scikit-learn` Ridge regression (time trend + cyclical weekday features) with Exponentially Weighted Moving Average (EWMA) over historical consumption to project daily demand, 30-day depletion curves, and days-to-stockout.
2. **Medicine Expiry Intelligence (`app/analytics/expiry.py`)**: Runs First-Expired, First-Out (FEFO) batch depletion simulation to pinpoint exact units projected to expire before consumption.
3. **Smart Resource Redistribution (`app/analytics/redistribution.py`)**: Matches surplus / expiry-at-risk donors with stockout-risk recipients while enforcing donor safety stock, remaining shelf life after transit, route availability, cold-chain support, and trip capacity. Includes an Approve -> Dispatch -> Complete workflow that updates live batch inventory.
4. **Intelligent Procurement Planning (`app/analytics/procurement.py`)**: Computes Reorder Points (ROP), statistical safety stock, and Purchase Order recommendations net of active inter-facility transfers.
5. **AI Decision Intelligence & Copilot (`app/analytics/decision_ai.py`)**: Explains *why* shortages occur, *which* facilities are affected, and counterfactual before/after mitigation impacts (with optional `GEMINI_API_KEY` support and deterministic offline fallback).

## Quick Start

```powershell
python run.py --port 8090
```

Then open `http://127.0.0.1:8090` in your browser.

Optional Gemini AI enrichment:
```powershell
$env:GEMINI_API_KEY="your-api-key"
python run.py
```

## Run Tests

```powershell
python -m unittest discover -s tests -v
```
