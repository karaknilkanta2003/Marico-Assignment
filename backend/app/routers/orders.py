"""Orders, the mock distributor OMS intake, and everything else a call records."""
from __future__ import annotations

import json
import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .. import outputs
from ..db import get_connection
from ..order_state import get_saved_order

router = APIRouter(tags=["orders"])

PRICE_TOLERANCE_INR = 0.01


def _query(sql: str, args: list | None = None) -> list[dict]:
    c = get_connection()
    try:
        return [dict(r) for r in c.execute(sql, args or []).fetchall()]
    finally:
        c.close()


def _filtered(table: str, order_by: str, **filters) -> list[dict]:
    where = [f"{k} = ?" for k, v in filters.items() if v]
    args = [v.upper() if k in {"retailer_id", "status"} else v for k, v in filters.items() if v]
    sql = f"SELECT * FROM {table}" + (" WHERE " + " AND ".join(where) if where else "") + f" ORDER BY {order_by}"
    return _query(sql, args)


# --- orders -------------------------------------------------------------------------------
@router.get("/orders")
def list_orders(retailer_id: str | None = None) -> list[dict]:
    where, args = "", []
    if retailer_id:
        where, args = "WHERE o.retailer_id = ?", [retailer_id.upper()]
    return _query(f"""SELECT o.*, r.retailer_name, COUNT(i.id) AS item_count, SUM(i.quantity_units) AS total_units
                      FROM orders o
                      JOIN retailers r ON r.retailer_id = o.retailer_id
                      LEFT JOIN order_items i ON i.order_id = o.order_id
                      {where}
                      GROUP BY o.order_id ORDER BY o.confirmed_at DESC, o.order_id""", args)


@router.get("/orders/{order_id}")
def get_order(order_id: str) -> dict:
    """The saved order plus the JSON record handed to the distributor (if the file exists)."""
    saved = get_saved_order(order_id)
    if saved is None:
        raise HTTPException(404, f"Unknown order {order_id}")
    return {**saved, "record": outputs.read_json("orders", order_id)}


class IntakeItem(BaseModel):
    model_config = ConfigDict(extra="allow")
    sku_id: str
    quantity_units: int = Field(gt=0)
    unit_price_inr: float | None = None


class OrderIntake(BaseModel):
    """The order JSON as the agent wrote it (outputs/orders/ORD-....json). Extra fields are allowed."""
    model_config = ConfigDict(extra="allow")
    order_id: str
    distributor_id: str | None = None
    items: list[IntakeItem]
    total_value_inr: float | None = None


@router.post("/orders")
def oms_intake(payload: OrderIntake) -> dict:
    """Mock distributor OMS: accept an order record only if it matches what was confirmed on the call
    (same order, items, quantities, billing prices and total) and is still within distributor stock."""
    issues: list[str] = []
    saved = get_saved_order(payload.order_id)
    if saved is None:
        issues.append(f"Order {payload.order_id} was never confirmed on a call.")
    else:
        if saved["confirmation_status"] != "CONFIRMED":
            issues.append(f"Order status is {saved['confirmation_status']}, not CONFIRMED.")
        if payload.distributor_id and payload.distributor_id.upper() != saved["distributor_id"]:
            issues.append(f"Distributor {payload.distributor_id} does not match {saved['distributor_id']}.")
        sent = {i.sku_id.upper(): i for i in payload.items}
        kept = {i["sku_id"]: i for i in saved["items"]}
        for sku in sorted(set(sent) | set(kept)):
            if sku not in kept:
                issues.append(f"{sku} was not in the confirmed order.")
            elif sku not in sent:
                issues.append(f"{sku} is missing from the payload.")
            else:
                if sent[sku].quantity_units != kept[sku]["quantity_units"]:
                    issues.append(f"{sku}: quantity {sent[sku].quantity_units} != confirmed "
                                  f"{kept[sku]['quantity_units']}.")
                if sent[sku].unit_price_inr is not None and \
                        abs(sent[sku].unit_price_inr - kept[sku]["unit_price_inr"]) > PRICE_TOLERANCE_INR:
                    issues.append(f"{sku}: price {sent[sku].unit_price_inr} != billing price "
                                  f"{kept[sku]['unit_price_inr']}.")
        if payload.total_value_inr is not None and \
                abs(payload.total_value_inr - saved["total_value_inr"]) > PRICE_TOLERANCE_INR:
            issues.append(f"Total {payload.total_value_inr} != confirmed {saved['total_value_inr']}.")
        if not issues:
            c = get_connection()
            try:
                for sku, item in kept.items():
                    row = c.execute("SELECT available_stock_units FROM inventory WHERE distributor_id = ? "
                                    "AND sku_id = ?", [saved["distributor_id"], sku]).fetchone()
                    available = row["available_stock_units"] if row else 0
                    if item["quantity_units"] > available:
                        issues.append(f"{sku}: only {available} in stock at {saved['distributor_id']}.")
            finally:
                c.close()
    ack = {"ack_id": f"ACK-{uuid.uuid4().hex[:8].upper()}", "order_id": payload.order_id,
           "distributor_id": saved["distributor_id"] if saved else payload.distributor_id,
           "status": "REJECTED" if issues else "ACCEPTED", "issues": issues,
           "received_at": datetime.now().isoformat(timespec="seconds")}
    outputs.write_oms_ack(ack)
    return ack


# --- records from calls ---------------------------------------------------------------------
@router.get("/callbacks")
def list_callbacks(retailer_id: str | None = None, status: str | None = None) -> list[dict]:
    return _filtered("callbacks", "requested_time", retailer_id=retailer_id, status=status)


@router.get("/escalations")
def list_escalations(retailer_id: str | None = None, status: str | None = None) -> list[dict]:
    return _filtered("escalations", "created_at DESC", retailer_id=retailer_id, status=status)


@router.get("/complaints")
def list_complaints(retailer_id: str | None = None, status: str | None = None) -> list[dict]:
    return _filtered("complaints", "created_at DESC", retailer_id=retailer_id, status=status)


@router.get("/market-insights")
def list_market_insights(retailer_id: str | None = None) -> list[dict]:
    return _filtered("market_insights", "created_at DESC", retailer_id=retailer_id)


@router.get("/call-logs")
def list_call_logs(retailer_id: str | None = None) -> list[dict]:
    """Call summaries (no transcript). Use /call-logs/{call_id} for the full log."""
    where, args = "", []
    if retailer_id:
        where, args = "WHERE retailer_id = ?", [retailer_id.upper()]
    return _query(f"""SELECT call_id, retailer_id, started_at, ended_at, outcome, language,
                             cross_sell_offered, cross_sell_accepted
                      FROM call_logs {where} ORDER BY started_at DESC""", args)


@router.get("/call-logs/{call_id}")
def get_call_log(call_id: str) -> dict:
    full = outputs.read_json("call_logs", call_id)        # richest form: order, records, summary
    if full is not None:
        return full
    rows = _query("SELECT * FROM call_logs WHERE call_id = ?", [call_id])
    if not rows:
        raise HTTPException(404, f"Unknown call {call_id}")
    row = rows[0]
    row["transcript"] = json.loads(row["transcript"] or "[]")
    row["tool_events"] = json.loads(row["tool_events"] or "[]")
    return row
