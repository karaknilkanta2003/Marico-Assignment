"""SQLite connection helpers and schema.

Two groups of tables:
* Master data   - rebuilt from the Excel workbook by data_loader on every load.
* Operational   - written by the agent at run time (orders, callbacks, ...).
                  Kept across reloads unless --reset is passed. They do not
                  declare foreign keys to master tables so master data can be
                  reloaded without touching captured orders.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import config

MASTER_TABLES = [
    # order matters for dropping (children first)
    "purchase_history",
    "inventory",
    "retailer_preferences",
    "retailers",
    "products",
    "distributors",
    "call_scenarios",
    "data_rules",
    "data_quality_issues",
    "metadata",
]

OPERATIONAL_TABLES = [
    "order_items",
    "orders",
    "callbacks",
    "escalations",
    "complaints",
    "market_insights",
    "dnc_requests",
    "call_logs",
]

MASTER_SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS data_rules (
    rule        TEXT PRIMARY KEY,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS data_quality_issues (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    check_name     TEXT NOT NULL,
    severity       TEXT NOT NULL CHECK (severity IN ('ERROR','WARNING','INFO')),
    sheet          TEXT,
    detail         TEXT NOT NULL,
    affected_count INTEGER DEFAULT 0,
    resolution     TEXT
);

CREATE TABLE IF NOT EXISTS distributors (
    distributor_id TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS products (
    sku_id            TEXT PRIMARY KEY,
    brand             TEXT NOT NULL,
    product_name      TEXT NOT NULL,
    pack_size         TEXT NOT NULL,
    pack_size_value   REAL,
    pack_size_unit    TEXT,           -- normalised: 'ml' or 'g'
    category          TEXT,
    mrp_inr           REAL,
    billing_price_inr REAL NOT NULL,
    selling_unit      TEXT,
    moq_units         INTEGER NOT NULL DEFAULT 1,
    display_name      TEXT NOT NULL   -- e.g. 'Parachute Coconut Oil 500 ml'
);

CREATE TABLE IF NOT EXISTS retailers (
    retailer_id                 TEXT PRIMARY KEY,
    retailer_name               TEXT NOT NULL,
    city                        TEXT,
    state                       TEXT,
    preferred_language          TEXT,
    outlet_type                 TEXT,
    retailer_segment            TEXT,
    is_rural                    INTEGER NOT NULL DEFAULT 0,
    distributor_id              TEXT NOT NULL REFERENCES distributors(distributor_id),
    synthetic_contact_id        TEXT UNIQUE,
    estimated_monthly_sales_inr REAL
);
CREATE INDEX IF NOT EXISTS ix_retailers_distributor ON retailers(distributor_id);

CREATE TABLE IF NOT EXISTS retailer_preferences (
    retailer_id              TEXT PRIMARY KEY REFERENCES retailers(retailer_id),
    preferred_calling_window TEXT,
    calling_window_start     TEXT,     -- 'HH:MM'
    calling_window_end       TEXT,     -- 'HH:MM'
    preferred_language       TEXT,
    preferred_brands         TEXT,     -- comma separated, canonical brand names
    purchase_frequency_days  INTEGER,
    typical_order_value_inr  REAL,
    cross_sell_opportunity   TEXT,
    do_not_call              INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS purchase_history (
    transaction_id        TEXT PRIMARY KEY,
    retailer_id           TEXT NOT NULL REFERENCES retailers(retailer_id),
    sku_id                TEXT NOT NULL REFERENCES products(sku_id),
    order_date            TEXT,
    last_order_qty        INTEGER NOT NULL,
    previous_order_qty    INTEGER,
    avg_monthly_qty       REAL NOT NULL,
    days_since_last_order INTEGER NOT NULL,
    UNIQUE (retailer_id, sku_id)
);
CREATE INDEX IF NOT EXISTS ix_history_retailer ON purchase_history(retailer_id);

CREATE TABLE IF NOT EXISTS inventory (
    distributor_id        TEXT NOT NULL REFERENCES distributors(distributor_id),
    sku_id                TEXT NOT NULL REFERENCES products(sku_id),
    available_stock_units INTEGER NOT NULL CHECK (available_stock_units >= 0),
    stock_status          TEXT NOT NULL,
    last_updated          TEXT,
    PRIMARY KEY (distributor_id, sku_id)
);

CREATE TABLE IF NOT EXISTS call_scenarios (
    scenario_id        TEXT PRIMARY KEY,
    scenario_name      TEXT,
    setup              TEXT,
    expected_behaviour TEXT,
    pass_criteria      TEXT
);
"""

OPERATIONAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_id            TEXT PRIMARY KEY,
    call_id             TEXT,
    retailer_id         TEXT NOT NULL,
    distributor_id      TEXT NOT NULL,
    channel             TEXT NOT NULL DEFAULT 'AI_TELECALL',
    language            TEXT,
    total_value_inr     REAL NOT NULL,
    confirmation_status TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    confirmed_at        TEXT
);
CREATE INDEX IF NOT EXISTS ix_orders_retailer ON orders(retailer_id);

CREATE TABLE IF NOT EXISTS order_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        TEXT NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
    sku_id          TEXT NOT NULL,
    product_name    TEXT,
    pack_size       TEXT,
    quantity_units  INTEGER NOT NULL CHECK (quantity_units > 0),
    unit_price_inr  REAL NOT NULL,
    line_value_inr  REAL NOT NULL,
    source          TEXT            -- REPLENISHMENT / CROSS_SELL / UPSELL / RETAILER_REQUEST
);

CREATE TABLE IF NOT EXISTS callbacks (
    callback_id    TEXT PRIMARY KEY,
    call_id        TEXT,
    retailer_id    TEXT NOT NULL,
    requested_time TEXT,
    reason         TEXT,
    status         TEXT NOT NULL DEFAULT 'PENDING',
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS escalations (
    escalation_id   TEXT PRIMARY KEY,
    call_id         TEXT,
    retailer_id     TEXT NOT NULL,
    escalation_type TEXT NOT NULL,   -- HUMAN_REQUEST / COMPLAINT / DISCOUNT / FAILURE / OTHER
    reason          TEXT,
    summary         TEXT,
    status          TEXT NOT NULL DEFAULT 'OPEN',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS complaints (
    complaint_id TEXT PRIMARY KEY,
    call_id      TEXT,
    retailer_id  TEXT NOT NULL,
    order_ref    TEXT,
    issue        TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'OPEN',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_insights (
    insight_id  TEXT PRIMARY KEY,
    call_id     TEXT,
    retailer_id TEXT NOT NULL,
    insight     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dnc_requests (
    retailer_id TEXT PRIMARY KEY,
    call_id     TEXT,
    reason      TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS call_logs (
    call_id             TEXT PRIMARY KEY,
    retailer_id         TEXT NOT NULL,
    started_at          TEXT NOT NULL,
    ended_at            TEXT,
    outcome             TEXT,        -- ORDERED / CALLBACK / NOT_INTERESTED / ESCALATED / ABANDONED
    language            TEXT,
    transcript          TEXT,        -- JSON
    tool_events         TEXT,        -- JSON
    cross_sell_offered  INTEGER DEFAULT 0,
    cross_sell_accepted INTEGER DEFAULT 0
);
"""


def get_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with dict-like rows and FK checks enabled."""
    path = Path(db_path) if db_path else config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection, *, rebuild_master: bool = True, reset_operational: bool = False) -> None:
    """Create tables. Optionally drop and recreate master and/or operational tables."""
    conn.execute("PRAGMA foreign_keys = OFF")
    if rebuild_master:
        for table in MASTER_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
    if reset_operational:
        for table in OPERATIONAL_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.executescript(MASTER_SCHEMA)
    conn.executescript(OPERATIONAL_SCHEMA)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.commit()
