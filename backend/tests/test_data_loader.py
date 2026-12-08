import sqlite3

import pandas as pd
import pytest

from app import config
from app.data_loader import DataLoadError, derive_stock_status, load, parse_calling_window, parse_pack_size
from app.db import get_connection


# --- helpers ---------------------------------------------------------------
@pytest.mark.parametrize("text,expected", [
    ("500 ml", (500, "ml")), ("1 litre", (1000, "ml")), ("5 litre", (5000, "ml")),
    ("1 kg", (1000, "g")), ("40 g", (40, "g")), ("340g", (340, "g")), ("abc", (None, None)),
])
def test_parse_pack_size(text, expected):
    assert parse_pack_size(text) == expected


def test_parse_calling_window():
    assert parse_calling_window("15:00-17:00") == ("15:00", "17:00")
    assert parse_calling_window("9:30 - 11:00") == ("09:30", "11:00")
    assert parse_calling_window("evening") == (None, None)


@pytest.mark.parametrize("units,status", [(0, "Out of stock"), (1, "Low stock"), (15, "Low stock"), (16, "Available")])
def test_derive_stock_status(units, status):
    assert derive_stock_status(units) == status


# --- real workbook ---------------------------------------------------------
def test_counts_and_as_of(loaded):
    assert loaded.as_of_date == "2026-11-20"
    c = loaded.counts
    assert (c["retailers"], c["products"], c["purchase_history"], c["inventory"],
            c["retailer_preferences"], c["call_scenarios"], c["distributors"]) == (100, 20, 1000, 200, 100, 19, 10)


def test_no_fk_violations_and_every_retailer_has_stock_rows(conn):
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    missing = conn.execute("""
        SELECT COUNT(*) FROM retailers r CROSS JOIN products p
        LEFT JOIN inventory i ON i.distributor_id = r.distributor_id AND i.sku_id = p.sku_id
        WHERE i.sku_id IS NULL""").fetchone()[0]
    assert missing == 0


def test_derived_columns(conn):
    p = dict(conn.execute("SELECT * FROM products WHERE sku_id='P003'").fetchone())
    assert (p["pack_size_value"], p["pack_size_unit"], p["display_name"]) == (1000, "ml", "Parachute Coconut Oil 1 litre")
    pref = dict(conn.execute("SELECT * FROM retailer_preferences WHERE retailer_id='R001'").fetchone())
    assert (pref["calling_window_start"], pref["calling_window_end"], pref["do_not_call"]) == ("15:00", "17:00", 1)
    assert conn.execute("SELECT SUM(is_rural) FROM retailers").fetchone()[0] == 12


def test_known_findings_reported(loaded):
    checks = {i.check_name for i in loaded.report.issues}
    assert {"readme_count_mismatch", "sample_retailer_dnc", "duplicate_names", "as_of_date",
            "multi_pack_products", "no_box_conversion", "history_exceeds_stock"} <= checks
    assert not loaded.report.by_severity("ERROR")


def test_reload_keeps_operational_data(loaded, tmp_path):
    db = tmp_path / "keep.db"
    load(config.EXCEL_PATH, db, write_report=False)
    c = get_connection(db)
    c.execute("INSERT INTO orders (order_id, retailer_id, distributor_id, total_value_inr, confirmation_status, "
              "created_at) VALUES ('ORD-1','R002','D001',100,'CONFIRMED','now')")
    c.commit()
    c.close()
    load(config.EXCEL_PATH, db, write_report=False)  # normal reload
    c = get_connection(db)
    assert c.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    c.close()
    load(config.EXCEL_PATH, db, reset=True, write_report=False)  # --reset wipes it
    c = get_connection(db)
    assert c.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    c.close()


def test_missing_workbook_raises(tmp_path):
    with pytest.raises(DataLoadError):
        load(tmp_path / "nope.xlsx", tmp_path / "x.db", write_report=False)


@pytest.mark.parametrize("reset", [False, True])
def test_failed_reload_preserves_previous_snapshot(tmp_path, monkeypatch, reset):
    from app import data_loader

    db = tmp_path / "reload.db"
    load(config.EXCEL_PATH, db, write_report=False)
    conn = get_connection(db)
    try:
        with conn:
            conn.execute("INSERT INTO orders (order_id, retailer_id, distributor_id, total_value_inr, "
                         "confirmation_status, created_at) VALUES ('ORD-1','R002','D001',100,'CONFIRMED','now')")
            conn.execute("UPDATE products SET product_name = 'Previous snapshot' WHERE sku_id = 'P001'")
        write_table = data_loader._write_table

        def fail_during_import(connection, table, frame, columns):
            write_table(connection, table, frame, columns)
            if table == "inventory":
                raise sqlite3.IntegrityError("simulated import failure")

        monkeypatch.setattr(data_loader, "_write_table", fail_during_import)
        with pytest.raises(sqlite3.IntegrityError, match="simulated import failure"):
            load(config.EXCEL_PATH, db, reset=reset, write_report=False)
        assert conn.execute("SELECT product_name FROM products WHERE sku_id = 'P001'").fetchone()[0] == "Previous snapshot"
        assert conn.execute("SELECT order_id FROM orders").fetchone()[0] == "ORD-1"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


