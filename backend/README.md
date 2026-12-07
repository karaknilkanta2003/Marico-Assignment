# Backend: Marico AI Telecalling Agent

## Setup (Windows)
```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env        # then add GEMINI_API_KEY (needed from Phase 4)
```

## Phase 1: Load the data
```bash
python -m app.data_loader            # Excel -> data/marico.db + docs/data_assumptions.md
python -m app.data_loader --reset    # also wipe orders/callbacks/escalations/call logs
python -m app.data_loader --excel path\to\file.xlsx --db path\to\other.db --no-report
```
The loader cleans and validates the workbook, logs every data-quality finding (also stored in the
`data_quality_issues` table) and writes [`docs/data_assumptions.md`](../docs/data_assumptions.md).
Reloading replaces master data but keeps captured orders unless `--reset` is given.

## Tests
```bash
python -m pytest -q
```

## Modules (Phase 1)
| File | Purpose |
|---|---|
| `app/config.py` | Paths, env vars, stock thresholds, language codes |
| `app/db.py` | SQLite connection + schema (master and operational tables) |
| `app/data_loader.py` | Pandas pipeline: read → standardise → validate/repair → derive → SQLite → report |
| `app/repository.py` | Query helpers: retailers, preferences, products, fuzzy product search, stock, history, context |

### Key repository functions
- `get_retailer(id)` / `find_retailer_by_contact(contact_id)`: profile + preferences + effective DNC
- `get_purchase_history(id)`: SKU profile with price and stock at the retailer's distributor
- `get_retailer_context(id)`: everything needed before a call
- `get_stock(distributor_id, sku_id)` / `get_stock_for_retailer(retailer_id, sku_id)`
- `search_products(query, retailer_id=None)`: spoken product → SKU candidates, with `ambiguous`/`needs`
  flags (e.g. "Parachute small bottle" → ask pack size; "Saffola 1 litre" → Gold or Active?)

## Phase 2: Recommendation engine (`app/scoring.py`)
Mathematical scoring with reason codes. Full formulas and worked examples are in
[`docs/business_logic.md`](../docs/business_logic.md).

| Function | Decision |
|---|---|
| `daily_call_list(now=, days_elapsed=)` | When to call: eligible retailers ranked by priority, with call time from their window |
| `recommend_skus(retailer_id)` | What to recommend: due, in-stock SKUs from purchase history |
| `suggest_quantity(...)` | How much: blend of demand since last order and last order size, capped by MOQ and stock |
| `cross_sell_candidates()` / `upsell_candidates()` / `cross_sell_allowed()` | What and when to cross-sell or trade up |
| `escalation_decision()` / `unusual_quantity()` | When to hand over to a human |
| `build_call_plan(retailer_id)` | Everything above for one retailer (fed to the agent's prompt in Phase 4) |

```bash
python -c "from app.scoring import daily_call_list; [print(r['rank'], r['retailer_id'], r['score'], r['call_at']) for r in daily_call_list()[:10]]"
```
