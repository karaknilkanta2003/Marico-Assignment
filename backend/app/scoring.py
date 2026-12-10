"""Phase 2 - Recommendation engine based on transparent mathematical scoring.

Answers the five business-logic questions from the brief:
  1. When to call a retailer        -> call_priority() / daily_call_list()
  2. What products to recommend     -> recommend_skus()
  3. How much to recommend          -> suggest_quantity()
  4. When / what to cross-sell      -> cross_sell_candidates() / upsell_candidates() / cross_sell_allowed()
  5. When to escalate to a human    -> escalation_decision() / unusual_quantity()

Every score is a weighted sum of 0..1 components and returns reason codes so
the agent (and the evaluator) can explain *why*. No ML training is needed.

Time model: the purchase data is a snapshot as of `metadata.as_of_date`
(2026-11-20). Recency is measured from that date plus `days_elapsed`
(0 = call day is the snapshot day). Calling windows use the clock time of `now`.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import pandas as pd

from . import repository as repo
from .db import get_connection
from .repository import _use

# ---------------------------------------------------------------------------
# Weights & thresholds (single place to tune; documented in docs/business_logic.md)
# ---------------------------------------------------------------------------
CALL_WEIGHTS = {"due": 0.40, "value": 0.25, "segment": 0.15, "lapse": 0.10, "callback": 0.10}
REC_WEIGHTS = {"due": 0.35, "velocity": 0.25, "value": 0.20, "brand_pref": 0.10, "stock_conf": 0.10}
XSELL_WEIGHTS = {"explicit": 0.40, "peer": 0.30, "brand_pref": 0.20, "category_fit": 0.10}

CALL_DUE_THRESHOLD = 0.8        # call when >= 80% of the usual ordering cycle has passed
CALL_LAPSE_THRESHOLD = 0.7      # ...or when >= 70% of the retailer's regular SKUs are past their reorder point
SKU_DUE_THRESHOLD = 0.8         # SKU is "due" when >= 80% of its estimated reorder cycle has passed
DUE_CAP = 2.0                   # due ratios above 2x add no extra urgency
SEGMENT_SCORES = {"high": 1.0, "medium": 0.6, "low": 0.3, "rural": 0.3}
STOCK_CONFIDENCE = {"Available": 1.0, "Low stock": 0.6, "Out of stock": 0.0}
MAX_CORE_RECS = 5
MIN_CORE_RECS = 3
XSELL_MIN_SCORE = 0.40
MAX_CROSS_SELL_OFFERS = 2
QTY_NEED_WEIGHT = 0.6           # suggested = 0.6 * consumption-based need + 0.4 * last order
UNUSUAL_QTY_MULTIPLE = 3.0      # > 3x average monthly quantity -> confirm & flag
MIN_PEERS = 5
FAILED_TURNS_LIMIT = 3


@dataclass
class Reason:
    code: str
    text: str

    def as_dict(self) -> dict:
        return {"code": self.code, "text": self.text}


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def _due_component(ratio: float) -> float:
    return _clip01(min(ratio, DUE_CAP) / DUE_CAP)


def _parse_hhmm(value: str | None) -> time | None:
    if not value:
        return None
    try:
        h, m = value.split(":")
        return time(int(h), int(m))
    except (ValueError, AttributeError):
        return None


def _as_of(conn: sqlite3.Connection) -> date:
    value = repo.get_as_of_date(conn)
    return date.fromisoformat(value) if value else date.today()


# ---------------------------------------------------------------------------
# 3. How much to recommend
# ---------------------------------------------------------------------------
def suggest_quantity(avg_monthly_qty: float, last_order_qty: int, days_since: int,
                     available_stock: int, moq: int = 1) -> dict:
    """Blend consumption since the last order with the last order size, then apply MOQ and stock cap.

    need      = avg_monthly_qty * days_since / 30      (units sold since last order)
    base      = round(0.6 * need + 0.4 * last_order_qty)
    suggested = clamp(base, MOQ, available_stock)
    """
    need = avg_monthly_qty * days_since / 30.0
    base = max(1, round(QTY_NEED_WEIGHT * need + (1 - QTY_NEED_WEIGHT) * last_order_qty))
    moq = max(1, int(moq or 1))
    flags = []
    qty = max(base, moq)
    if qty != base:
        flags.append("RAISED_TO_MOQ")
    if available_stock <= 0:
        return {"suggested_qty": 0, "base_qty": base, "need_qty": round(need, 1), "flags": ["OUT_OF_STOCK"]}
    if qty > available_stock:
        qty = available_stock
        flags.append("CAPPED_BY_STOCK")
    return {"suggested_qty": int(qty), "base_qty": int(base), "need_qty": round(need, 1), "flags": flags}


# ---------------------------------------------------------------------------
# 2. What to recommend (replenishment of SKUs the retailer already buys)
# ---------------------------------------------------------------------------
def _score_history_row(h: dict, days_elapsed: int, brand_pref: set[str], max_avg: float,
                       monthly_value: float, opportunity_skus: set[str]) -> dict:
    days = int(h["days_since_last_order"]) + days_elapsed
    avg, last = float(h["avg_monthly_qty"]), int(h["last_order_qty"])
    cycle = 30.0 * last / avg if avg > 0 else float("inf")         # days the last order should last
    due = days / cycle if cycle not in (0, float("inf")) else 0.0
    velocity = avg / max_avg if max_avg else 0.0
    value_share = (avg * h["billing_price_inr"]) / monthly_value if monthly_value else 0.0
    in_brand_pref = h["brand"] in brand_pref
    stock = int(h["available_stock_units"])
    stock_conf = STOCK_CONFIDENCE.get(h["stock_status"], 0.0)

    comps = {
        "due": _due_component(due),
        "velocity": _clip01(velocity),
        "value": _clip01(value_share),
        "brand_pref": 1.0 if in_brand_pref else 0.0,
        "stock_conf": stock_conf,
    }
    score = sum(REC_WEIGHTS[k] * v for k, v in comps.items())
    qty = suggest_quantity(avg, last, days, stock, h.get("moq_units") or 1)

    reasons: list[Reason] = []
    if due >= 1:
        reasons.append(Reason("OVERDUE", f"Last ordered {days} days ago; {last} units usually last ~{cycle:.0f} days "
                                         f"({due:.1f}x the cycle) - likely running low."))
    elif due >= SKU_DUE_THRESHOLD:
        reasons.append(Reason("DUE_SOON", f"{days} of ~{cycle:.0f} days of cover used ({due:.0%})."))
    if velocity >= 0.7:
        reasons.append(Reason("FAST_MOVER", f"One of this outlet's top sellers (~{avg:.0f} units/month)."))
    if in_brand_pref:
        reasons.append(Reason("PREFERRED_BRAND", f"{h['brand']} is a preferred brand."))
    if h["sku_id"] in opportunity_skus:
        reasons.append(Reason("FLAGGED_OPPORTUNITY", "Matches the retailer's flagged replenishment opportunity."))
    if h["stock_status"] == "Low stock":
        reasons.append(Reason("LOW_DISTRIBUTOR_STOCK", f"Only {stock} units left at the distributor."))
    if "CAPPED_BY_STOCK" in qty["flags"]:
        reasons.append(Reason("QTY_CAPPED", f"Suggested quantity capped at available stock ({stock})."))

    return {
        "sku_id": h["sku_id"],
        "display_name": h["display_name"],
        "brand": h["brand"],
        "category": h["category"],
        "billing_price_inr": h["billing_price_inr"],
        "last_order_qty": last,
        "previous_order_qty": h["previous_order_qty"],
        "avg_monthly_qty": avg,
        "days_since_last_order": days,
        "est_cycle_days": round(cycle, 1),
        "due_ratio": round(due, 2),
        "is_due": due >= SKU_DUE_THRESHOLD,
        "available_stock_units": stock,
        "stock_status": h["stock_status"],
        "score": round(score, 3),
        "components": {k: round(v, 3) for k, v in comps.items()},
        **qty,
        "suggested_value_inr": round(qty["suggested_qty"] * h["billing_price_inr"], 2),
        "reasons": [r.as_dict() for r in reasons],
    }


def score_history(retailer_id: str, *, days_elapsed: int = 0, conn: sqlite3.Connection | None = None) -> list[dict]:
    """Score every SKU in the retailer's history (including out-of-stock ones, flagged)."""
    with _use(conn) as c:
        retailer = repo.get_retailer(retailer_id, c)
        if retailer is None:
            raise KeyError(f"Unknown retailer {retailer_id}")
        history = repo.get_purchase_history(retailer_id, c)
        opp = parse_opportunity(retailer.get("cross_sell_opportunity"), repo.list_products(conn=c))
    if not history:
        return []
    max_avg = max(h["avg_monthly_qty"] for h in history)
    monthly_value = sum(h["avg_monthly_qty"] * h["billing_price_inr"] for h in history)
    opp_skus = set(opp["sku_ids"]) if opp["type"] == "replenishment" else set()
    rows = [_score_history_row(h, days_elapsed, set(retailer["preferred_brands"]), max_avg, monthly_value, opp_skus)
            for h in history]
    return sorted(rows, key=lambda r: (-r["score"], r["sku_id"]))


