"""Order cart tests. R002 Modern Kirana Store buys from D001.

D001 stock used here: P004 Jasmine 200 ml = 129, P008 Saffola Active 1 L = 6, P006 Saffola Gold 1 L = 13,
P012 Livon Serum 100 ml = 0 (out of stock). R002 buys P014 Set Wet Gel at ~3 pieces a month.
"""
from datetime import datetime

import pytest

from app import order_state as os_
from app.order_state import Order

RID = "R002"


@pytest.fixture()
def order(conn):
    o = Order(RID, conn=conn, clock=lambda: datetime(2026, 11, 20, 17, 5))
    yield o
    conn.rollback()


def test_binds_retailer_and_distributor(order):
    assert (order.retailer_id, order.distributor_id, order.status) == ("R002", "D001", os_.DRAFT)
    assert order.language == "Hindi"


def test_unknown_retailer(conn):
    with pytest.raises(os_.OrderError):
        Order("R999", conn=conn)


# --- add -----------------------------------------------------------------------
def test_add_item_ok(order):
    r = order.add_item("P004", 10)
    assert r["ok"] and r["line"]["quantity_units"] == 10
    assert r["line"]["line_value_inr"] == 960.0           # 10 x billing price 96
    assert r["order"]["total_value_inr"] == 960.0 and r["order"]["item_count"] == 1


def test_add_spoken_quantity_and_unit(order):
    assert order.add_item("P004", "ek darjan")["quantity"] == 12
    assert order.add_item("P006", 10, "litre")["quantity"] == 10      # 1 L packs


def test_add_by_spoken_name(order):
    r = order.add_item("Parachute Advansed Jasmine 200 ml", 5)
    assert r["ok"] and r["sku_id"] == "P004"


def test_exceeds_stock_changes_nothing(order):                       # CS13
    r = order.add_item("P008", 10)
    assert r["status"] == os_.EXCEEDS_STOCK and r["available"] == 6 and r["suggested_qty"] == 6
    assert order.lines == {} and order.revision == 0


def test_out_of_stock(order):
    r = order.add_item("P012", 2)
    assert r["status"] == os_.OUT_OF_STOCK and not order.lines


def test_below_moq(order, conn):
    conn.execute("UPDATE products SET moq_units = 6 WHERE sku_id = 'P004'")
    r = order.add_item("P004", 3)
    assert r["status"] == os_.BELOW_MOQ and r["moq"] == 6 and not order.lines


def test_unknown_sku(order):
    r = order.add_item("Colgate toothpaste", 5)
    assert r["status"] == os_.UNKNOWN_SKU and not order.lines


def test_ambiguous_sku_returns_candidates(order):                    # CS12
    r = order.add_item("Parachute small bottle", 10)
    assert r["status"] == os_.AMBIGUOUS_SKU and r["needs"] == "pack_size"
    assert {"P001", "P002"} <= {c["sku_id"] for c in r["candidates"]}
    assert not order.lines


@pytest.mark.parametrize("qty,status", [("2 boxes", os_.NEEDS_CLARIFICATION),          # no box size in data
                                        ("thoda zyada", os_.NEEDS_CLARIFICATION),      # CS11
                                        (0, os_.INVALID_QUANTITY), (-3, os_.INVALID_QUANTITY)])
def test_unusable_quantities(order, qty, status):
    r = order.add_item("P004", qty)
    assert r["status"] == status and not order.lines


def test_add_twice_asks_for_update(order):
    order.add_item("P004", 10)
    r = order.add_item("P004", 5)
    assert r["status"] == os_.ALREADY_IN_ORDER and r["current_qty"] == 10
    assert order.lines["P004"].quantity == 10


def test_unusual_quantity_flagged(order):
    r = order.add_item("P014", 12)                                   # ~3/month normally
    assert r["ok"] and r["needs_confirmation"] and "UNUSUAL_QUANTITY" in r["line"]["flags"]
    assert order.flags == ["UNUSUAL_QUANTITY"]


def test_same_as_last_time_uses_history(order):
    r = order.add_item("P005", "same as last time")                  # R002 last ordered 9
    assert r["ok"] and r["quantity"] == 9 and r["needs_confirmation"]


# --- update / remove --------------------------------------------------------------
def test_update_item(order):                                         # CS04 "15 kar do instead of 10"
    order.add_item("P004", 10)
    r = order.update_item("P004", "15 kar do")
    assert r["ok"] and (r["previous_qty"], r["quantity"]) == (10, 15)
    assert order.total_value_inr == 15 * 96


def test_update_relative(order):
    order.add_item("P004", 10)
    assert order.update_item("P004", "5 more")["quantity"] == 15
    assert order.update_item("P004", "2 kam")["quantity"] == 13


