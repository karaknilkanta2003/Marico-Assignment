"""Order cart for one call. It lives in the backend, not in Gemini's memory.

Gemini runs the conversation; this object owns the facts. Every change is validated
against the catalogue, the retailer's mapped distributor stock and the MOQ, and returns
a structured result the agent explains to the retailer in their language:

    OK                       line added / changed / removed
    EXCEEDS_STOCK            more than the distributor has (`available` given; nothing changed)
    OUT_OF_STOCK             distributor has 0 units
    BELOW_MOQ                below the SKU's minimum order quantity
    UNKNOWN_SKU              no product matches
    AMBIGUOUS_SKU            several products match (`candidates` given; ask the retailer)
    NEEDS_CLARIFICATION      quantity not usable as said (box, vague, range, fraction...)
    INVALID_QUANTITY         zero or negative
    ALREADY_IN_ORDER         use update_item to change an existing line
    NOT_IN_ORDER             update/remove of a SKU that is not in the cart
    EMPTY_ORDER              nothing to read back / confirm
    NOT_READ_BACK            confirm() before summary() was read back
    CHANGED_SINCE_READ_BACK  cart changed after the read-back: read it back again
    ORDER_LOCKED             order already confirmed or cancelled

Status flow: DRAFT -> READ_BACK (summary) -> CONFIRMED (confirm), or CANCELLED.
Any change after READ_BACK returns the order to DRAFT, so a confirmation always matches
what the retailer last heard.
"""
from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterator

from . import repository as repo
from . import units
from .db import get_connection
from .scoring import unusual_quantity

# --- statuses and result codes ---------------------------------------------------
DRAFT, READ_BACK, CONFIRMED, CANCELLED = "DRAFT", "READ_BACK", "CONFIRMED", "CANCELLED"

OK = "OK"
EXCEEDS_STOCK = "EXCEEDS_STOCK"
OUT_OF_STOCK = "OUT_OF_STOCK"
BELOW_MOQ = "BELOW_MOQ"
UNKNOWN_SKU = "UNKNOWN_SKU"
AMBIGUOUS_SKU = "AMBIGUOUS_SKU"
NEEDS_CLARIFICATION = units.NEEDS_CLARIFICATION
INVALID_QUANTITY = "INVALID_QUANTITY"
ALREADY_IN_ORDER = "ALREADY_IN_ORDER"
NOT_IN_ORDER = "NOT_IN_ORDER"
EMPTY_ORDER = "EMPTY_ORDER"
NOT_READ_BACK = "NOT_READ_BACK"
CHANGED_SINCE_READ_BACK = "CHANGED_SINCE_READ_BACK"
ORDER_LOCKED = "ORDER_LOCKED"

SOURCES = {"REPLENISHMENT", "CROSS_SELL", "UPSELL", "RETAILER_REQUEST"}
CORE_SOURCES = {"REPLENISHMENT", "RETAILER_REQUEST"}


class OrderError(Exception):
    pass


@dataclass
class OrderLine:
    sku_id: str
    display_name: str
    product_name: str
    pack_size: str
    quantity: int
    unit_price_inr: float
    source: str = "RETAILER_REQUEST"
    flags: list[str] = field(default_factory=list)

    @property
    def line_value_inr(self) -> float:
        return round(self.quantity * self.unit_price_inr, 2)

    def as_dict(self) -> dict:
        return {"sku_id": self.sku_id, "display_name": self.display_name, "product_name": self.product_name,
                "pack_size": self.pack_size, "quantity_units": self.quantity, "unit_price_inr": self.unit_price_inr,
                "line_value_inr": self.line_value_inr, "source": self.source, "flags": list(self.flags)}


def _inr(x: float) -> str:
    return f"₹{x:,.0f}" if float(x).is_integer() else f"₹{x:,.2f}"


