"""Pydantic models for API validation and structured intelligence payloads."""

from typing import List, Optional
from pydantic import BaseModel, Field


class TransferActionRequest(BaseModel):
    action: str = Field(..., pattern="^(approve|reject|dispatch|complete)$")
    reviewer: str = Field(default="Chief Pharmacist", min_length=1, max_length=100)
    note: Optional[str] = None


class ProcurementActionRequest(BaseModel):
    action: str = Field(..., pattern="^(approve|dismiss|receive)$")
    reviewer: str = Field(default="Supply Chain Manager", min_length=1, max_length=100)


class BatchUpdateRequest(BaseModel):
    facility_id: str
    medicine_id: str
    batch_code: str
    quantity: float = Field(..., ge=0)
    expiry_date: str  # ISO YYYY-MM-DD


class SimulationRequest(BaseModel):
    facility_id: str
    medicine_id: str
    demand_multiplier: float = Field(default=1.0, ge=0.1, le=5.0)
    stock_override: Optional[float] = Field(default=None, ge=0)


class CopilotQueryRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=1000)
    facility_id: Optional[str] = None
    medicine_id: Optional[str] = None
