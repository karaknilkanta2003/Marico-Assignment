"""Agent tools and call session. Each test gets its own copy of the loaded database."""
import shutil
from datetime import datetime

import pytest

from app import scoring
from app.db import get_connection
from app.tools import TOOL_DECLARATIONS, TOOL_NAMES, CallSession, parse_callback_time

NOW = datetime(2026, 11, 20, 17, 5)


@pytest.fixture()
def db(loaded, tmp_path):
    path = tmp_path / "call.db"
    shutil.copy(loaded.db_path, path)
    return path


@pytest.fixture()
def call(db):
    return CallSession("R002", db_path=db, clock=lambda: NOW)


def rows(db, sql, args=()):
    c = get_connection(db)
    try:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()


def confirmed(call):
    assert call.handle("confirm_identity", {"is_correct_retailer": True})["ok"]
    return call


# --- declarations -------------------------------------------------------------
def test_every_declared_tool_has_a_handler(call):
    assert len(TOOL_NAMES) == len(set(TOOL_NAMES)) == 20
    for d in TOOL_DECLARATIONS:
        assert callable(getattr(call, f"tool_{d['name']}"))
        assert d["description"] and d["parameters_json_schema"]["type"] == "object"


def test_gemini_declarations_build():
    from app.tools import gemini_function_declarations
    decls = gemini_function_declarations()
    assert [d.name for d in decls] == TOOL_NAMES


def test_session_binds_retailer(call):
    assert (call.retailer_id, call.distributor_id, call.language, call.can_call) == ("R002", "D001", "Hindi", True)


def test_dnc_retailer_cannot_be_called(db):
    assert CallSession("R001", db_path=db, clock=lambda: NOW).can_call is False


# --- identity / privacy (CS15) ----------------------------------------------------
def test_history_blocked_until_identity_confirmed(call):
    r = call.handle("get_recommendations")
    assert r["status"] == "IDENTITY_NOT_CONFIRMED" and "recommendations" not in r
    assert call.handle("add_to_order", {"sku_id": "P004", "quantity": "5"})["status"] == "IDENTITY_NOT_CONFIRMED"


def test_wrong_person_gets_nothing(call, db):
    call.handle("confirm_identity", {"is_correct_retailer": False})
    for name, args in [("get_recommendations", {}), ("add_to_order", {"sku_id": "P004", "quantity": "5"}),
                       ("get_order_summary", {})]:
        r = call.handle(name, args)
        assert r["status"] == "WRONG_PERSON" and "recommendations" not in r and "order" not in r
    assert call.handle("end_call", {"outcome": "WRONG_PERSON"})["outcome"] == "WRONG_PERSON"
    assert rows(db, "SELECT outcome FROM call_logs")[0]["outcome"] == "WRONG_PERSON"


# --- recommendations, search, stock ----------------------------------------------------
def test_recommendations(call):
    r = confirmed(call).handle("get_recommendations")
    assert r["ok"] and 3 <= len(r["recommendations"]) <= 6
    assert all(x["suggested_qty"] <= x["available_stock_units"] for x in r["recommendations"])


def test_search_ambiguous_and_found(call):
    amb = call.handle("search_product", {"query": "Parachute small bottle"})
    assert amb["status"] == "AMBIGUOUS" and amb["needs"] == "pack_size"
    ok = call.handle("search_product", {"query": "Saffola Gold 1 litre"})
    assert ok["status"] == "OK" and ok["matches"][0]["sku_id"] == "P006"
    assert "available_stock_units" in ok["matches"][0]
    assert call.handle("search_product", {"query": "Colgate"})["status"] == "NOT_FOUND"


def test_check_stock_out_of_stock_offers_alternative(call):                 # CS03
    r = call.handle("check_stock", {"sku_id": "P012"})                       # Livon Serum 100 ml: 0 at D001
    assert r["in_stock"] is False and r["alternatives"][0]["sku_id"] == "P013"
    assert all(a["available_stock_units"] > 0 for a in r["alternatives"])


def test_product_info_has_price(call):
    p = call.handle("get_product_info", {"sku_id": "p004"})["product"]
    assert (p["sku_id"], p["billing_price_inr"]) == ("P004", 96.0)


