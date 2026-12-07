# Business Logic: How the Agent Decides

This document explains the five decisions the brief asks about: **when to call, what to recommend, how much,
when to cross-sell, and when to escalate.** All logic is in `backend/app/scoring.py` and uses transparent
mathematical scoring, not a black-box model:

- Every score is a weighted sum of components scaled 0–1.
- Every decision returns **reason codes** that the agent can say out loud and the call list can display.
- All weights and thresholds sit in one block at the top of `scoring.py`, so they can be tuned from call outcomes.

**Time model.** The purchase data is a snapshot as of **2026-11-20**: every `Order_Date + Days_Since_Last_Order`
lands on that date. Recency is measured from the snapshot, and the `days_elapsed` parameter simulates calling on
later days. Calling windows use the real clock time.

---

## 1. When to call a retailer

### Hard rules (applied before any scoring)
| Rule | Effect |
|---|---|
| `Do_Not_Call_Flag = Yes`, or the retailer said "don't call again" on a previous call (stored in `dnc_requests`) | Never called; shown as `DO_NOT_CALL` |
| Outside the preferred calling window | Not skipped; scheduled at the window start (`LATER_TODAY` / `NEXT_DAY`) |

### Eligibility
A retailer goes on today's list if **any** of these is true:
- **Due:** days since last order ÷ usual purchase frequency ≥ **0.8**
- **Lapsed:** ≥ **70%** of their regular SKUs are past their individual reorder point
- **Callback due:** they asked to be called back (from a previous call)

The lapse trigger matters because the retailer-level frequency and the SKU-level patterns don't always agree.
For example, R002 ordered *something* 16 days ago (cycle 27 days, so not "due"), but 8 of its 10 regular SKUs have
run past their cover.

### Priority score (sorts the eligible list)
```
CallPriority = 0.40 · due        min(days_since / frequency, 2) / 2
             + 0.25 · value      typical_order_value / max typical_order_value
             + 0.15 · segment    High 1.0 | Medium 0.6 | Low 0.3 | Rural/Semi-urban 0.3
             + 0.10 · lapse      share of regular SKUs past their reorder point
             + 0.10 · callback   1 if a requested callback is due
```

**Worked example: R011 Ganesh Traders (Tamil, High segment), rank #1 on the call list**

| Component | Calculation | Value |
|---|---|---|
| due | 11 days since last order ÷ every 5 days = 2.2 → capped at 2 → 2/2 | 1.000 |
| value | ₹16,449 ÷ ₹17,615 (max) | 0.934 |
| segment | High | 1.000 |
| lapse | 4 of 10 SKUs past reorder point | 0.400 |
| callback | none | 0 |
| **score** | 0.40·1 + 0.25·0.934 + 0.15·1 + 0.10·0.4 | **0.823** |

Window 17:00–19:00 → at 16:00 the status is `LATER_TODAY`, call at 17:00.
Reasons shown: `OVERDUE`: "Last order 11 days ago vs usual every 5 days (2.2x)", `HIGH_VALUE`.

**Result on the data:** 44 of 100 retailers are eligible on the snapshot day. The 3 DNC retailers (R001, R025, R082)
are excluded. R001 Sharma Traders, the retailer in the brief's sample call, is one of them.

---

## 2. What products to recommend

Candidates are the SKUs **the retailer already buys** (their purchase history). Stock always comes from the
retailer's **mapped distributor**.

1. Estimate each SKU's reorder cycle: `cycle_days = 30 × last_order_qty ÷ avg_monthly_qty`
   (how long the last order should last at the normal selling rate).
2. `due_ratio = days_since_last_order ÷ cycle_days`. A SKU is **due** at ≥ 0.8 and **overdue** at ≥ 1.0.
3. Score:
```
RecScore = 0.35 · due          min(due_ratio, 2) / 2
         + 0.25 · velocity     avg_monthly_qty / retailer's highest avg_monthly_qty
         + 0.20 · value        SKU's share of the retailer's monthly purchase value (qty × billing price)
         + 0.10 · brand_pref   1 if brand ∈ Preferred_Brands
         + 0.10 · stock_conf   Available 1.0 | Low stock 0.6
```
4. Selection:
   - **Out-of-stock SKUs are never offered.** They're listed separately so the agent can explain if the retailer asks.
   - Take the due SKUs in score order (max 5).
   - If fewer than 3 are due, top up with the best regular items.
   - A flagged replenishment opportunity (e.g. *"Saffola Gold replenishment"*) is always included if in stock.

**Worked example: R011, Parachute Advansed Jasmine 200 ml (P004)**