class Order:
    """One order per call session. The retailer and distributor are bound at creation."""

    def __init__(self, retailer_id: str, *, call_id: str | None = None, language: str | None = None,
                 db_path=None, conn: sqlite3.Connection | None = None,
                 clock: Callable[[], datetime] = datetime.now):
        self._db_path, self._conn, self._clock = db_path, conn, clock
        with self._db() as c:
            retailer = repo.get_retailer(retailer_id, c)
            if retailer is None:
                raise OrderError(f"Unknown retailer {retailer_id!r}")
            self._history = {h["sku_id"]: h for h in repo.get_purchase_history(retailer["retailer_id"], c)}
        self.retailer = retailer
        self.retailer_id: str = retailer["retailer_id"]
        self.distributor_id: str = retailer["distributor_id"]
        self.language: str = language or retailer.get("preferred_language") or "Hindi"
        self.call_id: str = call_id or f"CALL-{uuid.uuid4().hex[:10].upper()}"
        self.order_id: str | None = None
        self.status: str = DRAFT
        self.lines: dict[str, OrderLine] = {}
        self.revision = 0
        self._read_back_revision: int | None = None
        self.created_at: str = self._now()
        self.confirmed_at: str | None = None
        self.cancel_reason: str | None = None
        self.events: list[dict] = []          # audit trail of every attempted change and its result
        self._listeners: list[Callable[[dict], None]] = []

    # --- infrastructure -----------------------------------------------------------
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

    def on_change(self, listener: Callable[[dict], None]) -> None:
        """Register a callback that receives `snapshot()` after every change (cart_update to React)."""
        self._listeners.append(listener)

    def _changed(self) -> None:
        self.revision += 1
        if self.status == READ_BACK:
            self.status = DRAFT
        for fn in self._listeners:
            fn(self.snapshot())

    def _result(self, status: str, action: str, message: str, **extra) -> dict:
        res = {"status": status, "ok": status == OK, "action": action, "message": message, **extra,
               "order": self.snapshot()}
        self.events.append({"at": self._now(), "action": action, "status": status,
                            **{k: v for k, v in extra.items() if k in ("sku_id", "quantity", "available")}})
        return res

    # --- lookups ---------------------------------------------------------------------
    def _resolve_sku(self, sku_or_name: str, c: sqlite3.Connection) -> tuple[dict | None, dict | None]:
        """Return (product, error_result_kwargs). Accepts a SKU ID or a spoken product name."""
        key = (sku_or_name or "").strip()
        if not key:
            return None, dict(status=UNKNOWN_SKU, message="No product given. Ask which product.")
        product = repo.get_product(key, c)
        if product is not None:
            return product, None
        found = repo.search_products(key, retailer_id=self.retailer_id, conn=c)
        if not found["matches"]:
            return None, dict(status=UNKNOWN_SKU, query=key,
                              message=f"'{key}' is not in the Marico catalogue. Ask the retailer to repeat the product.")
        if found["ambiguous"]:
            return None, dict(status=AMBIGUOUS_SKU, query=key, needs=found["needs"],
                              candidates=[{k: m[k] for k in ("sku_id", "display_name", "pack_size",
                                                             "billing_price_inr", "previously_bought")}
                                          for m in found["matches"]],
                              message=found["message"])
        return repo.get_product(found["matches"][0]["sku_id"], c), None

    def _stock(self, sku_id: str, c: sqlite3.Connection) -> dict:
        return repo.get_stock(self.distributor_id, sku_id, c)

    def _validate_qty(self, product: dict, qty: int, c: sqlite3.Connection) -> dict | None:
        """Return error kwargs, or None if the quantity is acceptable."""
        name = product["display_name"]
        if qty <= 0:
            return dict(status=INVALID_QUANTITY, message="Quantity must be at least 1 piece. "
                                                         "To drop the item, remove it instead.")
        stock = self._stock(product["sku_id"], c)
        available = stock["available_stock_units"]
        if available <= 0:
            return dict(status=OUT_OF_STOCK, available=0,
                        message=f"{name} is out of stock at the distributor. Tell the retailer and offer an "
                                "alternative or a follow-up when stock arrives.")
        moq = product.get("moq_units") or 1
        if qty < moq:
            return dict(status=BELOW_MOQ, moq=moq,
                        message=f"Minimum order for {name} is {moq} pieces. Ask if {moq} is fine.")
        if qty > available:
            return dict(status=EXCEEDS_STOCK, available=available, suggested_qty=available,
                        message=f"Only {available} pieces of {name} are available. Ask whether to take {available} "
                                "now or change the quantity.")
        return None

    def _qty(self, product: dict, quantity, unit: str | None) -> dict:
        last = (self._history.get(product["sku_id"]) or {}).get("last_order_qty")
        return units.resolve_quantity(quantity, unit, product, last_order_qty=last)

    def _flags(self, sku_id: str, qty: int) -> tuple[list[str], dict]:
        avg = (self._history.get(sku_id) or {}).get("avg_monthly_qty")
        u = unusual_quantity(qty, avg)
        return (["UNUSUAL_QUANTITY"] if u["unusual"] else []), u

    def _locked(self, action: str) -> dict | None:
        if self.status in (CONFIRMED, CANCELLED):
            return self._result(ORDER_LOCKED, action, f"The order is already {self.status.lower()}; it cannot change.")
        return None

    # --- cart operations ---------------------------------------------------------------
    def add_item(self, sku_or_name: str, quantity, unit: str | None = None,
                 source: str = "RETAILER_REQUEST") -> dict:
        """Add a new line. `quantity` may be a number or what the retailer said ("ek darjan")."""
        action = "add_item"
        if (locked := self._locked(action)):
            return locked
        source = source if source in SOURCES else "RETAILER_REQUEST"
        with self._db() as c:
            product, err = self._resolve_sku(sku_or_name, c)
            if err:
                return self._result(err.pop("status"), action, err.pop("message"), **err)
            sku = product["sku_id"]
            if sku in self.lines:
                line = self.lines[sku]
                return self._result(ALREADY_IN_ORDER, action,
                                    f"{line.display_name} is already in the order ({line.quantity} pieces). "
                                    "Ask for the new total and use update_item.",
                                    sku_id=sku, current_qty=line.quantity)
            q = self._qty(product, quantity, unit)
            if not q["ok"]:
                return self._result(q["status"], action, q["message"], sku_id=sku, reason=q["reason"])
            qty = q["quantity"]
            if (err := self._validate_qty(product, qty, c)):
                return self._result(err.pop("status"), action, err.pop("message"), sku_id=sku, quantity=qty, **err)
        flags, u = self._flags(sku, qty)
        self.lines[sku] = OrderLine(sku, product["display_name"], product["product_name"], product["pack_size"],
                                    qty, float(product["billing_price_inr"]), source, flags)
        self._changed()
        return self._result(OK, action, self._ok_message(f"Added {qty} x {product['display_name']}", q, u),
                            sku_id=sku, quantity=qty, line=self.lines[sku].as_dict(),
                            needs_confirmation=q["needs_confirmation"] or u["unusual"])

    def update_item(self, sku_or_name: str, quantity, unit: str | None = None) -> dict:
        """Change a line's quantity ("15 kar do instead of 10"). "5 more" / "2 kam" are relative."""
        action = "update_item"
        if (locked := self._locked(action)):
            return locked
        with self._db() as c:
            product, err = self._resolve_sku(sku_or_name, c)
            if err:
                return self._result(err.pop("status"), action, err.pop("message"), **err)
            sku = product["sku_id"]
            line = self.lines.get(sku)
            if line is None:
                return self._result(NOT_IN_ORDER, action,
                                    f"{product['display_name']} is not in the order yet. Use add_item.", sku_id=sku)
            q = self._qty(product, quantity, unit)
            if not q["ok"]:
                return self._result(q["status"], action, q["message"], sku_id=sku, reason=q["reason"])
            qty = q["quantity"]
            if q["relative"] == "+":
                qty = line.quantity + qty
            elif q["relative"] == "-":
                qty = line.quantity - qty
            if qty == line.quantity:
                return self._result(OK, action, f"{line.display_name} is already {qty} pieces. No change.",
                                    sku_id=sku, quantity=qty, line=line.as_dict(), needs_confirmation=False)
            if (err := self._validate_qty(product, qty, c)):
                return self._result(err.pop("status"), action, err.pop("message"), sku_id=sku, quantity=qty,
                                    current_qty=line.quantity, **err)
        old = line.quantity
        line.quantity = qty
        line.flags, u = self._flags(sku, qty)
        self._changed()
        return self._result(OK, action,
                            self._ok_message(f"Changed {line.display_name} from {old} to {qty} pieces", q, u),
                            sku_id=sku, quantity=qty, previous_qty=old, line=line.as_dict(),
                            needs_confirmation=q["needs_confirmation"] or u["unusual"])

    def remove_item(self, sku_or_name: str) -> dict:
        action = "remove_item"
        if (locked := self._locked(action)):
            return locked
        with self._db() as c:
            product, err = self._resolve_sku(sku_or_name, c)
        if err:
            # A spoken name may be ambiguous across the catalogue but unique within the cart.
            in_cart = [s for s in (c["sku_id"] for c in err.get("candidates", [])) if s in self.lines]
            if len(in_cart) != 1:
                return self._result(err.pop("status"), action, err.pop("message"), **err)
            product = {"sku_id": in_cart[0]}
        sku = product["sku_id"]
        line = self.lines.pop(sku, None)
        if line is None:
            return self._result(NOT_IN_ORDER, action, "That product is not in the order.", sku_id=sku)
        self._changed()
        return self._result(OK, action, f"Removed {line.display_name}.", sku_id=sku, removed=line.as_dict())

    # --- read-back, confirm, cancel ------------------------------------------------------
    @staticmethod
    def _ok_message(base: str, q: dict, u: dict) -> str:
        msg = base + "."
        if q.get("needs_confirmation") and q.get("message"):
            msg += " " + q["message"]
        if u.get("unusual"):
            msg += (f" This is {u['multiple']}x the retailer's normal monthly quantity: repeat the number and confirm "
                    "it. If confirmed, it will be flagged for review.")
        return msg

    @property
    def total_value_inr(self) -> float:
        return round(sum(l.line_value_inr for l in self.lines.values()), 2)

    def last_order_qty(self, sku_id: str) -> int | None:
        """The retailer's last order quantity for a SKU (None if never bought)."""
        return (self._history.get(sku_id) or {}).get("last_order_qty")

    @property
    def core_item_count(self) -> int:
        """Lines from the retailer's own needs (used by the cross-sell gate)."""
        return sum(1 for l in self.lines.values() if l.source in CORE_SOURCES)

    def summary(self) -> dict:
        """Read-back of the full order. Sets status READ_BACK; read `read_back_text` to the retailer."""
        action = "summary"
        if self.status in (CONFIRMED, CANCELLED):
            return self._result(OK if self.status == CONFIRMED else ORDER_LOCKED, action,
                                f"The order is {self.status.lower()}.", read_back_text=self.read_back_text())
        if not self.lines:
            return self._result(EMPTY_ORDER, action, "The order is empty. Nothing to read back.")
        self.status = READ_BACK
        self._read_back_revision = self.revision
        for fn in self._listeners:
            fn(self.snapshot())
        return self._result(OK, action,
                            "Read this order back in the retailer's language and ask for an explicit yes "
                            "before calling confirm.", read_back_text=self.read_back_text())

    def read_back_text(self) -> str:
        parts = [f"{l.quantity} x {l.display_name} at {_inr(l.unit_price_inr)} = {_inr(l.line_value_inr)}"
                 for l in self.lines.values()]
        return "; ".join(parts) + f". Total {_inr(self.total_value_inr)} ({len(parts)} item" + \
            ("s" if len(parts) != 1 else "") + f"), from distributor {self.distributor_id}."

    def confirm(self, *, persist: bool = True) -> dict:
        """Confirm after the read-back and the retailer's explicit yes. Saves the order to SQLite."""
        action = "confirm"
        if self.status == CONFIRMED:
            return self._result(OK, action, f"Order {self.order_id} is already confirmed.", order_id=self.order_id,
                                record=self.to_record())
        if self.status == CANCELLED:
            return self._result(ORDER_LOCKED, action, "The order was cancelled.")
        if not self.lines:
            return self._result(EMPTY_ORDER, action, "The order is empty. Nothing to confirm.")
        if self._read_back_revision is None:
            return self._result(NOT_READ_BACK, action,
                                "Read the order back first (summary), then ask for an explicit yes.")
        if self.status != READ_BACK or self._read_back_revision != self.revision:
            return self._result(CHANGED_SINCE_READ_BACK, action,
                                "The order changed after the read-back. Read the updated order back and ask again.")
        with self._db() as c:  # final stock re-check: stock may have moved during the call
            short = []
            for l in self.lines.values():
                available = self._stock(l.sku_id, c)["available_stock_units"]
                if l.quantity > available:
                    short.append({"sku_id": l.sku_id, "display_name": l.display_name, "quantity": l.quantity,
                                  "available": available})
        if short:
            self.status = DRAFT
            return self._result(EXCEEDS_STOCK, action,
                                "Stock changed: " + "; ".join(f"{s['display_name']} only {s['available']} left"
                                                              for s in short) + ". Revise and read back again.",
                                short=short)
        self.status = CONFIRMED
        self.confirmed_at = self._now()
        self.order_id = f"ORD-{self._clock():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
        if persist:
            self.save()
        for fn in self._listeners:
            fn(self.snapshot())
        return self._result(OK, action, f"Order {self.order_id} confirmed. Thank the retailer and tell them the total.",
                            order_id=self.order_id, record=self.to_record())

    def cancel(self, reason: str = "Retailer cancelled") -> dict:
        action = "cancel"
        if self.status == CONFIRMED:
            return self._result(ORDER_LOCKED, action, "A confirmed order cannot be cancelled on the call; escalate.")
        self.status = CANCELLED
        self.cancel_reason = reason
        for fn in self._listeners:
            fn(self.snapshot())
        return self._result(OK, action, "Order cancelled.", reason=reason)

    # --- output ------------------------------------------------------------------------
    @property
    def flags(self) -> list[str]:
        return sorted({f for l in self.lines.values() for f in l.flags})

    def snapshot(self) -> dict:
        """Cart state for the UI (`cart_update`) and for tool results."""
        return {"order_id": self.order_id, "call_id": self.call_id, "retailer_id": self.retailer_id,
                "distributor_id": self.distributor_id, "status": self.status, "revision": self.revision,
                "items": [l.as_dict() for l in self.lines.values()], "item_count": len(self.lines),
                "total_value_inr": self.total_value_inr, "flags": self.flags}

    def to_record(self) -> dict:
        """The structured order record (the brief's required output)."""
        r = self.retailer
        return {
            "order_id": self.order_id,
            "call_id": self.call_id,
            "channel": "AI_TELECALL",
            "retailer": {"retailer_id": r["retailer_id"], "retailer_name": r["retailer_name"],
                         "city": r.get("city"), "state": r.get("state"),
                         "outlet_type": r.get("outlet_type")},
            "distributor_id": self.distributor_id,
            "language": self.language,
            "items": [l.as_dict() for l in self.lines.values()],
            "item_count": len(self.lines),
            "total_units": sum(l.quantity for l in self.lines.values()),
            "total_value_inr": self.total_value_inr,
            "pricing_basis": "Billing_Price_INR",
            "confirmation_status": self.status,
            "flags": self.flags,
            "created_at": self.created_at,
            "confirmed_at": self.confirmed_at,
            "cancel_reason": self.cancel_reason,
        }

    def save(self) -> None:
        """Write a confirmed order to the orders / order_items tables."""
        if self.status != CONFIRMED or not self.order_id:
            raise OrderError("Only confirmed orders are saved.")
        with self._db() as c:
            c.execute("""INSERT INTO orders (order_id, call_id, retailer_id, distributor_id, channel, language,
                                             total_value_inr, confirmation_status, created_at, confirmed_at)
                         VALUES (?, ?, ?, ?, 'AI_TELECALL', ?, ?, ?, ?, ?)""",
                      [self.order_id, self.call_id, self.retailer_id, self.distributor_id, self.language,
                       self.total_value_inr, self.status, self.created_at, self.confirmed_at])
            c.executemany("""INSERT INTO order_items (order_id, sku_id, product_name, pack_size, quantity_units,
                                                      unit_price_inr, line_value_inr, source)
                             VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                          [[self.order_id, l.sku_id, l.product_name, l.pack_size, l.quantity, l.unit_price_inr,
                            l.line_value_inr, l.source] for l in self.lines.values()])
            c.commit()


def get_saved_order(order_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Read a saved order with its items."""
    with repo._use(conn) as c:
        o = c.execute("SELECT * FROM orders WHERE order_id = ?", [order_id]).fetchone()
        if o is None:
            return None
        items = c.execute("SELECT * FROM order_items WHERE order_id = ? ORDER BY id", [order_id]).fetchall()
    return {**dict(o), "items": [dict(i) for i in items]}
