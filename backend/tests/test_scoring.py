from datetime import datetime

import pytest

from app import repository as repo
from app import scoring as s

NOW = datetime(2026, 11, 20, 16, 0)


# --- 3. How much ------------------------------------------------------------
def test_suggest_quantity_formula():
    # need = 9 * 42/30 = 12.6 ; base = round(0.6*12.6 + 0.4*9) = round(11.16) = 11
    q = s.suggest_quantity(9, 9, 42, available_stock=38)
    assert (q["suggested_qty"], q["need_qty"], q["flags"]) == (11, 12.6, [])


def test_suggest_quantity_caps_and_moq():
    assert s.suggest_quantity(30, 30, 30, available_stock=7)["suggested_qty"] == 7
    assert "CAPPED_BY_STOCK" in s.suggest_quantity(30, 30, 30, available_stock=7)["flags"]
    assert s.suggest_quantity(1, 1, 5, available_stock=50, moq=6)["flags"] == ["RAISED_TO_MOQ"]
    oos = s.suggest_quantity(10, 10, 30, available_stock=0)
    assert oos["suggested_qty"] == 0 and oos["flags"] == ["OUT_OF_STOCK"]


# --- 2. What to recommend ---------------------------------------------------
def test_recommendations_are_in_stock_and_within_stock(conn):
    for rid in [r["retailer_id"] for r in repo.list_retailers(conn=conn)]:
        recs = s.recommend_skus(rid, conn=conn)
        assert s.MIN_CORE_RECS <= len(recs["recommendations"]) <= s.MAX_CORE_RECS + 1
        for r in recs["recommendations"]:
            assert 0 < r["suggested_qty"] <= r["available_stock_units"]
            assert r["reasons"]


def test_out_of_stock_regulars_never_recommended(conn):
    recs = s.recommend_skus("R011", conn=conn)  # D002: P017 and P009 out of stock
    assert {"P017", "P009"} == {u["sku_id"] for u in recs["unavailable_regulars"]}
    assert not {"P017", "P009"} & {r["sku_id"] for r in recs["recommendations"]}


def test_due_items_ranked_first(conn):
    recs = s.recommend_skus("R002", conn=conn)["recommendations"]
    assert all(r["is_due"] for r in recs)
    assert [r["score"] for r in recs] == sorted((r["score"] for r in recs), reverse=True)


def test_flagged_replenishment_always_included(conn):
    recs = s.recommend_skus("R005", conn=conn)["recommendations"]  # 'Saffola Gold replenishment'
    assert "P006" in {r["sku_id"] for r in recs}


def test_days_elapsed_increases_urgency(conn):
    base = {r["sku_id"]: r["due_ratio"] for r in s.score_history("R002", conn=conn)}
    later = {r["sku_id"]: r["due_ratio"] for r in s.score_history("R002", days_elapsed=10, conn=conn)}
    assert all(later[k] > base[k] for k in base)


# --- 4. Cross-sell / upsell -------------------------------------------------
@pytest.mark.parametrize("text,kind,skus", [
    ("Saffola Gold replenishment", "replenishment", ["P006", "P007"]),
    ("Livon / Set Wet personal care cross-sell", "cross_sell", ["P012", "P013", "P014", "P015"]),
    ("Saffola Oats cross-sell", "cross_sell", ["P009", "P010"]),
    ("Parachute 200 ml to 500 ml trade-up", "trade_up", ["P001"]),
    ("No clear opportunity", "none", []),
])
def test_parse_opportunity(conn, text, kind, skus):
    opp = s.parse_opportunity(text, repo.list_products(conn=conn))
    assert opp["type"] == kind and opp["sku_ids"] == skus


def test_cross_sell_rules(conn):
    retailer_id = "R003"  # Livon / Set Wet cross-sell flagged
    bought = {h["sku_id"] for h in repo.get_purchase_history(retailer_id, conn)}
    bought_lines = {h["product_name"] for h in repo.get_purchase_history(retailer_id, conn)}
    xs = s.cross_sell_candidates(retailer_id, conn=conn)
    assert 0 < len(xs) <= s.MAX_CROSS_SELL_OFFERS
    assert xs[0]["components"]["explicit"] == 1.0
    for x in xs:
        assert x["sku_id"] not in bought
        assert x["display_name"].rsplit(" ", 2)[0] not in bought_lines or x["sku_id"] not in bought
        assert x["score"] >= s.XSELL_MIN_SCORE
        assert 0 < x["suggested_trial_qty"] <= x["available_stock_units"]


def test_cross_sell_excludes_other_packs_of_bought_lines(conn):
    lines = {h["product_name"] for h in repo.get_purchase_history("R002", conn)}
    for x in s.cross_sell_candidates("R002", limit=20, conn=conn):
        assert repo.get_product(x["sku_id"], conn)["product_name"] not in lines


def test_flagged_trade_up(conn):
    up = s.upsell_candidates("R011", conn=conn)  # 'Parachute 200 ml to 500 ml trade-up'
    assert up[0]["flagged"] and (up[0]["from_sku_id"], up[0]["sku_id"]) == ("P002", "P001")
    assert up[0]["unit_saving_pct"] > 0


