"""Agent tools: the functions Gemini can call during a call, and the call session that runs them.

Gemini runs the conversation; the backend owns the facts. One `CallSession` per call binds the
retailer, their mapped distributor and the order cart on the server, so the model can never place
an order for another retailer, quote a price it did not look up, or confirm without a read-back.

Every tool returns a JSON-able dict with `status` and a `message` written as guidance for the agent
(the agent says it to the retailer in their language). `CallSession.handle(name, args)` is the single
entry point used by the Gemini Live session, the text chat and the free mock agent.
"""
from __future__ import annotations

import inspect
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Callable, Iterator

from . import outputs
from . import repository as repo
from . import scoring
from .db import get_connection
from .order_state import CHANGED_SINCE_READ_BACK, NOT_READ_BACK, Order

# ---------------------------------------------------------------------------
# Function declarations (JSON Schema), registered with Gemini
# ---------------------------------------------------------------------------
_SOURCE_ENUM = ["REPLENISHMENT", "CROSS_SELL", "UPSELL", "RETAILER_REQUEST"]
OUTCOMES = ["ORDERED", "CALLBACK", "NOT_INTERESTED", "ESCALATED", "DO_NOT_CALL", "WRONG_PERSON", "NO_ORDER"]
ESCALATION_TYPES = ["HUMAN_REQUEST", "COMPLAINT", "COMMERCIAL_TERMS", "UNDERSTANDING_FAILURE", "ABUSIVE",
                    "LEGAL", "UNUSUAL_ORDER", "OTHER"]
MOODS = ["positive", "neutral", "busy", "annoyed", "complaining"]