def recommend_skus(retailer_id: str, *, days_elapsed: int = 0, limit: int = MAX_CORE_RECS,
                   conn: sqlite3.Connection | None = None) -> dict:
    """Core replenishment list: due SKUs in stock first; topped up with best regular items to MIN_CORE_RECS."""
    scored = score_history(retailer_id, days_elapsed=days_elapsed, conn=conn)
    in_stock = [s for s in scored if s["available_stock_units"] > 0]
    unavailable = [s for s in scored if s["available_stock_units"] <= 0]
    due = [s for s in in_stock if s["is_due"]]
    picks = due[:limit]
    if len(picks) < MIN_CORE_RECS:
        extra = [s for s in in_stock if s not in picks][: MIN_CORE_RECS - len(picks)]
        for s in extra:
            s["reasons"].append({"code": "REGULAR_ITEM", "text": "Regular item; offer a top-up."})
        picks += extra
    # A flagged replenishment opportunity (e.g. 'Saffola Gold replenishment') is always on the list if in stock.
    flagged = [s for s in in_stock if s not in picks
               and any(r["code"] == "FLAGGED_OPPORTUNITY" for r in s["reasons"])]
    picks += flagged[:1]
    return {
        "recommendations": picks,
        "unavailable_regulars": [
            {"sku_id": s["sku_id"], "display_name": s["display_name"], "is_due": s["is_due"],
             "note": "Out of stock at distributor - do not offer; mention only if the retailer asks."}
            for s in unavailable],
        "suggested_order_value_inr": round(sum(p["suggested_value_inr"] for p in picks), 2),
    }