@pytest.mark.parametrize("kwargs,allowed", [
    (dict(core_items_in_order=0, offers_made=0), False),
    (dict(core_items_in_order=2, offers_made=0), True),
    (dict(core_items_in_order=2, offers_made=2), False),
    (dict(core_items_in_order=2, offers_made=0, retailer_mood="busy"), False),
    (dict(core_items_in_order=2, offers_made=1, declined_skus={"P013"}, sku_id="P013"), False),
])
def test_cross_sell_gate(kwargs, allowed):
    assert s.cross_sell_allowed(**kwargs)["allowed"] is allowed


# --- 5. Escalation -----------------------------------------------------------
@pytest.mark.parametrize("kwargs,kind", [
    (dict(), None),
    (dict(human_requested=True), "HUMAN_REQUEST"),             # CS10
    (dict(complaint=True), "COMPLAINT"),                       # CS06
    (dict(discount_or_credit_request=True), "COMMERCIAL_TERMS"),  # CS08
    (dict(failed_turns=3), "UNDERSTANDING_FAILURE"),           # CS18
    (dict(failed_turns=2), None),
    (dict(complaint=True, abusive=True), "ABUSIVE"),           # priority order
])
def test_escalation_decision(kwargs, kind):
    d = s.escalation_decision(**kwargs)
    assert d["type"] == kind and d["escalate"] is (kind is not None)


def test_unusual_quantity():
    assert s.unusual_quantity(40, 10)["unusual"] is True
    assert s.unusual_quantity(25, 10)["unusual"] is False
    assert s.unusual_quantity(5, 0)["unusual"] is False


# --- 1. When to call ----------------------------------------------------------
def test_call_list_excludes_dnc_and_is_sorted(conn):
    cl = s.daily_call_list(now=NOW, conn=conn)
    ids = {r["retailer_id"] for r in cl}
    assert not {"R001", "R025", "R082"} & ids
    assert all(r["eligible"] for r in cl)
    assert [r["score"] for r in cl] == sorted((r["score"] for r in cl), reverse=True)
    assert [r["rank"] for r in cl] == list(range(1, len(cl) + 1))
    assert 30 <= len(cl) <= 60


def test_eligibility_rules(conn):
    for r in s.daily_call_list(now=NOW, include_ineligible=True, conn=conn):
        if r["do_not_call"]:
            assert not r["eligible"] and r["reasons"][0]["code"] == "DO_NOT_CALL"
            continue
        expected = r["due_ratio"] >= s.CALL_DUE_THRESHOLD or r["lapsed_sku_share"] >= s.CALL_LAPSE_THRESHOLD
        assert r["eligible"] is expected


@pytest.mark.parametrize("hour,status,call_at", [
    (16, "IN_WINDOW", "16:00"), (11, "LATER_TODAY", "15:00"), (18, "NEXT_DAY", "15:00"),
])
def test_calling_window(hour, status, call_at):
    w = s._window_status("15:00", "17:00", datetime(2026, 11, 20, hour, 0))
    assert w["status"] == status and w["call_at"][11:16] == call_at


def test_pending_callback_makes_retailer_eligible(conn):
    rid = "R005"  # not due on its own
    assert not any(r["retailer_id"] == rid for r in s.daily_call_list(now=NOW, conn=conn))
    conn.execute("INSERT INTO callbacks (callback_id, retailer_id, requested_time, reason, created_at) "
                 "VALUES ('CB-T', ?, ?, 'Busy, call after 5 PM', 'now')", [rid, "2026-11-20T15:00"])
    row = next(r for r in s.daily_call_list(now=NOW, conn=conn) if r["retailer_id"] == rid)
    assert row["eligible"] and row["reasons"][0]["code"] == "CALLBACK_DUE"
    conn.rollback()


def test_dnc_request_removes_retailer(conn):
    top = s.daily_call_list(now=NOW, conn=conn)[0]["retailer_id"]
    conn.execute("INSERT INTO dnc_requests (retailer_id, created_at) VALUES (?, 'now')", [top])  # CS16
    assert top not in {r["retailer_id"] for r in s.daily_call_list(now=NOW, conn=conn)}
    conn.rollback()


# --- Call plan ---------------------------------------------------------------
def test_build_call_plan(conn):
    plan = s.build_call_plan("R011", now=NOW, conn=conn)
    assert plan["can_call"] and plan["priority"]["eligible"]
    assert plan["as_of_date"] == "2026-11-20"
    assert plan["core_recommendations"] and plan["upsell"]
    assert plan["suggested_order_value_inr"] == pytest.approx(
        sum(r["suggested_qty"] * r["billing_price_inr"] for r in plan["core_recommendations"]))


def test_build_call_plan_for_dnc_retailer(conn):
    plan = s.build_call_plan("R001", now=NOW, conn=conn)
    assert plan["can_call"] is False and plan["priority"]["eligible"] is False