# --- messy workbook: proves cleaning and repair rules ----------------------
@pytest.fixture()
def messy_result(tmp_path):
    sheets = pd.read_excel(config.EXCEL_PATH, sheet_name=None)

    rm = sheets["Retailer_Master"].rename(columns={"Retailer_ID": " retailer id "})  # header variant
    sheets["Retailer_Master"] = rm

    pm = sheets["Product_Master"]
    sheets["Product_Master"] = pd.concat([pm, pm.iloc[[0]]], ignore_index=True)  # exact duplicate

    ph = sheets["Purchase_History"].copy()
    ph.loc[0, "Retailer_ID"] = " r001 "  # whitespace + lower case
    extra = ph.iloc[[1]].copy()
    extra["Transaction_ID"], extra["SKU_ID"] = "T99999", "P999"  # unknown SKU
    older = ph.iloc[[2]].copy()
    older["Transaction_ID"], older["Order_Date"] = "T99998", "2026-09-01"  # duplicate pair, older
    older["Days_Since_Last_Order"] = 80
    ph.loc[3, "Days_Since_Last_Order"] = 999  # inconsistent with Order_Date
    sheets["Purchase_History"] = pd.concat([ph, extra, older], ignore_index=True)

    di = sheets["Distributor_Inventory"].copy()
    di.loc[0, "Available_Stock_Units"] = -5  # negative
    di.loc[1, "Stock_Status"] = "Out of stock"  # wrong label (91 units)
    di = di[~((di.Distributor_ID == "D001") & (di.SKU_ID == "P020"))]  # gap
    sheets["Distributor_Inventory"] = di

    rp = sheets["Retailer_Preferences"].copy()
    rp.loc[1, "Do_Not_Call_Flag"] = "maybe"
    rp.loc[2, "Preferred_Language"] = "English"  # mismatch with master (Hindi)
    rp.loc[3, "Preferred_Calling_Window"] = "evening"
    rp.loc[4, "Preferred_Brands"] = "nihar, PARACHUTE, Dabur"
    sheets["Retailer_Preferences"] = rp.drop(index=5)  # R006 missing preferences

    path = tmp_path / "messy.xlsx"
    with pd.ExcelWriter(path) as w:
        for name, df in sheets.items():
            df.to_excel(w, sheet_name=name, index=False)
    return load(path, tmp_path / "messy.db", write_report=False)


def test_messy_workbook_is_repaired(messy_result):
    checks = {i.check_name for i in messy_result.report.issues}
    assert {"duplicate_rows", "orphan_history", "duplicate_key", "days_since_inconsistent", "below_minimum",
            "stock_status_mismatch", "inventory_gaps", "dnc_unreadable", "language_mismatch",
            "calling_window_unparsed", "unknown_brands", "missing_preferences"} <= checks

    c = get_connection(messy_result.db_path)
    q = lambda sql: c.execute(sql).fetchone()[0]  # noqa: E731
    assert q("SELECT COUNT(*) FROM products") == 20
    assert q("SELECT COUNT(*) FROM purchase_history WHERE sku_id='P999'") == 0
    assert q("SELECT COUNT(*) FROM purchase_history WHERE transaction_id='T00001' AND retailer_id='R001'") == 1
    assert q("SELECT transaction_id FROM purchase_history WHERE retailer_id='R001' AND sku_id="
             "(SELECT sku_id FROM purchase_history WHERE transaction_id='T00003')") == "T00003"
    assert q("SELECT days_since_last_order FROM purchase_history WHERE transaction_id='T00004'") == 32
    assert q("SELECT available_stock_units FROM inventory WHERE distributor_id='D001' AND sku_id='P001'") == 0
    assert q("SELECT stock_status FROM inventory WHERE distributor_id='D001' AND sku_id='P002'") == "Available"
    assert q("SELECT stock_status FROM inventory WHERE distributor_id='D001' AND sku_id='P020'") == "Out of stock"
    assert q("SELECT do_not_call FROM retailer_preferences WHERE retailer_id='R002'") == 1
    assert q("SELECT preferred_language FROM retailers WHERE retailer_id='R003'") == "English"
    assert q("SELECT preferred_brands FROM retailer_preferences WHERE retailer_id='R005'") == "Nihar, Parachute"
    assert q("SELECT COUNT(*) FROM retailer_preferences WHERE retailer_id='R006'") == 1
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    c.close()