def _fn(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {"name": name, "description": description,
            "parameters_json_schema": {"type": "object", "properties": properties or {},
                                       "required": required or []}}


_STR = {"type": "string"}

TOOL_DECLARATIONS: list[dict] = [
    _fn("confirm_identity",
        "Call right after the person answers and says whether this is the named shop. Must be called before "
        "discussing purchase history or taking an order. If it is not the right shop, apologise and end the call.",
        {"is_correct_retailer": {"type": "boolean", "description": "True if the person confirms this is the shop."},
         "speaker": {"type": "string", "description": "Who is speaking, e.g. owner, staff, unknown."}},
        ["is_correct_retailer"]),
    _fn("get_recommendations",
        "Products this retailer usually buys that are due for reorder and in stock, with suggested quantities "
        "and short reasons. Call once after identity is confirmed, before suggesting anything."),
    _fn("search_product",
        "Find catalogue SKUs from what the retailer said (brand, product, pack size, Hindi/English). Returns "
        "candidates; if `ambiguous`, ask the retailer the question in `message` before adding.",
        {"query": {"type": "string", "description": "Product as the retailer said it, e.g. 'Parachute 500 ml'."}},
        ["query"]),
    _fn("get_product_info", "Billing price, MRP, pack size and MOQ for one SKU.",
        {"sku_id": {"type": "string"}}, ["sku_id"]),
    _fn("check_stock",
        "Stock of one SKU at the retailer's distributor. If out of stock, returns in-stock alternatives.",
        {"sku_id": {"type": "string"}}, ["sku_id"]),
    _fn("add_to_order",
        "Add a product line. Pass the quantity exactly as the retailer said it (e.g. 12, 'ek darjan', "
        "'2 boxes'); the server converts or tells you what to ask. Never guess quantities.",
        {"sku_id": {"type": "string", "description": "SKU ID from search/recommendations (or the product name)."},
         "quantity": {"type": "string", "description": "Quantity as said, e.g. '10', 'pandrah', 'ek darjan'."},
         "unit": {"type": "string", "description": "Optional unit said: piece, dozen, litre, box..."},
         "source": {"type": "string", "enum": _SOURCE_ENUM,
                    "description": "REPLENISHMENT for recommended items, CROSS_SELL/UPSELL for accepted offers, "
                                   "RETAILER_REQUEST otherwise."}},
        ["sku_id", "quantity"]),
    _fn("update_order_item",
        "Change the quantity of a line already in the order (e.g. '15 kar do', '5 more', '2 kam').",
        {"sku_id": _STR, "quantity": {"type": "string"}, "unit": _STR}, ["sku_id", "quantity"]),
    _fn("remove_order_item", "Remove a line from the order.", {"sku_id": _STR}, ["sku_id"]),
    _fn("get_order_summary",
        "Full read-back of the order with total. Read it to the retailer and ask for an explicit yes. "
        "Required before confirm_order, and again after any change."),
    _fn("confirm_order",
        "Place the order after a fresh get_order_summary, spoken read-back, and explicit yes. "
        "If it returns next_tool, call that tool before speaking or trying confirmation again.",
        {"retailer_said_yes": {"type": "boolean", "description": "True only if the retailer explicitly agreed "
                                                                 "to the read-back just now."}},
        ["retailer_said_yes"]),
    _fn("get_cross_sell_offer",
        "One relevant extra product to suggest (cross-sell or bigger pack). Only after the core order is "
        "captured; at most 2 per call. Returns allowed=false when you should not offer.",
        {"retailer_mood": {"type": "string", "enum": MOODS}}),
    _fn("record_offer_response",
        "Record the retailer's answer to a cross-sell/upsell offer. If accepted, also add it with add_to_order.",
        {"sku_id": _STR, "accepted": {"type": "boolean"}}, ["sku_id", "accepted"]),
    _fn("schedule_callback",
        "Retailer is busy or asks to be called later. Records a callback; do not push an order.",
        {"preferred_time": {"type": "string", "description": "As said, e.g. 'after 5 PM', 'kal subah'."},
         "reason": _STR}, ["preferred_time"]),
    _fn("log_complaint",
        "Retailer reports a problem with a previous order (wrong quantity, damaged, late). Logs it and "
        "escalates to the sales team.",
        {"issue": {"type": "string", "description": "The problem in the retailer's words."},
         "order_ref": {"type": "string", "description": "Order/invoice reference or date if mentioned."}},
        ["issue"]),
    _fn("escalate_to_human",
        "Hand over to a human sales rep: retailer asks for a person, discount/credit/payment-terms requests, "
        "repeated misunderstanding, abuse or legal language. Never promise discounts yourself.",
        {"reason_type": {"type": "string", "enum": ESCALATION_TYPES}, "summary": _STR},
        ["reason_type", "summary"]),
    _fn("record_do_not_call", "Retailer asks not to be called again. Records the do-not-call request.",
        {"reason": _STR}),
    _fn("log_market_insight",
        "Note useful market information (competitor promotion, demand trend, new product request).",
        {"insight": _STR}, ["insight"]),
    _fn("note_unclear_input",
        "Call when you could not understand the product or quantity. After 3 in a row, escalate.",
        {"what": {"type": "string", "description": "What was unclear."}}),
    _fn("switch_language", "Record that the conversation language changed (mirror the retailer).",
        {"language": {"type": "string", "description": "e.g. Hindi, English, Tamil."}}, ["language"]),
    _fn("end_call", "End the call with its outcome after saying goodbye.",
        {"outcome": {"type": "string", "enum": OUTCOMES}, "summary": _STR}, ["outcome"]),
]
TOOL_NAMES = [d["name"] for d in TOOL_DECLARATIONS]

# Tools that reveal the retailer's data or change the order need a confirmed identity (scenario CS15).
_IDENTITY_REQUIRED = {"get_recommendations", "add_to_order", "update_order_item", "remove_order_item",
                      "get_order_summary", "confirm_order", "get_cross_sell_offer", "log_complaint"}

_ESCALATION_ACTIONS = {
    "HUMAN_REQUEST": "Tell the retailer a sales representative will call them back. Do not obstruct.",
    "COMPLAINT": "Apologise, say the team will resolve it, then ask if they still want to order today.",
    "COMMERCIAL_TERMS": "Say you cannot approve discounts or credit, the sales manager will call back. "
                        "Continue with the order only if the retailer wants to.",
    "UNDERSTANDING_FAILURE": "Apologise for the trouble and say a sales representative will call back.",
    "ABUSIVE": "Stay calm and polite, say a representative will follow up, and end the call.",
    "LEGAL": "Stop selling, apologise, say the sales manager will contact them, and end the call.",
    "UNUSUAL_ORDER": "Accept the order; it is flagged for review.",
    "OTHER": "Say the sales team will follow up.",
}
_ESCALATION_PRIORITY = {"LEGAL": "HIGH", "ABUSIVE": "HIGH", "HUMAN_REQUEST": "HIGH"}


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


# ---------------------------------------------------------------------------
# Callback time parsing ("after 5 PM", "kal subah", "shaam ko", "ek ghante baad")
# ---------------------------------------------------------------------------
_PART_OF_DAY = {"subah": 10, "morning": 10, "dopahar": 14, "afternoon": 14, "shaam": 18, "sham": 18,
                "evening": 18, "raat": 20, "night": 20}


def parse_callback_time(text: str | None, now: datetime, fallback: datetime | None = None) -> dict:
    """Best-effort interpretation of a spoken callback time. Returns {iso, interpreted, exact}."""
    t = (text or "").lower()
    day = now.date()
    day_given = False
    if re.search(r"\b(parso|day after tomorrow)\b", t):
        day, day_given = day + timedelta(days=2), True
    elif re.search(r"\b(kal|tomorrow)\b", t):
        day, day_given = day + timedelta(days=1), True

    m = re.search(r"\b(\d+|ek|do|aadha|half an?)\s*(ghante|ghanta|hour|hours|hr|minute|minutes|min|mins)\b", t)
    if m and re.search(r"\b(baad|after|later|in)\b", t) and not day_given:
        n = {"ek": 1, "do": 2, "aadha": 0.5}.get(m.group(1), None)
        n = 0.5 if m.group(1).startswith("half") else (n if n is not None else float(m.group(1)))
        delta = timedelta(hours=n) if m.group(2).startswith(("ghant", "hour", "hr")) else timedelta(minutes=n)
        at = now + delta
        return {"iso": at.isoformat(timespec="minutes"), "interpreted": f"in {m.group(0)}", "exact": True}

    hour = minute = None
    m = re.search(r"\b(\d{1,2})(?::|\.)?(\d{2})?\s*(am|pm|a\.m\.|p\.m\.|baje|bje|o'?clock)?", t)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        suffix = (m.group(3) or "").replace(".", "")
        evening = any(w in t for w in ("shaam", "sham", "evening", "raat", "night", "dopahar", "afternoon"))
        if suffix == "pm" and hour < 12:
            hour += 12
        elif suffix != "am" and (evening or 1 <= hour <= 7) and hour < 12:
            hour += 12                      # shop hours: "5 baje" means 5 PM
        if hour > 23 or minute > 59:
            hour = minute = None
    if hour is None:
        for word, h in _PART_OF_DAY.items():
            if re.search(rf"\b{word}\b", t):
                hour, minute = h, 0
                break
    if hour is None:
        at = fallback or (now + timedelta(hours=2))
        return {"iso": at.isoformat(timespec="minutes"), "interpreted": "no time given: next calling window",
                "exact": False}
    at = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)
    if at <= now and not day_given:
        at += timedelta(days=1)
    return {"iso": at.isoformat(timespec="minutes"), "interpreted": at.strftime("%a %d %b, %I:%M %p"),
            "exact": True}