# ---------------------------------------------------------------------------
# 4. Cross-sell & upsell
# ---------------------------------------------------------------------------
_OPP_NOISE = re.compile(r"\b(cross-?sell|replenishment|personal care|opportunity)\b", re.I)


def parse_opportunity(text: str | None, products: list[dict]) -> dict:
    """Turn the free-text Cross_Sell_Opportunity into a type and SKU list.

    'Saffola Gold replenishment'             -> replenishment [P006, P007]
    'Livon / Set Wet personal care cross-sell' -> cross_sell [Livon + Set Wet SKUs]
    'Parachute 200 ml to 500 ml trade-up'    -> trade_up from P002 to P001
    'No clear opportunity'                   -> none
    """
    if not text or "no clear" in text.lower():
        return {"type": "none", "sku_ids": [], "text": text}
    low = text.lower()
    if "trade-up" in low or "trade up" in low or " to " in low and re.search(r"\d", low):
        sizes = re.findall(r"(\d+(?:\.\d+)?)\s*(ml|l|litre|g|kg)", low)
        brand = next((p["brand"] for p in products if p["brand"].lower() in low), None)
        if brand and len(sizes) >= 2:
            def find(size):
                res = repo.search_products(f"{brand} {size[0]} {size[1]}")
                return res["matches"][0]["sku_id"] if res["matches"] and not res["ambiguous"] else None
            src, dst = find(sizes[0]), find(sizes[1])
            if src and dst:
                return {"type": "trade_up", "sku_ids": [dst], "from_sku": src, "to_sku": dst, "text": text}
    kind = "replenishment" if "replenish" in low else "cross_sell"
    skus: list[str] = []
    for seg in re.split(r"/|,|\band\b|&", _OPP_NOISE.sub(" ", text)):
        seg = seg.strip().lower()
        if not seg:
            continue
        for p in products:
            if p["product_name"].lower().startswith(seg) or seg in p["product_name"].lower() \
                    or p["brand"].lower() == seg:
                skus.append(p["sku_id"])
    return {"type": kind if skus else "none", "sku_ids": sorted(set(skus)), "text": text}