| Component | Calculation | Value |
|---|---|---|
| due | cycle = 30 × 17 ÷ 27 = 18.9 days; 40 ÷ 18.9 = 2.12 → capped | 1.000 |
| velocity | 27 ÷ 34 (R011's top SKU) | 0.794 |
| value | ₹2,592 of ₹27,512 monthly | 0.094 |
| brand_pref | Parachute not in preferred brands | 0 |
| stock_conf | 100 units, Available | 1.0 |
| **score** | 0.35 + 0.25·0.794 + 0.20·0.094 + 0 + 0.10 | **0.667** |

The agent says: *"Jasmine 200 ml last time 17 liye the, 40 din ho gaye. Is baar 28 bhej doon?"*

---

## 3. How much to recommend

```
need      = avg_monthly_qty × days_since_last_order / 30      units sold since the last order
base      = round(0.6 × need + 0.4 × last_order_qty)          blend demand with the retailer's habit
suggested = clamp(base, MOQ_Units, Available_Stock_Units)     never below MOQ, never above stock
```
- P004 for R011: need = 27 × 40/30 = 36 → base = round(0.6·36 + 0.4·17) = **28**, stock 100 → **28**.
- If stock is below `base`, the suggestion is capped and flagged `CAPPED_BY_STOCK`. The agent says how many are
  available and asks whether to revise or follow up (scenario CS13).
- The suggestion is an **opening offer, never forced.** The retailer's own number wins, as long as it's within stock.
- Quantities above **3× average monthly volume** are re-confirmed and flagged for review (`unusual_quantity`),
  which protects against mishearing ("thirty" vs "thirteen").

---

## 4. When to cross-sell (and upsell)

### What
| Type | Candidates | Score / rule |
|---|---|---|
| **Cross-sell** | SKUs the retailer does **not** buy, from product lines it doesn't carry, **in stock** | `0.40·explicit + 0.30·peer + 0.20·brand_pref + 0.10·category_fit` ≥ **0.40** |
| **Upsell (trade-up)** | Next bigger pack of a line the retailer buys, in stock, **cheaper per ml/g** | Flagged trade-up first, then the largest per-unit saving |

- **explicit:** SKU matches the retailer's `Cross_Sell_Opportunity`, parsed from free text:
  - *"Livon / Set Wet personal care cross-sell"* → P012–P015
  - *"Saffola Oats cross-sell"* → P009, P010
  - *"Parachute 200 ml to 500 ml trade-up"* → upsell P002 → P001
- **peer:** share of similar outlets (same outlet type + segment; widened to outlet type, then all retailers, if
  there are fewer than 5 peers) that stock the SKU.
- **brand_pref:** brand is in the retailer's preferred brands.
- **category_fit:** SKU is in one of the retailer's two strongest categories by value.
- **Trial quantity:** half the median peer monthly volume (min MOQ, max stock), so the offer stays low-risk for the
  retailer.

**Example, R011:**
- Cross-sell Saffola Peanut Butter 340 g: score 0.40, because 67% of similar outlets stock it and Saffola is a
  preferred brand. Trial quantity 5.
- Upsell Parachute 200 ml → 500 ml: flagged trade-up, 16% cheaper per ml. Trial quantity 3.

### When (runtime gate `cross_sell_allowed`)
- Only **after at least one core item is in the order**, so the retailer's own needs come first.
- Only while the retailer is cooperative, never when they're **busy, annoyed, complaining or have declined**.
- **At most 2 offers per call**, and a declined product is never offered again in the same call (scenario CS14:
  "relevant and non-pushy").

---

## 5. When to escalate to a human

`escalation_decision()` applies these rules in priority order. The first match wins.

| Priority | Trigger | Type | Agent action |
|---|---|---|---|
| HIGH | Legal language | `LEGAL` | Stop selling, apologise, escalate to sales manager |
| HIGH | Angry / abusive | `ABUSIVE` | De-escalate, end politely, hand over |
| HIGH | Asks for a person (CS10) | `HUMAN_REQUEST` | Don't obstruct: record and offer a callback from the sales rep |
| MEDIUM | Complaint about a previous order (CS06) | `COMPLAINT` | Acknowledge, log details, escalate; continue ordering only if the retailer wants |
| MEDIUM | Discount / credit / payment terms (CS08) | `COMMERCIAL_TERMS` | Promise nothing, record, escalate |
| MEDIUM | 3 consecutive turns not understood (CS18) | `UNDERSTANDING_FAILURE` | Offer a human callback |
| MEDIUM | Confirmed order > 3× normal volume | `UNUSUAL_ORDER` | Accept within stock, flag for review |

These cases are **not** escalated but handled by the agent itself:
- Busy → callback (CS02)
- Not interested → polite close, no order (CS09)
- "Don't call again" → DNC recorded, so the retailer drops off every future call list (CS16)
- Wrong person answers → no history disclosed (CS15)
- Competitor promotion mentioned → market insight logged (CS19)

---

## Tuning & next steps
- All weights and thresholds are constants at the top of `scoring.py`.
- In production, use logged call outcomes (accepted / declined / quantity changed) to fit the weights, and A/B test
  the thresholds per market.
- The natural ML upgrades are demand forecasting for quantities and collaborative filtering for cross-sell. The
  reason-code interface stays the same, so the agent and UI don't change.
