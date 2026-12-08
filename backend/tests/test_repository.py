import pytest

from app import repository as repo


def test_get_retailer_merges_preferences(conn):
    r = repo.get_retailer(" r002 ", conn)
    assert r["retailer_name"] == "Modern Kirana Store"
    assert r["distributor_id"] == "D001"
    assert r["preferred_brands"] == ["Livon", "Parachute"]
    assert r["language_code"] == "hi-IN"
    assert r["do_not_call"] is False
    assert repo.get_retailer("R404", conn) is None


def test_identify_by_contact_and_dnc(conn):
    assert repo.find_retailer_by_contact("test-0005", conn)["retailer_id"] == "R005"
    assert repo.is_do_not_call("R001", conn) is True
    assert repo.is_do_not_call("R002", conn) is False
    assert len(repo.list_retailers(include_dnc=False, conn=conn)) == 97


def test_dnc_request_captured_on_call_is_respected(conn):
    conn.execute("INSERT INTO dnc_requests (retailer_id, created_at) VALUES ('R003', 'now')")
    assert repo.is_do_not_call("R003", conn) is True
    conn.rollback()


def test_stock_uses_mapped_distributor(conn):
    s = repo.get_stock_for_retailer("R001", "P012", conn)  # R001 -> D001, P012 out of stock there
    assert (s["distributor_id"], s["available_stock_units"], s["in_stock"]) == ("D001", 0, False)
    assert repo.get_stock("D001", "P001", conn)["available_stock_units"] == 134
    missing = repo.get_stock("D001", "P999", conn)
    assert missing["stock_status"] == "Out of stock" and missing["in_stock"] is False


def test_purchase_history_context(conn):
    ctx = repo.get_retailer_context("R002", conn)
    assert ctx["as_of_date"] == "2026-11-20"
    assert len(ctx["purchase_history"]) == 10
    first = ctx["purchase_history"][0]
    assert {"billing_price_inr", "available_stock_units", "stock_status", "display_name"} <= first.keys()
    values = [h["avg_monthly_qty"] * h["billing_price_inr"] for h in ctx["purchase_history"]]
    assert values == sorted(values, reverse=True)


@pytest.mark.parametrize("query,sku", [
    ("Parachute 500 ml", "P001"),
    ("parachoot 500ml", "P001"),
    ("saffola gold 1 litre", "P006"),
    ("nihar half litre", "P018"),
    ("set wet deo", "P015"),
    ("livon 50 ml", "P013"),
    ("Parachute 200 ml", "P002"),
])
def test_search_resolves(conn, query, sku):
    res = repo.search_products(query, conn=conn)
    assert res["ambiguous"] is False
    assert res["matches"][0]["sku_id"] == sku


@pytest.mark.parametrize("query,needs", [
    ("Set Wet Deodorant 500 ml", "pack_size"),
    ("Saffola Gold 500 g", "pack_size"),
    ("Parachute small bottle", "pack_size"),  # CS12
    ("Saffola Gold", "pack_size"),
    ("10 litre saffola gold", "pack_size"),   # 10 x 1 L or 2 x 5 L?
    ("Saffola 1 litre", "product"),           # Gold or Active
    ("coconut oil", "product"),
])
def test_search_flags_ambiguity(conn, query, needs):
    res = repo.search_products(query, conn=conn)
    assert res["ambiguous"] is True and res["needs"] == needs and res["message"]


def test_search_pack_size_does_not_override_named_product(conn):
    res = repo.search_products("Saffola Gold 500 g", conn=conn)
    assert {m["product_name"] for m in res["matches"]} == {"Saffola Gold"}


def test_search_small_hint_and_history_flag(conn):
    res = repo.search_products("Parachute small bottle", retailer_id="R001", conn=conn)
    assert res["matches"][0]["sku_id"] == "P002"
    assert res["matches"][0]["previously_bought"] is True


def test_search_no_match(conn):
    res = repo.search_products("xyz biscuit", conn=conn)
    assert res["matches"] == [] and res["needs"] == "product"


def test_scenarios_and_rules(conn):
    sc = repo.get_call_scenarios(conn)
    assert len(sc) == 19 and sc[0]["scenario_id"] == "CS01"
    assert "Order rule" in repo.get_data_rules(conn)
    assert repo.get_data_quality_issues("WARNING", conn)
