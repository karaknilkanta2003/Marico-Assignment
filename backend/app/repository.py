"""Read-only query helpers over the SQLite master data.

Every function accepts an optional `conn`; when omitted a connection to the
configured database is opened for the call. All results are plain dicts so
they can be returned directly from FastAPI or passed to Gemini as tool results.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from difflib import SequenceMatcher
from typing import Iterator

from . import config
from .data_loader import STOCK_OUT, derive_stock_status, parse_pack_size
from .db import get_connection


@contextmanager
def _use(conn: sqlite3.Connection | None) -> Iterator[sqlite3.Connection]:
    if conn is not None:
        yield conn
        return
    own = get_connection()
    try:
        yield own
    finally:
        own.close()


def _row(r: sqlite3.Row | None) -> dict | None:
    return dict(r) if r is not None else None


def _rows(rs: list[sqlite3.Row]) -> list[dict]:
    return [dict(r) for r in rs]


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------
def get_metadata(conn: sqlite3.Connection | None = None) -> dict:
    with _use(conn) as c:
        meta = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM metadata")}
    if "record_counts" in meta:
        meta["record_counts"] = json.loads(meta["record_counts"])
    return meta


def get_as_of_date(conn: sqlite3.Connection | None = None) -> str | None:
    with _use(conn) as c:
        r = c.execute("SELECT value FROM metadata WHERE key = 'as_of_date'").fetchone()
    return r["value"] if r and r["value"] else None


def get_data_rules(conn: sqlite3.Connection | None = None) -> dict[str, str]:
    with _use(conn) as c:
        return {r["rule"]: r["description"] for r in c.execute("SELECT rule, description FROM data_rules")}


def get_data_quality_issues(severity: str | None = None, conn: sqlite3.Connection | None = None) -> list[dict]:
    sql, args = "SELECT * FROM data_quality_issues", []
    if severity:
        sql, args = sql + " WHERE severity = ?", [severity.upper()]
    with _use(conn) as c:
        return _rows(c.execute(sql + " ORDER BY id", args).fetchall())


# ---------------------------------------------------------------------------
# Retailers
# ---------------------------------------------------------------------------
_RETAILER_SELECT = """
SELECT r.*, p.preferred_calling_window, p.calling_window_start, p.calling_window_end,
       p.preferred_brands, p.purchase_frequency_days, p.typical_order_value_inr,
       p.cross_sell_opportunity,
       CASE WHEN p.do_not_call = 1 OR d.retailer_id IS NOT NULL THEN 1 ELSE 0 END AS do_not_call
FROM retailers r
LEFT JOIN retailer_preferences p ON p.retailer_id = r.retailer_id
LEFT JOIN dnc_requests d ON d.retailer_id = r.retailer_id
"""


def _decorate_retailer(d: dict | None) -> dict | None:
    if d is None:
        return None
    d["preferred_brands"] = [b.strip() for b in (d.get("preferred_brands") or "").split(",") if b.strip()]
    d["do_not_call"] = bool(d.get("do_not_call"))
    d["is_rural"] = bool(d.get("is_rural"))
    d["language_code"] = config.LANGUAGE_CODES.get(d.get("preferred_language") or "", "en-IN")
    return d


def list_retailers(*, language: str | None = None, distributor_id: str | None = None,
                   include_dnc: bool = True, conn: sqlite3.Connection | None = None) -> list[dict]:
    where, args = [], []
    if language:
        where.append("LOWER(r.preferred_language) = LOWER(?)")
        args.append(language)
    if distributor_id:
        where.append("r.distributor_id = ?")
        args.append(distributor_id.upper())
    sql = _RETAILER_SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY r.retailer_id"
    with _use(conn) as c:
        rows = [_decorate_retailer(dict(r)) for r in c.execute(sql, args).fetchall()]
    return rows if include_dnc else [r for r in rows if not r["do_not_call"]]


def get_retailer(retailer_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Retailer master + preferences (+ DNC requests captured on calls) in one dict."""
    with _use(conn) as c:
        r = c.execute(_RETAILER_SELECT + " WHERE r.retailer_id = ?", [retailer_id.strip().upper()]).fetchone()
    return _decorate_retailer(_row(r))