# --- order flow ----------------------------------------------------------------------------
def test_full_order_flow_saves_order_and_call_log(call, db):                # CS01
    confirmed(call)
    assert call.handle("add_to_order", {"sku_id": "P004", "quantity": "10", "source": "REPLENISHMENT"})["ok"]
    assert call.handle("update_order_item", {"sku_id": "P004", "quantity": "15 kar do"})["quantity"] == 15  # CS04
    assert call.handle("confirm_order", {"retailer_said_yes": True})["status"] == "NOT_READ_BACK"
    summary = call.handle("get_order_summary")
    assert "15 x Parachute Advansed Jasmine 200 ml" in summary["read_back_text"]
    assert call.handle("confirm_order", {"retailer_said_yes": False})["status"] == "NEEDS_EXPLICIT_YES"
    res = call.handle("confirm_order", {"retailer_said_yes": True})
    assert res["ok"] and res["record"]["items"][0]["quantity_units"] == 15
    assert call.handle("end_call", {"outcome": "ORDERED"})["outcome"] == "ORDERED"
    saved = rows(db, "SELECT * FROM orders")
    assert len(saved) == 1 and saved[0]["total_value_inr"] == 15 * 96 and saved[0]["call_id"] == call.call_id
    log = rows(db, "SELECT * FROM call_logs")[0]
    assert log["outcome"] == "ORDERED" and "add_to_order" in log["tool_events"]


def test_exceeding_stock_never_enters_order(call):                          # CS13
    confirmed(call)
    r = call.handle("add_to_order", {"sku_id": "P008", "quantity": "10"})
    assert r["status"] == "EXCEEDS_STOCK" and r["available"] == 6 and not call.order.lines


def test_out_of_stock_add_returns_alternatives(call):
    r = confirmed(call).handle("add_to_order", {"sku_id": "P012", "quantity": "5"})
    assert r["status"] == "OUT_OF_STOCK" and r["alternatives"]


def test_box_quantity_asks_for_pieces(call):                                # CS07
    r = confirmed(call).handle("add_to_order", {"sku_id": "P014", "quantity": "2", "unit": "box"})
    assert r["status"] == "NEEDS_CLARIFICATION" and r["reason"] == "BOX_UNIT" and not call.order.lines


def test_vague_quantity_asks(call):                                         # CS11
    r = confirmed(call).handle("add_to_order", {"sku_id": "P005", "quantity": "a few more than last time"})
    assert r["status"] == "NEEDS_CLARIFICATION" and not call.order.lines


def test_end_ordered_without_confirmation_is_refused(call, db):
    confirmed(call).handle("add_to_order", {"sku_id": "P004", "quantity": "10"})
    assert call.handle("end_call", {"outcome": "ORDERED"})["status"] == "ORDER_NOT_CONFIRMED"
    assert call.handle("end_call", {"outcome": "NOT_INTERESTED"})["outcome"] == "NOT_INTERESTED"
    assert call.order.status == "CANCELLED" and rows(db, "SELECT * FROM orders") == []


def test_confirmation_after_edit_requires_fresh_summary(call, db):
    confirmed(call).handle("add_to_order", {"sku_id": "P004", "quantity": "10"})
    assert call.handle("get_order_summary")["ok"]
    assert call.handle("add_to_order", {"sku_id": "P002", "quantity": "10"})["ok"]
    rejected = call.handle("confirm_order", {"retailer_said_yes": True})
    assert rejected["status"] == "CHANGED_SINCE_READ_BACK"
    assert rejected["next_tool"] == {"name": "get_order_summary", "args": {}}
    assert rows(db, "SELECT * FROM orders") == []
    next_tool = rejected["next_tool"]
    summary = call.handle(next_tool["name"], next_tool["args"])
    assert {item["sku_id"] for item in summary["order"]["items"]} == {"P004", "P002"}
    assert call.handle("confirm_order", {"retailer_said_yes": True})["ok"]
    assert len(rows(db, "SELECT * FROM orders")) == 1


# --- cross-sell -------------------------------------------------------------------------------
def test_cross_sell_only_after_core_item_and_max_two(call):                # CS14
    confirmed(call)
    assert call.handle("get_cross_sell_offer")["allowed"] is False
    call.handle("add_to_order", {"sku_id": "P004", "quantity": "5", "source": "REPLENISHMENT"})
    first = call.handle("get_cross_sell_offer")
    assert first["allowed"] and first["offer"]["sku_id"] not in call.order.lines
    call.handle("record_offer_response", {"sku_id": first["offer"]["sku_id"], "accepted": False})
    second = call.handle("get_cross_sell_offer")
    if second["allowed"]:
        assert second["offer"]["sku_id"] != first["offer"]["sku_id"]
    assert call.handle("get_cross_sell_offer")["allowed"] is False


def test_no_cross_sell_when_busy_or_complaining(call):
    confirmed(call).handle("add_to_order", {"sku_id": "P004", "quantity": "5", "source": "REPLENISHMENT"})
    call.handle("log_complaint", {"issue": "last order short by 5"})
    assert call.handle("get_cross_sell_offer", {"retailer_mood": "complaining"})["allowed"] is False


def test_accepted_offer_is_tracked(call):
    confirmed(call).handle("add_to_order", {"sku_id": "P004", "quantity": "5", "source": "REPLENISHMENT"})
    offer = call.handle("get_cross_sell_offer")["offer"]
    call.handle("add_to_order", {"sku_id": offer["sku_id"], "quantity": str(offer["suggested_trial_qty"]),
                                 "source": offer["offer_type"]})
    assert offer["sku_id"] in call.call_log()["cross_sell_accepted"]