def _peer_frame(retailer: dict, conn: sqlite3.Connection) -> tuple[pd.DataFrame, str]:
    """Purchase history of similar outlets (same outlet type + segment; widened if too few)."""
    rid = retailer["retailer_id"]
    levels = [
        ("outlet_type + segment", "r.outlet_type = ? AND r.retailer_segment = ?",
         [retailer["outlet_type"], retailer["retailer_segment"]]),
        ("outlet_type", "r.outlet_type = ?", [retailer["outlet_type"]]),
        ("all retailers", "1 = 1", []),
    ]
    for label, where, args in levels:
        peers = conn.execute(f"SELECT COUNT(*) FROM retailers r WHERE {where} AND r.retailer_id != ?",
                             [*args, rid]).fetchone()[0]
        if peers >= MIN_PEERS or label == "all retailers":
            df = pd.read_sql_query(
                f"""SELECT h.retailer_id, h.sku_id, h.avg_monthly_qty FROM purchase_history h
                    JOIN retailers r ON r.retailer_id = h.retailer_id
                    WHERE {where} AND r.retailer_id != ?""", conn, params=[*args, rid])
            df.attrs["n_peers"] = peers
            return df, label
    raise RuntimeError("unreachable")


def cross_sell_candidates(retailer_id: str, *, limit: int = MAX_CROSS_SELL_OFFERS,
                          conn: sqlite3.Connection | None = None) -> list[dict]:
    """SKUs the retailer does NOT buy, in stock at their distributor, scored >= XSELL_MIN_SCORE."""
    with _use(conn) as c:
        retailer = repo.get_retailer(retailer_id, c)
        if retailer is None:
            raise KeyError(f"Unknown retailer {retailer_id}")
        products = repo.list_products(conn=c)
        history = repo.get_purchase_history(retailer_id, c)
        bought = {h["sku_id"] for h in history}
        bought_lines = {h["product_name"] for h in history}  # other packs of these lines are upsells, not cross-sells
        stock = {s["sku_id"]: s for s in repo.get_inventory(retailer["distributor_id"], conn=c)}
        peers, peer_label = _peer_frame(retailer, c)
        opp = parse_opportunity(retailer.get("cross_sell_opportunity"), products)

    n_peers = max(1, peers.attrs.get("n_peers", 1))
    peer_rate = peers.groupby("sku_id")["retailer_id"].nunique() / n_peers
    peer_median_qty = peers.groupby("sku_id")["avg_monthly_qty"].median()
    # Category weight = share of this retailer's monthly value in each category
    cat_value: dict[str, float] = {}
    for h in history:
        cat_value[h["category"]] = cat_value.get(h["category"], 0) + h["avg_monthly_qty"] * h["billing_price_inr"]
    top_categories = {k for k, v in sorted(cat_value.items(), key=lambda kv: -kv[1])[:2]}
    explicit = set(opp["sku_ids"]) if opp["type"] in {"cross_sell", "replenishment"} else set()
    brand_pref = set(retailer["preferred_brands"])

    out = []
    for p in products:
        sid = p["sku_id"]
        st = stock.get(sid)
        if sid in bought or p["product_name"] in bought_lines or st is None or st["available_stock_units"] <= 0:
            continue
        comps = {
            "explicit": 1.0 if sid in explicit else 0.0,
            "peer": _clip01(peer_rate.get(sid, 0.0)),
            "brand_pref": 1.0 if p["brand"] in brand_pref else 0.0,
            "category_fit": 1.0 if p["category"] in top_categories else 0.0,
        }
        score = sum(XSELL_WEIGHTS[k] * v for k, v in comps.items())
        if score < XSELL_MIN_SCORE:
            continue
        trial = max(int(p["moq_units"] or 1), round(0.5 * float(peer_median_qty.get(sid, 2))))
        trial = min(trial, st["available_stock_units"])
        reasons = []
        if comps["explicit"]:
            reasons.append(Reason("FLAGGED_OPPORTUNITY", f"Flagged opportunity: {opp['text']}."))
        if comps["peer"] >= 0.3:
            reasons.append(Reason("PEERS_BUY", f"{comps['peer']:.0%} of similar outlets ({peer_label}) stock it."))
        if comps["brand_pref"]:
            reasons.append(Reason("PREFERRED_BRAND", f"{p['brand']} is a preferred brand."))
        if comps["category_fit"]:
            reasons.append(Reason("CATEGORY_FIT", f"Fits the outlet's strong {p['category']} category."))
        out.append({
            "sku_id": sid, "display_name": p["display_name"], "brand": p["brand"], "category": p["category"],
            "billing_price_inr": p["billing_price_inr"], "available_stock_units": st["available_stock_units"],
            "stock_status": st["stock_status"], "score": round(score, 3),
            "components": {k: round(v, 3) for k, v in comps.items()},
            "suggested_trial_qty": int(trial), "reasons": [r.as_dict() for r in reasons],
        })
    out.sort(key=lambda x: (-x["score"], x["sku_id"]))
    return out[:limit]


