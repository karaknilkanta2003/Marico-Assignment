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

## Phase 3: Order cart and quantity understanding
The cart lives in the backend, not in Gemini's memory. One `Order` per call, bound to the retailer and
their mapped distributor.

| File | Purpose |
|---|---|
| `app/units.py` | Spoken quantity → whole pieces: digits, English and Hindi number words ("pandrah", "do sau"), dozens ("ek darjan", "aadha darjan"), litres/kg via pack size, "same as last time". Boxes, vague amounts, ranges and fractions return `NEEDS_CLARIFICATION`, so the agent asks instead of guessing. |
| `app/order_state.py` | `Order`: `add_item`, `update_item` (absolute or "5 more"/"2 kam"), `remove_item`, `summary` (read-back), `confirm`, `cancel`, `snapshot`, `to_record`. Validates SKU, stock at the mapped distributor and MOQ; flags unusual quantities. |

Result codes: `OK`, `EXCEEDS_STOCK` (with `available`), `OUT_OF_STOCK`, `BELOW_MOQ`, `UNKNOWN_SKU`,
`AMBIGUOUS_SKU` (with `candidates`), `NEEDS_CLARIFICATION`, `INVALID_QUANTITY`, `ALREADY_IN_ORDER`,
`NOT_IN_ORDER`, `EMPTY_ORDER`, `NOT_READ_BACK`, `CHANGED_SINCE_READ_BACK`, `ORDER_LOCKED`.

Status flow: `DRAFT → READ_BACK → CONFIRMED` (or `CANCELLED`). Any change after the read-back returns the
order to `DRAFT`, so `confirm()` only succeeds for exactly what the retailer last heard. Stock is re-checked
at confirmation, and confirmed orders are saved to the `orders` / `order_items` tables.

```bash
set PYTHONIOENCODING=utf-8          # Windows console: lets the ₹ sign print
python -c "from app.order_state import Order; o=Order('R002'); print(o.add_item('P004','ek darjan')['message']); print(o.add_item('P008',10)['message']); print(o.summary()['read_back_text'])"
```

## Phase 4: Agent, tools and Gemini
"Gemini runs the conversation; the backend owns the facts." One `CallSession` per call binds the retailer,
their distributor and the order cart on the server. Gemini (or the free mock agent) can only act through tools.

| File | Purpose |
|---|---|
| `app/tools.py` | 20 tool declarations + `CallSession.handle(name, args)`: identity check, recommendations, product search, stock (with in-stock alternatives), add/update/remove, read-back, confirm, cross-sell offer and response, callback, complaint, escalation, do-not-call, market insight, unclear-input counter, language switch, end call. Writes callbacks, complaints, escalations, DNC, insights, orders and the call log to SQLite. |
| `app/prompts.py` | System instruction built per call: persona, language, call flow, hard rules. Contains **no purchase history**: that comes only from `get_recommendations`, which is blocked until the shop is confirmed (CS15). |
| `app/gemini_session.py` | `GeminiLiveCall`: Gemini Live speech-to-speech (16 kHz in / 24 kHz out, transcripts, tool calls, barge-in) for Phase 5. `GeminiTextAgent`: same prompt and tools over text chat. |
| `app/mock_agent.py` | **Free** rule-based agent (Hindi/Hinglish/English keywords) that drives the same tools. No API key, no cost. |
| `app/cli_call.py` | Talk to the agent in the terminal, typing as the retailer. |

Safety built into the tools (not just the prompt):
- History, recommendations and ordering are blocked until `confirm_identity`; a wrong person gets nothing.
- `confirm_order` needs `retailer_said_yes=true` **and** an unchanged read-back; `end_call(ORDERED)` is refused
  for an unconfirmed order, and unconfirmed carts are cancelled at the end of the call.
- There is no discount tool at all; discount/credit requests can only be escalated.
- Cross-sell offers only after a core item, max 2 per call, never when busy/complaining, never a declined SKU.
- 3 unclear turns → escalate (CS18). "Don't call again" → DNC, so the retailer leaves every future call list.

```bash
set PYTHONIOENCODING=utf-8
python -m app.cli_call R002                    # free mock agent
python -m app.cli_call R002 --show-tools       # also show every tool call and the live cart
python -m app.cli_call R002 --mode gemini      # Gemini text chat (needs GEMINI_API_KEY + GEMINI_TEXT_MODEL)
```
Try: `haan ji` → `haan bhej do` → `Saffola Active 10` → `haan` → `bas` → `nahi` → `haan`.
All tests run offline: Gemini objects are tested with fakes, conversations with the mock agent.

## Phase 5: FastAPI server, call WebSocket and outputs
```bash
.venv\Scripts\activate
uvicorn app.main:app --reload --port 8000      # API docs: http://localhost:8000/docs
```
On first start the database is built from the Excel file if `data/marico.db` is missing.