# --- callbacks, complaints, escalation, DNC, insight ----------------------------------------------
@pytest.mark.parametrize("said,expected", [
    ("after 5 PM", "2026-11-21T17:00"),          # 17:05 now, so 5 PM is tomorrow
    ("kal subah 10 baje", "2026-11-21T10:00"),
    ("shaam 7 baje", "2026-11-20T19:00"),
    ("ek ghante baad", "2026-11-20T18:05"),
    ("kal", "2026-11-21T17:00"),                 # no time: fallback below
])
def test_parse_callback_time(said, expected):
    assert parse_callback_time(said, NOW, datetime(2026, 11, 21, 17, 0))["iso"] == expected


def test_schedule_callback(call, db):                                       # CS02
    r = confirmed(call).handle("schedule_callback", {"preferred_time": "shaam 7 baje", "reason": "busy"})
    assert r["callback_at"] == "2026-11-20T19:00"
    call.handle("end_call", {"outcome": "CALLBACK"})
    cb = rows(db, "SELECT * FROM callbacks")
    assert len(cb) == 1 and cb[0]["status"] == "PENDING" and rows(db, "SELECT * FROM orders") == []


def test_complaint_logged_and_escalated(call, db):                          # CS06
    r = confirmed(call).handle("log_complaint", {"issue": "Last order came with wrong quantity"})
    assert r["ok"]
    assert rows(db, "SELECT issue FROM complaints")[0]["issue"].startswith("Last order")
    assert rows(db, "SELECT escalation_type FROM escalations")[0]["escalation_type"] == "COMPLAINT"


@pytest.mark.parametrize("kind", ["HUMAN_REQUEST", "COMMERCIAL_TERMS"])     # CS10, CS08
def test_escalations(call, db, kind):
    r = call.handle("escalate_to_human", {"reason_type": kind, "summary": "test"})
    assert r["escalation_type"] == kind and "discount" not in str(call.order.snapshot()).lower()
    assert rows(db, "SELECT escalation_type FROM escalations")[0]["escalation_type"] == kind


def test_do_not_call_removes_retailer_from_call_list(call, db):             # CS16
    call.handle("record_do_not_call", {"reason": "asked not to call"})
    c = get_connection(db)
    try:
        ids = {r["retailer_id"] for r in scoring.daily_call_list(now=NOW, include_ineligible=True, conn=c)
               if r["eligible"]}
    finally:
        c.close()
    assert "R002" not in ids
    assert CallSession("R002", db_path=db, clock=lambda: NOW).can_call is False


def test_market_insight(call, db):                                          # CS19
    call.handle("log_market_insight", {"insight": "Competitor running buy 2 get 1 on coconut oil"})
    call.handle("end_call", {"outcome": "NO_ORDER"})
    assert len(rows(db, "SELECT * FROM market_insights")) == 1 and rows(db, "SELECT * FROM orders") == []


def test_unclear_input_escalates_after_three(call):                        # CS18
    flags = [call.handle("note_unclear_input", {"what": "qty"})["should_escalate"] for _ in range(3)]
    assert flags == [False, False, True]


def test_successful_add_resets_unclear_counter(call):
    confirmed(call)
    call.handle("note_unclear_input", {})
    call.handle("note_unclear_input", {})
    call.handle("add_to_order", {"sku_id": "P004", "quantity": "5"})
    assert call.handle("note_unclear_input", {})["should_escalate"] is False


def test_switch_language(call):                                             # CS05
    confirmed(call).handle("add_to_order", {"sku_id": "P004", "quantity": "5"})
    call.handle("switch_language", {"language": "english"})
    assert call.language == "English" and call.order.language == "English"
    assert call.call_log()["languages_used"] == ["Hindi", "English"] and "P004" in call.order.lines


# --- robustness -----------------------------------------------------------------------------------
def test_unknown_tool_bad_args_and_extra_args(call):
    assert call.handle("give_discount", {})["status"] == "UNKNOWN_TOOL"
    assert call.handle("check_stock", {})["status"] == "BAD_ARGUMENTS"
    assert call.handle("check_stock", {"sku_id": "P004", "extra": 1})["ok"]


def test_no_tools_after_call_ended(call):
    call.handle("end_call", {"outcome": "NOT_INTERESTED"})
    assert call.handle("check_stock", {"sku_id": "P004"})["status"] == "CALL_ENDED"


def test_events_are_emitted(call):
    events = []
    call.on_event(events.append)
    confirmed(call).handle("add_to_order", {"sku_id": "P004", "quantity": "5"})
    call.handle("end_call", {"outcome": "NO_ORDER"})
    types = [e["type"] for e in events]
    assert types[0] == "tool_event" and "cart_update" in types and types[-1] == "call_end"