def upsell_candidates(retailer_id: str, *, conn: sqlite3.Connection | None = None) -> list[dict]:
    """Bigger pack of a line the retailer buys in a small pack, when it is in stock and cheaper per ml/g.

    The flagged 'trade-up' opportunity (e.g. Parachute 200 ml -> 500 ml) is always listed first.
    """
    with _use(conn) as c:
        retailer = repo.get_retailer(retailer_id, c)
        if retailer is None:
            raise KeyError(f"Unknown retailer {retailer_id}")
        products = repo.list_products(conn=c)
        history = {h["sku_id"]: h for h in repo.get_purchase_history(retailer_id, c)}
        stock = {s["sku_id"]: s for s in repo.get_inventory(retailer["distributor_id"], conn=c)}
        opp = parse_opportunity(retailer.get("cross_sell_opportunity"), products)
    by_sku = {p["sku_id"]: p for p in products}

    def unit_price(p):
        return p["billing_price_inr"] / p["pack_size_value"] if p.get("pack_size_value") else None

    out = []
    for sid, h in history.items():
        small = by_sku[sid]
        bigger = sorted((p for p in products
                         if p["product_name"] == small["product_name"] and p["sku_id"] not in history
                         and p.get("pack_size_value") and small.get("pack_size_value")
                         and p["pack_size_value"] > small["pack_size_value"]
                         and stock.get(p["sku_id"], {}).get("available_stock_units", 0) > 0),
                        key=lambda p: p["pack_size_value"])
        # Trade up one step (200 ml -> 500 ml), unless the flagged opportunity names a specific target.
        target = next((p for p in bigger if opp["type"] == "trade_up" and opp.get("from_sku") == sid
                       and p["sku_id"] == opp.get("to_sku")), bigger[0] if bigger else None)
        for big in [target] if target else []:
            st = stock.get(big["sku_id"])
            if not st or st["available_stock_units"] <= 0:
                continue
            up_small, up_big = unit_price(small), unit_price(big)
            saving = (1 - up_big / up_small) if up_small and up_big else 0.0
            flagged = opp["type"] == "trade_up" and opp.get("from_sku") == sid and opp.get("to_sku") == big["sku_id"]
            if saving <= 0 and not flagged:
                continue
            ratio = small["pack_size_value"] / big["pack_size_value"]
            trial = max(1, min(st["available_stock_units"], round(0.25 * h["avg_monthly_qty"] * ratio) or 1))
            reasons = [Reason("BETTER_VALUE", f"{big['display_name']} costs {saving:.0%} less per "
                                              f"{big['pack_size_unit']} than {small['pack_size']}.")]
            if flagged:
                reasons.insert(0, Reason("FLAGGED_OPPORTUNITY", f"Flagged opportunity: {opp['text']}."))
            out.append({
                "from_sku_id": sid, "from_display_name": small["display_name"],
                "sku_id": big["sku_id"], "display_name": big["display_name"],
                "billing_price_inr": big["billing_price_inr"], "available_stock_units": st["available_stock_units"],
                "unit_saving_pct": round(saving * 100, 1), "flagged": flagged,
                "suggested_trial_qty": int(trial), "reasons": [r.as_dict() for r in reasons],
            })
    out.sort(key=lambda x: (not x["flagged"], -x["unit_saving_pct"]))
    return out