# ---------------------------------------------------------------------------
# Call session
# ---------------------------------------------------------------------------
class CallSession:
    """Server-side state of one call: retailer, call plan, order cart and everything recorded."""

    def __init__(self, retailer_id: str, *, call_id: str | None = None, days_elapsed: int = 0,
                 db_path=None, conn: sqlite3.Connection | None = None,
                 clock: Callable[[], datetime] = datetime.now):
        self._db_path, self._conn, self._clock = db_path, conn, clock
        self.call_id = call_id or _new_id("CALL")
        with self._db() as c:
            self.plan = scoring.build_call_plan(retailer_id, days_elapsed=days_elapsed, now=clock(), conn=c)
            self.order = Order(retailer_id, call_id=self.call_id, conn=c if conn is not None else None,
                               db_path=db_path, clock=clock)
        self.retailer: dict = self.plan["retailer"]
        self.retailer_id: str = self.retailer["retailer_id"]
        self.distributor_id: str = self.retailer["distributor_id"]
        self.language: str = self.retailer.get("preferred_language") or "Hindi"
        self.order.language = self.language
        self.started_at = self._now()
        self.ended_at: str | None = None
        self.outcome: str | None = None
        self.summary: str | None = None
        self.identity_confirmed: bool | None = None
        self.recommendations_shared = False
        self.offers_made: list[str] = []
        self.offers_accepted: set[str] = set()
        self.declined_skus: set[str] = set()
        self.failed_turns = 0
        self.mood = "positive"
        self.languages_used: list[str] = [self.language]
        self.records: dict[str, list] = {"callbacks": [], "complaints": [], "escalations": [],
                                         "market_insights": [], "dnc_requests": []}
        self.transcript: list[dict] = []
        self.tool_events: list[dict] = []
        self._listeners: list[Callable[[dict], None]] = []
        self._finishing = False
        self.output_errors: list[str] = []
        self.order.on_change(lambda snap: self._emit({"type": "cart_update", "order": snap}))

    # --- infrastructure ---------------------------------------------------------------
    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        if self._conn is not None:
            yield self._conn
            return
        c = get_connection(self._db_path)
        try:
            yield c
        finally:
            c.close()

    def _now(self) -> str:
        return self._clock().isoformat(timespec="seconds")

    @property
    def can_call(self) -> bool:
        return bool(self.plan["can_call"])

    @property
    def ended(self) -> bool:
        return self.outcome is not None

    def on_event(self, listener: Callable[[dict], None]) -> None:
        """Receive transcript / tool_event / cart_update / call_end events (forwarded to the browser)."""
        self._listeners.append(listener)

    def _emit(self, event: dict) -> None:
        for fn in self._listeners:
            fn(event)

    def add_transcript(self, role: str, text: str) -> None:
        """role: 'agent' or 'retailer'."""
        if text and text.strip():
            line = {"at": self._now(), "role": role, "text": text.strip()}
            self.transcript.append(line)
            self._emit({"type": "transcript", **line, "final": True})

    # --- dispatch ---------------------------------------------------------------------
    def handle(self, name: str, args: dict | None = None) -> dict:
        """Run one tool call and return its result. Never raises: errors come back as status ERROR."""
        args = dict(args or {})
        fn = getattr(self, f"tool_{name}", None)
        if fn is None or name not in TOOL_NAMES:
            result = {"status": "UNKNOWN_TOOL", "ok": False, "message": f"No tool named {name!r}."}
        elif self.ended and name != "end_call":
            result = {"status": "CALL_ENDED", "ok": False, "message": "The call has already ended."}
        elif name in _IDENTITY_REQUIRED and self.identity_confirmed is not True:
            result = self._identity_block()
        else:
            params = inspect.signature(fn).parameters
            args = {k: v for k, v in args.items() if k in params}   # ignore extra keys the model may send
            try:
                result = fn(**args)
            except TypeError as e:
                result = {"status": "BAD_ARGUMENTS", "ok": False, "message": f"Bad arguments for {name}: {e}"}
            except Exception as e:  # noqa: BLE001 - a tool failure must not crash the call
                result = {"status": "ERROR", "ok": False, "message": f"{name} failed: {e}. Apologise and retry once."}
        result.setdefault("ok", result.get("status") == "OK")
        if name == "confirm_order" and result["ok"] and self.order.status == "CONFIRMED":
            self._write_output(outputs.write_order, self.order.to_record())   # hand-off to the distributor OMS
        event = {"type": "tool_event", "at": self._now(), "name": name, "args": args,
                 "status": result.get("status"), "ok": result["ok"], "message": result.get("message")}
        self.tool_events.append(event)
        self._emit(event)
        if self._finishing:                 # end_call: save the log after its own tool event is recorded
            self._finishing = False
            self.save_call_log()
            self._emit({"type": "call_end", "outcome": self.outcome, "order_id": self.order.order_id,
                        "call": self.call_log()})
        return result

    def _identity_block(self) -> dict:
        if self.identity_confirmed is False:
            return {"status": "WRONG_PERSON", "ok": False,
                    "message": "This is not the retailer. Do not share any order or purchase details. "
                               "Apologise and end the call (outcome WRONG_PERSON)."}
        return {"status": "IDENTITY_NOT_CONFIRMED", "ok": False,
                "message": f"First confirm you are speaking with {self.retailer['retailer_name']} "
                           "(call confirm_identity)."}

    # --- identity & context -----------------------------------------------------------
    def tool_confirm_identity(self, is_correct_retailer: bool, speaker: str | None = None) -> dict:
        self.identity_confirmed = bool(is_correct_retailer)
        if not self.identity_confirmed:
            return {"status": "OK", "identity_confirmed": False,
                    "message": "Wrong person/shop. Do NOT mention any purchase history, products or orders. "
                               "Apologise for the trouble and end the call with outcome WRONG_PERSON."}
        return {"status": "OK", "identity_confirmed": True, "speaker": speaker or "unknown",
                "message": "Identity confirmed. Ask if they have two minutes, then call get_recommendations."}

    def tool_get_recommendations(self) -> dict:
        p = self.plan
        self.recommendations_shared = True
        core = [{"sku_id": r["sku_id"], "display_name": r["display_name"], "suggested_qty": r["suggested_qty"],
                 "last_order_qty": r["last_order_qty"], "days_since_last_order": r["days_since_last_order"],
                 "billing_price_inr": r["billing_price_inr"], "stock_status": r["stock_status"],
                 "available_stock_units": r["available_stock_units"],
                 "why": "; ".join(x["text"] for x in r["reasons"][:2])} for r in p["core_recommendations"]]
        unavailable = [{"sku_id": u["sku_id"], "display_name": u["display_name"]} for u in p["unavailable_regulars"]]
        return {"status": "OK", "recommendations": core, "unavailable_regulars": unavailable,
                "suggested_order_value_inr": p["suggested_order_value_inr"],
                "message": "Suggest these naturally, one or two at a time, with the suggested quantity as an "
                           "opening offer. The retailer's own quantity wins. Do not offer unavailable items; "
                           "if asked, say they are out of stock at the distributor."}

    # --- catalogue & stock -------------------------------------------------------------
    def tool_search_product(self, query: str) -> dict:
        with self._db() as c:
            res = repo.search_products(query, retailer_id=self.retailer_id, conn=c)
            matches = []
            for m in res["matches"]:
                st = repo.get_stock(self.distributor_id, m["sku_id"], c)
                matches.append({"sku_id": m["sku_id"], "display_name": m["display_name"],
                                "product_name": m["product_name"], "pack_size": m["pack_size"],
                                "billing_price_inr": m["billing_price_inr"], "previously_bought": m["previously_bought"],
                                "stock_status": st["stock_status"], "available_stock_units": st["available_stock_units"]})
        status = "OK" if matches and not res["ambiguous"] else ("AMBIGUOUS" if matches else "NOT_FOUND")
        msg = res["message"] or (f"Matched {matches[0]['display_name']}." if matches else "No match.")
        return {"status": status, "ok": bool(matches), "ambiguous": res["ambiguous"], "needs": res["needs"],
                "matches": matches, "message": msg}

    def tool_get_product_info(self, sku_id: str) -> dict:
        with self._db() as c:
            p = repo.get_product(sku_id, c)
        if p is None:
            return {"status": "UNKNOWN_SKU", "ok": False, "message": f"No SKU {sku_id}. Use search_product."}
        keys = ("sku_id", "display_name", "brand", "category", "pack_size", "mrp_inr", "billing_price_inr", "moq_units")
        return {"status": "OK", "product": {k: p.get(k) for k in keys},
                "message": "Quote the billing price per piece. Do not offer any discount."}

    def tool_check_stock(self, sku_id: str) -> dict:
        with self._db() as c:
            p = repo.get_product(sku_id, c)
            if p is None:
                return {"status": "UNKNOWN_SKU", "ok": False, "message": f"No SKU {sku_id}. Use search_product."}
            st = repo.get_stock(self.distributor_id, p["sku_id"], c)
            out = {"status": "OK", "sku_id": p["sku_id"], "display_name": p["display_name"],
                   "stock_status": st["stock_status"], "available_stock_units": st["available_stock_units"],
                   "in_stock": st["in_stock"]}
            if not st["in_stock"]:
                out["alternatives"] = self._alternatives(p, c)
                out["message"] = (f"{p['display_name']} is out of stock at the distributor. "
                                  + ("You may mention one in-stock alternative without pressure: "
                                     + out["alternatives"][0]["display_name"] + "."
                                     if out["alternatives"] else "No close alternative is in stock."))
            else:
                out["message"] = f"{st['available_stock_units']} pieces available ({st['stock_status']})."
        return out

    def _alternatives(self, product: dict, c: sqlite3.Connection, limit: int = 2) -> list[dict]:
        """In-stock substitutes: other packs of the same line first, then the same category."""
        bought = {h["sku_id"] for h in repo.get_purchase_history(self.retailer_id, c)}
        stock = {s["sku_id"]: s for s in repo.get_inventory(self.distributor_id, in_stock_only=True, conn=c)}
        cands = []
        for p in repo.list_products(conn=c):
            if p["sku_id"] == product["sku_id"] or p["sku_id"] not in stock:
                continue
            if p["product_name"] == product["product_name"]:
                rank = 0
            elif p["category"] == product["category"] and p["brand"] == product["brand"]:
                rank = 1
            elif p["category"] == product["category"]:
                rank = 2
            else:
                continue
            cands.append((rank, p["sku_id"] not in bought, p["sku_id"], p))
        cands.sort(key=lambda x: x[:3])
        return [{"sku_id": p["sku_id"], "display_name": p["display_name"], "billing_price_inr": p["billing_price_inr"],
                 "available_stock_units": stock[p["sku_id"]]["available_stock_units"],
                 "relation": ["same product, other pack", "same brand and category", "same category"][r]}
                for r, _, _, p in cands[:limit]]

    # --- order cart -------------------------------------------------------------------
    @staticmethod
    def _cart_result(res: dict) -> dict:
        return {k: v for k, v in res.items() if k != "action"}

    def tool_add_to_order(self, sku_id: str, quantity: Any, unit: str | None = None,
                          source: str = "RETAILER_REQUEST") -> dict:
        res = self.order.add_item(sku_id, quantity, unit, source=source or "RETAILER_REQUEST")
        if res["ok"]:
            self.failed_turns = 0
            if res["sku_id"] in self.offers_made:
                self.offers_accepted.add(res["sku_id"])
        elif res["status"] == "OUT_OF_STOCK":
            with self._db() as c:
                res["alternatives"] = self._alternatives(repo.get_product(res["sku_id"], c), c)
        return self._cart_result(res)

    def tool_update_order_item(self, sku_id: str, quantity: Any, unit: str | None = None) -> dict:
        res = self.order.update_item(sku_id, quantity, unit)
        if res["ok"]:
            self.failed_turns = 0
        return self._cart_result(res)

    def tool_remove_order_item(self, sku_id: str) -> dict:
        return self._cart_result(self.order.remove_item(sku_id))

    def tool_get_order_summary(self) -> dict:
        return self._cart_result(self.order.summary())

    def tool_confirm_order(self, retailer_said_yes: bool = False) -> dict:
        if not retailer_said_yes:
            return {"status": "NEEDS_EXPLICIT_YES", "ok": False,
                    "message": "Do not confirm. Read back the order and wait for a clear yes/haan."}
        res = self._cart_result(self.order.confirm(persist=True))
        if res["status"] in {CHANGED_SINCE_READ_BACK, NOT_READ_BACK}:
            res["next_tool"] = {"name": "get_order_summary", "args": {}}
            res["message"] = (
                "No order was placed. Your next action must be the get_order_summary tool call. "
                "Use its returned items and total for the spoken read-back. Wait for a new explicit yes "
                "before calling confirm_order. Speaking a summary from memory does not refresh the cart."
            )
        if res["ok"] and res["order"]["flags"]:
            if "UNUSUAL_QUANTITY" in res["order"]["flags"]:
                self._escalate("UNUSUAL_ORDER", "Confirmed order has a quantity above 3x normal monthly volume.")
        return res

    # --- cross-sell ---------------------------------------------------------------------
    def tool_get_cross_sell_offer(self, retailer_mood: str = "positive") -> dict:
        self.mood = retailer_mood or self.mood
        gate = scoring.cross_sell_allowed(core_items_in_order=self.order.core_item_count,
                                          offers_made=len(self.offers_made), retailer_mood=self.mood)
        if not gate["allowed"]:
            return {"status": "NOT_ALLOWED", "ok": True, "allowed": False, "message": gate["reason"] +
                    " Move on to the order summary."}
        skip = set(self.order.lines) | self.declined_skus | set(self.offers_made)
        pool = [{**u, "offer_type": "UPSELL",
                 "pitch": f"Bigger pack of {u['from_display_name']}: {u['reasons'][0]['text']}"}
                for u in self.plan["upsell"]] + \
               [{**x, "offer_type": "CROSS_SELL", "pitch": "; ".join(r["text"] for r in x["reasons"][:2])}
                for x in self.plan["cross_sell"]]
        with self._db() as c:
            pool = [o for o in pool if o["sku_id"] not in skip
                    and repo.get_stock(self.distributor_id, o["sku_id"], c)["in_stock"]]
        if not pool:
            return {"status": "NO_OFFER", "ok": True, "allowed": False,
                    "message": "No relevant product to suggest. Move on to the order summary."}
        o = pool[0]
        self.offers_made.append(o["sku_id"])
        offer = {"sku_id": o["sku_id"], "display_name": o["display_name"], "offer_type": o["offer_type"],
                 "billing_price_inr": o["billing_price_inr"], "suggested_trial_qty": o["suggested_trial_qty"],
                 "why": o["pitch"]}
        return {"status": "OK", "allowed": True, "offer": offer,
                "message": "Make ONE short, friendly suggestion with the reason and the small trial quantity. "
                           "If they say no, accept gracefully (record_offer_response) and move on."}

    def tool_record_offer_response(self, sku_id: str, accepted: bool) -> dict:
        sku = (sku_id or "").strip().upper()
        if accepted:
            self.offers_accepted.add(sku)
            msg = "Great. Add it with add_to_order (source CROSS_SELL or UPSELL) if not added yet."
        else:
            self.declined_skus.add(sku)
            msg = "Accept the no politely and do not offer it again. Move on to the order summary."
        return {"status": "OK", "message": msg}

    # --- callback, complaint, escalation, DNC, insight -----------------------------------
    def _insert(self, table: str, row: dict) -> None:
        cols = ", ".join(row)
        with self._db() as c:
            c.execute(f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
            c.commit()
        self.records[table].append(row)

    def tool_schedule_callback(self, preferred_time: str, reason: str | None = None) -> dict:
        window = self.plan.get("window") or {}
        fallback = datetime.fromisoformat(window["call_at"]) if window.get("call_at") else None
        now = self._clock()
        if fallback is not None and fallback <= now:
            fallback = None
        when = parse_callback_time(preferred_time, now, fallback)
        row = {"callback_id": _new_id("CB"), "call_id": self.call_id, "retailer_id": self.retailer_id,
               "requested_time": when["iso"], "reason": f"{reason or 'Retailer asked to call later'} "
                                                        f"(said: {preferred_time})",
               "status": "PENDING", "created_at": self._now()}
        self._insert("callbacks", row)
        self.mood = "busy"
        return {"status": "OK", "callback_id": row["callback_id"], "callback_at": when["iso"],
                "interpreted": when["interpreted"],
                "message": f"Callback booked for {when['interpreted']}. Confirm the time, thank them and end the "
                           "call (outcome CALLBACK). Do not push an order."}

    def _escalate(self, kind: str, summary: str, reason: str | None = None) -> dict:
        row = {"escalation_id": _new_id("ESC"), "call_id": self.call_id, "retailer_id": self.retailer_id,
               "escalation_type": kind, "reason": reason or kind, "summary": summary, "status": "OPEN",
               "created_at": self._now()}
        self._insert("escalations", row)
        return row

    def tool_log_complaint(self, issue: str, order_ref: str | None = None) -> dict:
        row = {"complaint_id": _new_id("CMP"), "call_id": self.call_id, "retailer_id": self.retailer_id,
               "order_ref": order_ref, "issue": issue, "status": "OPEN", "created_at": self._now()}
        self._insert("complaints", row)
        esc = self._escalate("COMPLAINT", issue, reason=f"Complaint {row['complaint_id']}")
        self.mood = "complaining"
        return {"status": "OK", "complaint_id": row["complaint_id"], "escalation_id": esc["escalation_id"],
                "message": "Complaint logged and sent to the sales team. Apologise sincerely, say the team will "
                           "contact them, then ask if they still want to place today's order. No cross-selling."}

    def tool_escalate_to_human(self, reason_type: str, summary: str) -> dict:
        kind = reason_type if reason_type in ESCALATION_TYPES else "OTHER"
        esc = self._escalate(kind, summary)
        if kind in {"ABUSIVE", "COMPLAINT", "LEGAL"}:
            self.mood = "annoyed" if kind != "COMPLAINT" else "complaining"
        return {"status": "OK", "escalation_id": esc["escalation_id"], "escalation_type": kind,
                "priority": _ESCALATION_PRIORITY.get(kind, "MEDIUM"), "message": _ESCALATION_ACTIONS[kind]}

    def tool_record_do_not_call(self, reason: str | None = None) -> dict:
        row = {"retailer_id": self.retailer_id, "call_id": self.call_id,
               "reason": reason or "Retailer asked not to be called again", "created_at": self._now()}
        with self._db() as c:
            c.execute("INSERT OR REPLACE INTO dnc_requests (retailer_id, call_id, reason, created_at) "
                      "VALUES (?, ?, ?, ?)", list(row.values()))
            c.commit()
        self.records["dnc_requests"].append(row)
        return {"status": "OK", "message": "Do-not-call recorded. Apologise for the disturbance, confirm they will "
                                           "not be called again, and end the call (outcome DO_NOT_CALL)."}

    def tool_log_market_insight(self, insight: str) -> dict:
        row = {"insight_id": _new_id("INS"), "call_id": self.call_id, "retailer_id": self.retailer_id,
               "insight": insight, "created_at": self._now()}
        self._insert("market_insights", row)
        return {"status": "OK", "insight_id": row["insight_id"],
                "message": "Noted. Thank them for the information. Do not force an order."}

    def tool_note_unclear_input(self, what: str | None = None) -> dict:
        self.failed_turns += 1
        d = scoring.escalation_decision(failed_turns=self.failed_turns)
        if d["escalate"]:
            return {"status": "OK", "failed_turns": self.failed_turns, "should_escalate": True,
                    "message": "Third unclear attempt. Apologise and offer a call back from a sales representative "
                               "(escalate_to_human with UNDERSTANDING_FAILURE). Do not guess the order."}
        return {"status": "OK", "failed_turns": self.failed_turns, "should_escalate": False,
                "message": "Politely ask them to repeat the product and quantity. Never guess."}

    def tool_switch_language(self, language: str) -> dict:
        lang = (language or "").strip().title()
        if lang and lang != self.language:
            self.language = lang
            self.order.language = lang
            self.languages_used.append(lang)
        return {"status": "OK", "language": self.language,
                "message": f"Continue in {self.language}. Keep all order context."}

    def tool_end_call(self, outcome: str, summary: str | None = None) -> dict:
        if self.ended:
            return {"status": "OK", "outcome": self.outcome, "message": "Call already ended."}
        outcome = outcome if outcome in OUTCOMES else "NO_ORDER"
        if outcome == "ORDERED" and self.order.status != "CONFIRMED":
            if self.order.lines:
                return {"status": "ORDER_NOT_CONFIRMED", "ok": False,
                        "message": "The order is not confirmed. Read it back (get_order_summary) and confirm, "
                                   "or end with another outcome."}
            outcome = "NO_ORDER"
        if self.order.status == "CONFIRMED":
            outcome = "ORDERED" if outcome in {"NO_ORDER", "NOT_INTERESTED"} else outcome
        elif self.order.lines and self.order.status != "CANCELLED":
            self.order.cancel(f"Call ended without confirmation ({outcome})")
        self.outcome, self.summary = outcome, summary
        self.ended_at = self._now()
        self._finishing = True
        return {"status": "OK", "outcome": outcome, "order_id": self.order.order_id,
                "message": "Call ended. Say nothing more."}

    # --- call log -------------------------------------------------------------------------
    def call_log(self) -> dict:
        return {
            "call_id": self.call_id, "retailer_id": self.retailer_id,
            "retailer_name": self.retailer["retailer_name"], "distributor_id": self.distributor_id,
            "started_at": self.started_at, "ended_at": self.ended_at, "outcome": self.outcome,
            "summary": self.summary, "language": self.language, "languages_used": self.languages_used,
            "identity_confirmed": self.identity_confirmed,
            "order": self.order.to_record() if self.order.lines else None,
            "cross_sell_offered": list(self.offers_made), "cross_sell_accepted": sorted(self.offers_accepted),
            "cross_sell_declined": sorted(self.declined_skus),
            "records": self.records, "transcript": self.transcript, "tool_events": self.tool_events,
        }

    def _write_output(self, fn: Callable, *args) -> None:
        try:
            fn(*args)
        except OSError as e:   # a full disk must not lose the call: SQLite already has the data
            self.output_errors.append(f"{fn.__name__}: {e}")

    def finish(self, summary: str | None = None) -> dict:
        """End the call from the server side (the user pressed End call). Picks the outcome from what
        happened: confirmed order > escalation > callback > no order."""
        if self.ended:
            return {"status": "OK", "outcome": self.outcome}
        if self.order.status == "CONFIRMED":
            outcome = "ORDERED"
        elif self.records["dnc_requests"]:
            outcome = "DO_NOT_CALL"
        elif self.records["escalations"]:
            outcome = "ESCALATED"
        elif self.records["callbacks"]:
            outcome = "CALLBACK"
        elif self.identity_confirmed is False:
            outcome = "WRONG_PERSON"
        else:
            outcome = "NO_ORDER"
        return self.handle("end_call", {"outcome": outcome, "summary": summary or "Call ended by the user."})

    def abandon(self, reason: str = "Connection lost") -> None:
        """The browser or Gemini dropped mid-call: mark ABANDONED, keep any draft order unconfirmed."""
        if self.ended:
            return
        self.outcome, self.summary = "ABANDONED", reason
        self.ended_at = self._now()
        self.save_call_log()
        self._emit({"type": "call_end", "outcome": self.outcome, "order_id": self.order.order_id,
                    "call": self.call_log()})

    def save_call_log(self) -> None:
        self._save_call_log_row()
        self._write_output(outputs.write_call_log, self.call_log())

    def _save_call_log_row(self) -> None:
        with self._db() as c:
            c.execute("""INSERT OR REPLACE INTO call_logs (call_id, retailer_id, started_at, ended_at, outcome,
                             language, transcript, tool_events, cross_sell_offered, cross_sell_accepted)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                      [self.call_id, self.retailer_id, self.started_at, self.ended_at, self.outcome, self.language,
                       json.dumps(self.transcript, ensure_ascii=False), json.dumps(self.tool_events, default=str),
                       len(self.offers_made), len(self.offers_accepted)])
            c.commit()


def gemini_function_declarations() -> list:
    """TOOL_DECLARATIONS as google-genai FunctionDeclaration objects."""
    from google.genai import types
    return [types.FunctionDeclaration(**d) for d in TOOL_DECLARATIONS]


__all__ = ["CallSession", "TOOL_DECLARATIONS", "TOOL_NAMES", "OUTCOMES", "parse_callback_time",
           "gemini_function_declarations"]