def find_retailer_by_contact(contact_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Identify a retailer from the (synthetic) phone/contact ID - names are not unique."""
    with _use(conn) as c:
        r = c.execute(_RETAILER_SELECT + " WHERE UPPER(r.synthetic_contact_id) = UPPER(?)",
                      [contact_id.strip()]).fetchone()
    return _decorate_retailer(_row(r))


def get_preferences(retailer_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    with _use(conn) as c:
        r = c.execute("SELECT * FROM retailer_preferences WHERE retailer_id = ?",
                      [retailer_id.strip().upper()]).fetchone()
    return _row(r)


def is_do_not_call(retailer_id: str, conn: sqlite3.Connection | None = None) -> bool:
    r = get_retailer(retailer_id, conn)
    return bool(r and r["do_not_call"])


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------
def list_products(*, brand: str | None = None, category: str | None = None,
                  conn: sqlite3.Connection | None = None) -> list[dict]:
    where, args = [], []
    if brand:
        where.append("LOWER(brand) = LOWER(?)")
        args.append(brand)
    if category:
        where.append("LOWER(category) = LOWER(?)")
        args.append(category)
    sql = "SELECT * FROM products" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY sku_id"
    with _use(conn) as c:
        return _rows(c.execute(sql, args).fetchall())


def get_product(sku_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    with _use(conn) as c:
        return _row(c.execute("SELECT * FROM products WHERE sku_id = ?", [sku_id.strip().upper()]).fetchone())


# --- fuzzy product search ---------------------------------------------------
# Spoken variants / transliterations -> canonical token
_ALIASES = {
    "parachoot": "parachute", "parashoot": "parachute", "parachut": "parachute",
    "safola": "saffola", "saffolla": "saffola", "safolla": "saffola",
    "leevon": "livon", "livan": "livon", "setwet": "set wet", "niharr": "nihar",
    "nariyal": "coconut", "tel": "oil", "tail": "oil", "gel": "gel", "deo": "deodorant",
    "advanced": "advansed", "aloevera": "aloe vera", "oat": "oats", "peanut": "peanut",
    "shahad": "honey", "shahd": "honey",
    "ltr": "litre", "liter": "litre", "lit": "litre", "kilo": "kg", "gm": "g", "gram": "g",
}
_SMALL_WORDS = {"small", "chhota", "chota", "chhoti", "choti", "mini", "little"}
_BIG_WORDS = {"big", "bada", "badi", "large", "family"}
_HALF_LITRE = re.compile(r"\b(half|aadha|adha)\s*(litre|liter|ltr|l)\b", re.I)
_STOP = {"ka", "ki", "ke", "the", "a", "of", "wala", "wali", "bottle", "pack", "packet", "piece", "pieces",
         "dena", "de", "do", "bhej", "chahiye", "and", "aur", "ml", "g", "kg", "litre", "l"}


def _normalise_query(query: str) -> tuple[list[str], float | None, str | None, str | None]:
    """Return (tokens, size_value, size_unit, size_hint) where size_hint is 'small'/'big'/None."""
    q = query.lower()
    q = _HALF_LITRE.sub("500 ml", q)
    q = re.sub(r"(\d)\s*(ml|l|ltr|litre|liter|g|gm|kg)\b", r"\1 \2", q)
    value, unit = parse_pack_size(q)
    raw = re.findall(r"[a-z]+", q)
    tokens: list[str] = []
    for t in raw:
        t = _ALIASES.get(t, t)
        tokens.extend(t.split())
    hint = "small" if _SMALL_WORDS & set(raw) else "big" if _BIG_WORDS & set(raw) else None
    tokens = [t for t in tokens if t not in _STOP and t not in _SMALL_WORDS and t not in _BIG_WORDS]
    return tokens, value, unit, hint


def _fuzzy(a: str, b: str) -> float:
    return 1.0 if a == b else SequenceMatcher(None, a, b).ratio()


def search_products(query: str, limit: int = 5, retailer_id: str | None = None,
                    conn: sqlite3.Connection | None = None) -> dict:
    """Match a spoken/typed product mention to SKU candidates.

    Returns {"query", "matches": [...], "ambiguous": bool, "needs": str|None, "message": str|None}.
    `ambiguous` is True when the agent must ask the retailer to clarify
    (e.g. pack size not stated for a product sold in several sizes).
    If `retailer_id` is given, each match carries `previously_bought` so the
    agent can ask "the 500 ml you usually take?" - it never auto-picks.
    """
    tokens, size, size_unit, hint = _normalise_query(query)
    with _use(conn) as c:
        products = list_products(conn=c)
        bought = set()
        if retailer_id:
            bought = {r["sku_id"] for r in c.execute(
                "SELECT sku_id FROM purchase_history WHERE retailer_id = ?", [retailer_id.strip().upper()])}
    scored = []
    for p in products:
        brand_tokens = p["brand"].lower().split()
        name_tokens = [t for t in re.findall(r"[a-z]+", p["product_name"].lower()) if t not in brand_tokens]
        score, brand_hit, name_hits = 0.0, False, 0
        for t in tokens:
            if len(t) < 3 and t not in brand_tokens:
                continue
            if max((_fuzzy(t, b) for b in brand_tokens), default=0) >= 0.8:
                score += 3
                brand_hit = True
            elif max((_fuzzy(t, n) for n in name_tokens), default=0) >= 0.8:
                score += 2
                name_hits += 1
        if score <= 0 or not (brand_hit or name_hits):
            continue
        scored.append({**p, "match_score": round(score, 2), "_name_hits": name_hits})

    if not scored:
        return {"query": query, "matches": [], "ambiguous": False, "needs": "product",
                "message": "No product in the catalogue matches. Ask the retailer to repeat the product name."}

    scored.sort(key=lambda m: (-m["match_score"], m["sku_id"]))
    best = scored[0]["match_score"]
    top = [m for m in scored if m["match_score"] == best]
    pack_mismatch = False
    if size is not None:
        matching_packs = [
            m for m in top
            if m["pack_size_unit"] == size_unit and m["pack_size_value"] is not None
            and abs(size - m["pack_size_value"]) < 1e-6
        ]
        if matching_packs:
            top = matching_packs
        else:
            pack_mismatch = True

    # Brand-only mentions ("Parachute") shouldn't prefer a product line just for lacking extra words.
    if len(top) == 1 and scored[0]["_name_hits"] == 0 and size is None:
        top = [m for m in scored if m["brand"] == scored[0]["brand"]]

    # Brand-only mention across several lines: focus on the brand's flagship line (most pack sizes),
    # e.g. "Parachute small bottle" -> Parachute Coconut Oil. Other lines stay listed after it.
    others: list[dict] = []
    if len(top) > 1 and all(m["_name_hits"] == 0 for m in top) and len({m["product_name"] for m in top}) > 1:
        brands = {m["brand"] for m in top}
        line_sizes: dict[str, int] = {}
        for p in products:  # pack-size count per line across the brand's whole catalogue
            if p["brand"] in brands:
                line_sizes[p["product_name"]] = line_sizes.get(p["product_name"], 0) + 1
        top_lines = {m["product_name"] for m in top}
        best_n = max(line_sizes.values())
        flagships = [name for name, n in line_sizes.items() if n == best_n]
        if len(flagships) == 1 and best_n > 1 and flagships[0] in top_lines:
            others = [m for m in top if m["product_name"] != flagships[0]]
            top = [m for m in top if m["product_name"] == flagships[0]]

    needs, message = None, None
    if pack_mismatch:
        needs = "pack_size" if len({m["product_name"] for m in top}) == 1 else "product"
        options = ", ".join(m["display_name"] for m in top[:limit])
        message = f"The requested pack size did not match. Catalogue options: {options}. Ask which pack the retailer wants."
    elif len(top) > 1:
        if hint in {"small", "big"} and len({m["product_name"] for m in top}) == 1:
            ordered = sorted(top, key=lambda m: m["pack_size_value"] or 0)
            pick = ordered[0] if hint == "small" else ordered[-1]
            sizes = ", ".join(m["pack_size"] for m in ordered)
            needs = "pack_size"
            message = (f"'{hint}' is not a pack size. {pick['product_name']} comes in {sizes}. "
                       f"Confirm the pack size (likely {pick['pack_size']}).")
            top = [pick] + [m for m in ordered if m is not pick]
        elif len({m["product_name"] for m in top}) == 1:
            needs = "pack_size"
            message = f"{top[0]['product_name']} comes in {', '.join(m['pack_size'] for m in top)}. Ask which pack size."
        else:
            needs = "product"
            message = "Several products match. Ask the retailer which one: " + \
                      "; ".join(m["display_name"] for m in top[:limit])

    if others:
        note = "Other variants: " + "; ".join(m["display_name"] for m in others) + "."
        message = f"{message} {note}" if message else \
            f"Matched {top[0]['display_name']}. {note} Read back the full product name to confirm."
    matches = [{**{k: v for k, v in m.items() if not k.startswith("_")}, "previously_bought": m["sku_id"] in bought}
               for m in (top + others)[:limit]]
    return {"query": query, "matches": matches, "ambiguous": needs is not None, "needs": needs, "message": message}


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------
def get_stock(distributor_id: str, sku_id: str, conn: sqlite3.Connection | None = None) -> dict:
    """Stock for one distributor-SKU. A missing row is reported as 0 / Out of stock."""
    d, s = distributor_id.strip().upper(), sku_id.strip().upper()
    with _use(conn) as c:
        r = c.execute("SELECT * FROM inventory WHERE distributor_id = ? AND sku_id = ?", [d, s]).fetchone()
    if r is None:
        return {"distributor_id": d, "sku_id": s, "available_stock_units": 0, "stock_status": STOCK_OUT,
                "last_updated": None, "in_stock": False}
    out = dict(r)
    out["stock_status"] = derive_stock_status(out["available_stock_units"])
    out["in_stock"] = out["available_stock_units"] > 0
    return out


def get_stock_for_retailer(retailer_id: str, sku_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Stock at the retailer's mapped distributor (the only valid stock source for that retailer)."""
    with _use(conn) as c:
        r = get_retailer(retailer_id, c)
        if r is None:
            return None
        return get_stock(r["distributor_id"], sku_id, c)


def get_inventory(distributor_id: str, *, in_stock_only: bool = False,
                  conn: sqlite3.Connection | None = None) -> list[dict]:
    sql = """SELECT i.*, p.brand, p.product_name, p.pack_size, p.display_name, p.billing_price_inr, p.category
             FROM inventory i JOIN products p ON p.sku_id = i.sku_id WHERE i.distributor_id = ?"""
    if in_stock_only:
        sql += " AND i.available_stock_units > 0"
    with _use(conn) as c:
        return _rows(c.execute(sql + " ORDER BY i.sku_id", [distributor_id.strip().upper()]).fetchall())


# ---------------------------------------------------------------------------
# Purchase history & combined context
# ---------------------------------------------------------------------------
def get_purchase_history(retailer_id: str, conn: sqlite3.Connection | None = None) -> list[dict]:
    """Retailer's SKU buying profile joined with product info and stock at their distributor."""
    sql = """
    SELECT h.*, p.brand, p.product_name, p.pack_size, p.display_name, p.category, p.billing_price_inr,
           p.mrp_inr, p.moq_units, p.selling_unit,
           COALESCE(i.available_stock_units, 0) AS available_stock_units
    FROM purchase_history h
    JOIN retailers r ON r.retailer_id = h.retailer_id
    JOIN products p  ON p.sku_id = h.sku_id
    LEFT JOIN inventory i ON i.distributor_id = r.distributor_id AND i.sku_id = h.sku_id
    WHERE h.retailer_id = ?
    ORDER BY h.avg_monthly_qty * p.billing_price_inr DESC
    """
    with _use(conn) as c:
        rows = _rows(c.execute(sql, [retailer_id.strip().upper()]).fetchall())
    for r in rows:
        r["stock_status"] = derive_stock_status(r["available_stock_units"])
    return rows


def get_retailer_context(retailer_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Everything the agent needs about one retailer before a call."""
    with _use(conn) as c:
        retailer = get_retailer(retailer_id, c)
        if retailer is None:
            return None
        history = get_purchase_history(retailer_id, c)
        return {
            "as_of_date": get_as_of_date(c),
            "retailer": retailer,
            "purchase_history": history,
            "monthly_value_inr": round(sum(h["avg_monthly_qty"] * h["billing_price_inr"] for h in history), 2),
            "bought_sku_ids": [h["sku_id"] for h in history],
        }


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
def get_call_scenarios(conn: sqlite3.Connection | None = None) -> list[dict]:
    with _use(conn) as c:
        return _rows(c.execute("SELECT * FROM call_scenarios ORDER BY scenario_id").fetchall())