def cross_sell_allowed(*, core_items_in_order: int, offers_made: int, retailer_mood: str = "positive",
                       declined_skus: set[str] | None = None, sku_id: str | None = None) -> dict:
    """Runtime gate used by the agent before making a cross-sell/upsell offer.

    Allowed only after at least one core item is captured, while the retailer is cooperative,
    at most MAX_CROSS_SELL_OFFERS per call, and never repeating a declined SKU.
    """
    if retailer_mood in {"busy", "annoyed", "complaining", "declined", "angry"}:
        return {"allowed": False, "reason": f"Retailer is {retailer_mood}; do not cross-sell."}
    if core_items_in_order < 1:
        return {"allowed": False, "reason": "Capture the core replenishment order first."}
    if offers_made >= MAX_CROSS_SELL_OFFERS:
        return {"allowed": False, "reason": f"Already made {offers_made} offers this call (max {MAX_CROSS_SELL_OFFERS})."}
    if sku_id and declined_skus and sku_id in declined_skus:
        return {"allowed": False, "reason": "Retailer already declined this product; do not repeat."}
    return {"allowed": True, "reason": "OK to make one short, relevant suggestion."}


# ---------------------------------------------------------------------------
# 5. Escalation
# ---------------------------------------------------------------------------
def unusual_quantity(qty: int, avg_monthly_qty: float | None) -> dict:
    """Quantities far above normal are confirmed explicitly and flagged (possible error)."""
    if not avg_monthly_qty or avg_monthly_qty <= 0:
        return {"unusual": False}
    multiple = qty / avg_monthly_qty
    if multiple > UNUSUAL_QTY_MULTIPLE:
        return {"unusual": True, "multiple": round(multiple, 1),
                "action": "Re-confirm the quantity; if confirmed, accept (within stock) and flag for review."}
    return {"unusual": False, "multiple": round(multiple, 1)}


def escalation_decision(*, complaint: bool = False, human_requested: bool = False,
                        discount_or_credit_request: bool = False, abusive: bool = False,
                        legal_threat: bool = False, failed_turns: int = 0,
                        unusual_qty_confirmed: bool = False) -> dict:
    """Deterministic escalation rules. Highest-priority trigger wins.

    Returns {"escalate": bool, "type": str|None, "priority": "HIGH"|"MEDIUM"|None, "reason": str, "action": str}
    """
    rules = [
        (legal_threat, "LEGAL", "HIGH", "Legal language used.",
         "Stop selling, apologise, escalate to sales manager."),
        (abusive, "ABUSIVE", "HIGH", "Retailer is angry/abusive.",
         "De-escalate politely, end the call, hand over to a human."),
        (human_requested, "HUMAN_REQUEST", "HIGH", "Retailer asked for a human representative.",
         "Do not obstruct: record the request and offer a callback from the sales rep."),
        (complaint, "COMPLAINT", "MEDIUM", "Complaint about a previous order/delivery.",
         "Acknowledge, log the complaint with details, escalate; continue ordering only if the retailer wants."),
        (discount_or_credit_request, "COMMERCIAL_TERMS", "MEDIUM", "Discount/credit/payment-terms request.",
         "Do not promise anything; record and escalate to the sales rep."),
        (failed_turns >= FAILED_TURNS_LIMIT, "UNDERSTANDING_FAILURE", "MEDIUM",
         f"{failed_turns} consecutive turns not understood.", "Offer a callback from a human representative."),
        (unusual_qty_confirmed, "UNUSUAL_ORDER", "MEDIUM", "Order far above normal volume was confirmed.",
         "Accept within stock and flag for sales-rep review."),
    ]
    for hit, kind, priority, reason, action in rules:
        if hit:
            return {"escalate": True, "type": kind, "priority": priority, "reason": reason, "action": action}
    return {"escalate": False, "type": None, "priority": None, "reason": "No escalation trigger.", "action": "Continue."}