def test_update_validates_stock(order):
    order.add_item("P008", 4)
    r = order.update_item("P008", 20)
    assert r["status"] == os_.EXCEEDS_STOCK and order.lines["P008"].quantity == 4


def test_update_not_in_order(order):
    assert order.update_item("P004", 5)["status"] == os_.NOT_IN_ORDER


def test_remove_item(order):
    order.add_item("P004", 10)
    order.add_item("P006", 2)
    r = order.remove_item("P004")
    assert r["ok"] and list(order.lines) == ["P006"] and order.total_value_inr == 336.0
    assert order.remove_item("P004")["status"] == os_.NOT_IN_ORDER


def test_remove_by_name_unique_in_cart(order):
    order.add_item("P001", 4)
    r = order.remove_item("Parachute coconut oil")   # ambiguous in the catalogue, unique in the cart
    assert r["ok"] and not order.lines


# --- read-back and confirm ----------------------------------------------------------
def test_confirm_requires_read_back(order):
    order.add_item("P004", 10)
    assert order.confirm(persist=False)["status"] == os_.NOT_READ_BACK
    assert order.status == os_.DRAFT


def test_change_after_read_back_blocks_confirm(order):
    order.add_item("P004", 10)
    order.summary()
    assert order.status == os_.READ_BACK
    order.update_item("P004", 12)
    assert order.status == os_.DRAFT
    assert order.confirm(persist=False)["status"] == os_.CHANGED_SINCE_READ_BACK
    order.summary()
    assert order.confirm(persist=False)["ok"]


def test_empty_order(order):
    assert order.summary()["status"] == os_.EMPTY_ORDER
    assert order.confirm()["status"] == os_.EMPTY_ORDER


def test_read_back_text(order):
    order.add_item("P004", 10)
    order.add_item("P006", 2)
    text = order.summary()["read_back_text"]
    assert "10 x Parachute Advansed Jasmine 200 ml at ₹96 = ₹960" in text
    assert "Total ₹1,296 (2 items)" in text


def test_confirm_saves_order(order, conn):
    order.add_item("P004", 10, source="REPLENISHMENT")
    order.add_item("P020", 3, source="CROSS_SELL")
    order.summary()
    r = order.confirm()
    assert r["ok"] and order.status == os_.CONFIRMED
    assert r["order_id"].startswith("ORD-20261120-")
    rec = r["record"]
    assert rec["confirmation_status"] == "CONFIRMED" and rec["total_value_inr"] == 960 + 600
    assert rec["retailer"]["retailer_name"] and rec["distributor_id"] == "D001"
    saved = os_.get_saved_order(r["order_id"], conn)
    assert saved["total_value_inr"] == 1560 and [i["source"] for i in saved["items"]] == ["REPLENISHMENT",
                                                                                          "CROSS_SELL"]
    conn.execute("DELETE FROM orders WHERE order_id = ?", [r["order_id"]])
    conn.commit()


def test_confirmed_order_is_locked(order):
    order.add_item("P004", 10)
    order.summary()
    order.confirm(persist=False)
    for r in (order.add_item("P006", 1), order.update_item("P004", 2), order.remove_item("P004"), order.cancel()):
        assert r["status"] == os_.ORDER_LOCKED
    assert order.confirm(persist=False)["ok"]                          # idempotent


def test_confirm_rechecks_stock(order, conn):
    order.add_item("P004", 100)
    order.summary()
    conn.execute("UPDATE inventory SET available_stock_units = 50 WHERE distributor_id='D001' AND sku_id='P004'")
    r = order.confirm(persist=False)
    assert r["status"] == os_.EXCEEDS_STOCK and r["short"][0]["available"] == 50
    assert order.status == os_.DRAFT


def test_cancel(order):
    order.add_item("P004", 10)
    r = order.cancel("Retailer not interested")
    assert r["ok"] and order.status == os_.CANCELLED
    assert order.add_item("P006", 1)["status"] == os_.ORDER_LOCKED


# --- UI events and cross-sell support ------------------------------------------------
def test_listeners_get_cart_updates(order):
    seen = []
    order.on_change(seen.append)
    order.add_item("P004", 10)
    order.add_item("P008", 50)                                       # rejected: no event
    order.update_item("P004", 12)
    order.summary()
    assert [s["status"] for s in seen] == ["DRAFT", "DRAFT", "READ_BACK"]
    assert seen[1]["items"][0]["quantity_units"] == 12


def test_core_item_count(order):
    order.add_item("P004", 10, source="REPLENISHMENT")
    order.add_item("P020", 2, source="CROSS_SELL")
    assert order.core_item_count == 1


def test_events_audit_trail(order):
    order.add_item("P004", 10)
    order.add_item("P008", 50)
    assert [(e["action"], e["status"]) for e in order.events] == [("add_item", "OK"),
                                                                    ("add_item", "EXCEEDS_STOCK")]