| File | Purpose |
|---|---|
| `app/main.py` | FastAPI app, CORS for the React dev server (`localhost:5173`), `/health` (which call modes can run). |
| `app/routers/retailers.py` | `GET /retailers`, `GET /retailers/{id}` (profile, history, call plan), `GET /call-list`. |
| `app/routers/orders.py` | `GET /orders`, `GET /orders/{id}`, `POST /orders` (mock distributor OMS), `GET /callbacks`, `/escalations`, `/complaints`, `/market-insights`, `/call-logs`, `/call-logs/{call_id}`. |
| `app/ws_bridge.py` | `ws://localhost:8000/ws/call/{retailer_id}?mode=auto|live|text|mock`: one socket = one call. |
| `app/outputs.py` | JSON hand-off files under `outputs/`. |

**Call modes.** `mock` is free and always available (typed input). `text` = Gemini text chat (free AI Studio
key + `GEMINI_TEXT_MODEL`). `live` = Gemini Live voice (key + `GEMINI_LIVE_MODEL`). `auto` always runs the
local mock. Select Gemini modes explicitly and use a Free-tier project with billing disabled.

**WebSocket messages**

| Direction | Message |
|---|---|
| Browser → server | binary PCM16 16 kHz mono mic chunk (live) |
| Browser → server | `{"type":"text","text":"..."}` typed retailer turn (any mode) |
| Browser → server | `{"type":"control","action":"end_call"}` / `"mic_off"` |
| Server → browser | binary PCM16 24 kHz agent audio (live) |
| Server → browser | `call_start` (call id, mode, retailer, audio formats) |
| Server → browser | `transcript` `{role, text, final}`: partial lines while speaking (live), then the final line |
| Server → browser | `cart_update` `{order}`, `tool_event` `{name, args, status, ok, message}` |
| Server → browser | `interrupted` (stop playback, barge-in), `turn_complete`, `error` `{code, message}` |
| Server → browser | `call_end` `{outcome, order_id, call}` (full call log), then the socket closes |

Refused before the call starts: Do-Not-Call retailers, unknown retailers, a mode that is not configured.
If the browser disconnects mid-call the call is saved as `ABANDONED` and any draft order stays unconfirmed.
If the user hangs up, the outcome is chosen from what happened (confirmed order, escalation, callback...).

**Outputs** (SQLite stays the source of truth):
```
outputs/orders/ORD-....json        confirmed order record, written at confirmation
outputs/callbacks/  escalations/  complaints/  market_insights/  dnc_requests/
outputs/call_logs/CALL-....json    transcript, tool calls, outcome, cross-sell offered/accepted
outputs/oms/ACK-....json           mock OMS acknowledgements
```
`POST /orders` with an order JSON is the mock distributor intake: it is `ACCEPTED` only if it matches the
order confirmed on the call (items, quantities, billing prices, total) and stock still covers it.

Try a free call without the frontend: open http://localhost:8000/docs for REST, or
`python -m app.cli_call R002` in the terminal (this also writes the JSON files).

## Phase 7: Testing
```bash
.venv\Scripts\python -m pytest -q                       # all backend tests (free, offline)
.venv\Scripts\python -m app.scenarios                   # 25 call scenarios with the free mock agent
.venv\Scripts\python scripts\make_test_report.py        # regenerate docs/test_report.md
```
With a Gemini key (uses your free AI Studio quota):
```bash
.venv\Scripts\python -m app.scenarios --mode gemini
.venv\Scripts\python scripts\make_test_report.py --mode gemini
set RUN_GEMINI_SCENARIOS=1 && .venv\Scripts\python -m pytest tests\test_scenarios.py -q
```

| File | What it covers |
|---|---|
| `app/scenarios.py` | CS01-CS19 from the workbook (the sheet has 19), L01-L03 languages (Hinglish, English, Tamil retailer), S01 refuse-then-callback, S02-S03 silence. Each runs a whole call on its own DB copy and checks the sheet's pass criteria against the call state and DB. A `None` turn = silence. |
| `tests/test_scenarios.py` | The scenarios as pytest tests (mock always; Gemini opt-in) and a check that every sheet scenario is covered. |
| `tests/test_reliability.py` | Silence (voice and typed), agent timeout, Gemini text and Live errors, wrong person + error, browser drop. |
| `scripts/make_test_report.py` | Runs pytest + vitest + scenarios and writes `docs/test_report.md`, with a manual checklist for voice. |

**Reliability behaviour** (in `ws_bridge.py`):
- Silence: retailer quiet for `SILENCE_TIMEOUT_S` (10 s, voice) or `TYPED_SILENCE_TIMEOUT_S` (90 s, typed) after the
  agent finished → the agent asks once if they can hear; a second silence → callback booked, call ends `CALLBACK`.
- Agent failure (Gemini error, or no typed reply within `AGENT_TURN_TIMEOUT_S`) → error shown, callback booked
  (not for do-not-call or a wrong person), call saved `ABANDONED`, draft order never confirmed.
- Browser drop → call saved `ABANDONED`, draft order never confirmed.