# ---------------------------------------------------------------------------
# 1. When to call
# ---------------------------------------------------------------------------
def _window_status(start: str | None, end: str | None, now: datetime) -> dict:
    s, e = _parse_hhmm(start), _parse_hhmm(end)
    if not s or not e:
        return {"status": "NO_WINDOW", "call_at": now.isoformat(timespec="minutes")}
    t = now.time()
    if s <= t < e:
        return {"status": "IN_WINDOW", "call_at": now.isoformat(timespec="minutes")}
    if t < s:
        return {"status": "LATER_TODAY", "call_at": datetime.combine(now.date(), s).isoformat(timespec="minutes")}
    return {"status": "NEXT_DAY",
            "call_at": datetime.combine(now.date() + timedelta(days=1), s).isoformat(timespec="minutes")}


def _pending_callbacks(conn: sqlite3.Connection, now: datetime) -> dict[str, dict]:
    out = {}
    for r in conn.execute("SELECT * FROM callbacks WHERE status = 'PENDING' ORDER BY created_at"):
        due_at = None
        try:
            due_at = datetime.fromisoformat(r["requested_time"]) if r["requested_time"] else None
        except ValueError:
            pass
        if due_at is None or due_at <= now + timedelta(hours=12):
            out[r["retailer_id"]] = {**dict(r), "is_due_now": due_at is None or due_at <= now}
    return out


def call_priority(retailer: dict, history: list[dict], *, max_order_value: float, days_elapsed: int = 0,
                  callback: dict | None = None) -> dict:
    """Score one retailer. Hard rule: Do-Not-Call retailers are never eligible."""
    rid = retailer["retailer_id"]
    if retailer["do_not_call"]:
        return {"retailer_id": rid, "eligible": False, "score": 0.0, "due_ratio": None,
                "reasons": [Reason("DO_NOT_CALL", "Retailer opted out of calls.").as_dict()]}
    freq = retailer.get("purchase_frequency_days") or 30
    days_since = min((h["days_since_last_order"] for h in history), default=freq) + days_elapsed
    due_ratio = days_since / freq
    sku_due = []
    for h in history:
        cycle = 30.0 * h["last_order_qty"] / h["avg_monthly_qty"] if h["avg_monthly_qty"] else float("inf")
        sku_due.append((h["days_since_last_order"] + days_elapsed) / cycle >= 1)
    lapse = sum(sku_due) / len(sku_due) if sku_due else 0.0
    seg = (retailer.get("retailer_segment") or "").lower()
    seg_key = "rural" if retailer.get("is_rural") else next((k for k in SEGMENT_SCORES if k in seg), "low")
    comps = {
        "due": _due_component(due_ratio),
        "value": _clip01((retailer.get("typical_order_value_inr") or 0) / max_order_value) if max_order_value else 0,
        "segment": SEGMENT_SCORES[seg_key],
        "lapse": _clip01(lapse),
        "callback": 1.0 if callback else 0.0,
    }
    score = sum(CALL_WEIGHTS[k] * v for k, v in comps.items())

    reasons = []
    if callback:
        callback_reason = callback.get("reason") or ""
        if callback_reason.startswith("Call failed:"):
            description = "Automatic retry scheduled after a call failure."
        else:
            description = "Callback scheduled." if not callback_reason else f"Callback scheduled ({callback_reason})."
        reasons.append(Reason("CALLBACK_DUE", description))
    if due_ratio >= 1:
        reasons.append(Reason("OVERDUE", f"Last order {days_since} days ago vs usual every {freq} days "
                                         f"({due_ratio:.1f}x)."))
    elif due_ratio >= CALL_DUE_THRESHOLD:
        reasons.append(Reason("DUE_SOON", f"{days_since} of usual {freq} days since last order."))
    else:
        reasons.append(Reason("NOT_DUE", f"Ordered {days_since} days ago; usual cycle {freq} days."))
    if lapse >= 0.5:
        reasons.append(Reason("MANY_SKUS_LAPSED", f"{lapse:.0%} of regular SKUs are past their reorder point."))
    if comps["value"] >= 0.5:
        reasons.append(Reason("HIGH_VALUE", f"Typical order Rs {retailer.get('typical_order_value_inr'):,.0f}."))
    eligible = due_ratio >= CALL_DUE_THRESHOLD or lapse >= CALL_LAPSE_THRESHOLD or callback is not None
    return {"retailer_id": rid, "eligible": eligible, "score": round(score, 3), "due_ratio": round(due_ratio, 2),
            "days_since_last_order": days_since, "purchase_frequency_days": freq,
            "lapsed_sku_share": round(lapse, 2), "components": {k: round(v, 3) for k, v in comps.items()},
            "reasons": [r.as_dict() for r in reasons]}


def daily_call_list(*, now: datetime | None = None, days_elapsed: int = 0, include_ineligible: bool = False,
                    conn: sqlite3.Connection | None = None) -> list[dict]:
    """Prioritised call list: eligible retailers sorted by score, each with a call time from its window."""
    now = now or datetime.now()
    with _use(conn) as c:
        retailers = repo.list_retailers(conn=c)
        max_value = max((r.get("typical_order_value_inr") or 0 for r in retailers), default=0)
        callbacks = _pending_callbacks(c, now)
        out = []
        for r in retailers:
            history = repo.get_purchase_history(r["retailer_id"], c)
            pr = call_priority(r, history, max_order_value=max_value, days_elapsed=days_elapsed,
                               callback=callbacks.get(r["retailer_id"]))
            if not pr["eligible"] and not include_ineligible:
                continue
            window = _window_status(r.get("calling_window_start"), r.get("calling_window_end"), now)
            if pr["eligible"]:
                pr["reasons"].append({"code": f"WINDOW_{window['status']}",
                                      "text": f"Preferred window {r.get('preferred_calling_window') or 'n/a'}; "
                                              f"call at {window['call_at'][11:16]}."})
            out.append({
                **pr,
                "retailer_name": r["retailer_name"], "city": r["city"], "language": r["preferred_language"],
                "distributor_id": r["distributor_id"], "calling_window": r.get("preferred_calling_window"),
                "window_status": window["status"], "call_at": window["call_at"],
                "do_not_call": r["do_not_call"],
            })
    out.sort(key=lambda x: (not x["eligible"], -x["score"], x["retailer_id"]))
    for i, row in enumerate(out, 1):
        row["rank"] = i if row["eligible"] else None
    return out


# ---------------------------------------------------------------------------
# Combined call plan (fed into the agent's system prompt in Phase 4)
# ---------------------------------------------------------------------------
def build_call_plan(retailer_id: str, *, days_elapsed: int = 0, now: datetime | None = None,
                    conn: sqlite3.Connection | None = None) -> dict:
    """Everything the agent should know before dialling: priority, core recs, cross-sell, upsell."""
    now = now or datetime.now()
    own = conn is None
    c = conn or get_connection()
    try:
        retailer = repo.get_retailer(retailer_id, c)
        if retailer is None:
            raise KeyError(f"Unknown retailer {retailer_id}")
        history = repo.get_purchase_history(retailer_id, c)
        max_value = c.execute("SELECT MAX(typical_order_value_inr) FROM retailer_preferences").fetchone()[0] or 0
        callback = _pending_callbacks(c, now).get(retailer["retailer_id"])
        priority = call_priority(retailer, history, max_order_value=max_value, days_elapsed=days_elapsed,
                                 callback=callback)
        window = _window_status(retailer.get("calling_window_start"), retailer.get("calling_window_end"), now)
        core = recommend_skus(retailer_id, days_elapsed=days_elapsed, conn=c)
        xsell = cross_sell_candidates(retailer_id, conn=c)
        upsell = upsell_candidates(retailer_id, conn=c)
        opp = parse_opportunity(retailer.get("cross_sell_opportunity"), repo.list_products(conn=c))
        as_of = _as_of(c)
    finally:
        if own:
            c.close()
    return {
        "retailer": retailer,
        "as_of_date": as_of.isoformat(),
        "call_day": (as_of + timedelta(days=days_elapsed)).isoformat(),
        "can_call": not retailer["do_not_call"],
        "priority": priority,
        "window": window,
        "core_recommendations": core["recommendations"],
        "unavailable_regulars": core["unavailable_regulars"],
        "suggested_order_value_inr": core["suggested_order_value_inr"],
        "cross_sell": xsell,
        "upsell": upsell[:1],
        "opportunity": opp,
        "rules": {
            "max_cross_sell_offers": MAX_CROSS_SELL_OFFERS,
            "cross_sell_only_after_core_order": True,
            "never_exceed_stock": True,
            "unusual_qty_multiple": UNUSUAL_QTY_MULTIPLE,
        },
    }
