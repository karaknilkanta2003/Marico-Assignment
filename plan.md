# Implementation Plan: AI-Powered General Trade Telecalling Agent (Marico Build Challenge)

**Goal:** Build a working AI sales agent that calls a General Trade retailer, talks naturally in the retailer's language, recommends products from purchase history, checks distributor stock, captures and confirms an order, and outputs a structured order record. Submit it with architecture, business logic, impact and roadmap write-ups.

**Guiding principle:** *Gemini runs the conversation, and the backend owns the facts.* Prices, stock, SKUs, quantities and order totals always come from SQLite through function calls. The model never invents them.

**Build order:** Data layer → Scoring engine → Tools + order state → FastAPI + Gemini Live (text mode) → WebSocket voice bridge → React UI → Scenario testing → Docs + demo.

---

## 0. Final Deliverables Checklist

| # | Deliverable | Output in repo |
|---|---|---|
| A | Working prototype (end-to-end voice call) | `backend/` + `frontend/` + run instructions in `README.md` |
| B | Product & technology architecture + scale roadmap (5 lakh outlets/day) | `docs/architecture.md` + diagram |
| C | Business logic (when to call, what/how much to recommend, cross-sell, escalate) | `docs/business_logic.md` |
| D | Business impact assessment | `docs/business_impact.md` |
| E | Future roadmap (prototype → production) | `docs/roadmap.md` |
| – | Test results for all 19 supplied Call_Scenarios and rehearsal of the six live surprise scenarios | `backend/tests/` + `docs/test_report.md` |
| – | Demo video / live demo script | `docs/demo_script.md` |

---

## 1. Tech Stack

| Layer | Choice | Role in this project |
|---|---|---|
| **Frontend** | React.js (Vite) | Call screen: start/end call, mic capture, audio playback, live transcript, retailer context, live order cart, final order JSON, call list |
| **Backend** | Python FastAPI | REST APIs (retailers, call list, orders, callbacks, escalations) + WebSocket endpoint that bridges the browser to Gemini Live |
| **Voice AI** | Gemini Live API (`google-genai` SDK) | Real-time **speech-to-speech**: listens, understands Hindi/English/regional languages, replies with native audio. Replaces separate STT + TTS. Also gives input/output transcripts. |
| **Database** | SQLite | Excel data + orders, callbacks, escalations, call logs |
| **Data Analysis** | Pandas | Load/clean the Excel, compute features (due ratio, avg qty, similar-retailer baskets) |
| **Recommendation** | Mathematical scoring | Weighted formulas for call priority, SKU recommendation, suggested qty, cross-sell (no ML training needed; fully explainable) |
| **Integration** | LLM Function Calling | Gemini calls backend tools (`check_stock`, `add_to_order`, `confirm_order`, …) during the live conversation |
| **Communication** | WebSocket | Browser ⇄ FastAPI (audio chunks + JSON events) and FastAPI ⇄ Gemini Live (SDK-managed WebSocket) |
| **Deployment** | Localhost | `uvicorn` on :8000, React dev server on :5173 |

> Rule from the brief: **no real outbound calls.** The "call" is simulated in the browser using synthetic contact IDs (`TEST-xxxx`).

### Why Gemini Live fits
- One model handles listening, reasoning and speaking, so latency is low and the call feels natural rather than like an IVR.
- Native multilingual audio handles the Hindi ↔ English switch in one session.
- Supports **function calling inside the live session**, so stock checks and order updates happen mid-conversation.
- Supports **barge-in**: the retailer can interrupt the agent, like a real call.

### Audio format (Gemini Live requirements)
- **Input:** 16-bit PCM, 16 kHz, mono (browser mic → AudioWorklet → downsample → send as binary chunks).
- **Output:** 16-bit PCM, 24 kHz, mono (play back via Web Audio API).
- Enable **input and output audio transcription** in the session config to show the transcript and store call logs.
- Model: use the current Gemini Live native-audio model (e.g. `gemini-2.5-flash-native-audio-*`). Check the Gemini API docs for the latest name and keep it in `.env` as `GEMINI_LIVE_MODEL`.

### Setup
```bash
# Backend
cd backend
python -m venv .venv && .venv\Scripts\activate
pip install fastapi "uvicorn[standard]" google-genai pandas openpyxl pydantic python-dotenv pytest

# Frontend
cd frontend
npm create vite@latest . -- --template react
npm install
```
`.env` (backend): `GEMINI_API_KEY=...`, `GEMINI_LIVE_MODEL=...`, `DB_PATH=data/marico.db`

---

## 2. System Architecture

```
┌──────────────────────────── React.js (localhost:5173) ────────────────────────────┐
│ Call List │ Call Screen: [Start Call] mic 🎤 → AudioWorklet (16kHz PCM)            │
│           │ Live transcript │ Retailer context │ Order cart │ Final order JSON    │
└───────────────────────┬───────────────────────────────▲───────────────────────────┘
          audio chunks  │  WebSocket  /ws/call/{retailer_id}   audio (24kHz) + JSON events
                        ▼                               │
┌──────────────────────────── FastAPI (localhost:8000) ─────────────────────────────┐
│  ws_bridge.py ── session per call ─────────────► Gemini Live API (google-genai)    │
│       │   ◄── audio / transcript / tool_call ───   • system prompt (retailer ctx)  │
│       │                                            • tool declarations             │
│       ▼  tool_call                                                                 │
│  tools.py  ──► order_state.py (cart, validation)                                   │
│       │    ──► scoring.py (recommendations, qty, cross-sell)                       │
│       │    ──► repository.py ──► SQLite (marico.db)                                │
│       ▼  tool_response → back to Gemini                                            │
│  REST: GET /retailers, GET /call-list, GET /orders, POST /orders (mock OMS),       │
│        GET /callbacks, GET /escalations, GET /call-logs                            │
└────────────────────────────────────────────────────────────────────────────────────┘
                        │ confirmed order
                        ▼
          orders table + outputs/orders/ORD-xxxx.json  (simulated distributor OMS)
```

**Messages over the browser WebSocket**
| Direction | Type | Payload |
|---|---|---|
| Browser → Server | binary | raw PCM16 16 kHz mic chunk |
| Browser → Server | `{"type":"control","action":"end_call"}` | end call |
| Server → Browser | binary | PCM16 24 kHz agent audio |
| Server → Browser | `{"type":"transcript","role":"agent"/"retailer","text":...}` | live captions |
| Server → Browser | `{"type":"cart_update","items":[...],"total":...}` | live order cart |
| Server → Browser | `{"type":"tool_event","name":...,"args":...,"result":...}` | debug panel |
| Server → Browser | `{"type":"call_end","outcome":"ORDERED","order":{...}}` | final result |
| Server → Browser | `{"type":"interrupted"}` | stop audio playback (barge-in) |

---

## 3. Project Structure

```
MArico/
├── Marico_Synthetic_Data.xlsx
├── plan.md
├── README.md
├── backend/
│   ├── .env                      # GEMINI_API_KEY (never commit)
│   ├── data/marico.db            # SQLite built from Excel
│   ├── app/
│   │   ├── main.py               # FastAPI app, CORS, routers
│   │   ├── config.py             # env vars, model name, constants
│   │   ├── db.py                 # SQLite connection + table creation
│   │   ├── data_loader.py        # Pandas: Excel → SQLite, cleaning, DQ report
│   │   ├── repository.py         # SQL query helpers
│   │   ├── scoring.py            # mathematical scoring: call priority, recs, qty, cross-sell
│   │   ├── order_state.py        # Order cart class + validation
│   │   ├── units.py              # quantity/unit parsing helpers (dozen, boxes, litres)
│   │   ├── tools.py              # Gemini function declarations + Python handlers
│   │   ├── prompts.py            # per-call system instruction builder
│   │   ├── gemini_session.py     # Gemini Live connect/config/send/receive
│   │   ├── ws_bridge.py          # /ws/call/{retailer_id}: browser ⇄ Gemini relay
│   │   ├── outputs.py            # write orders/callbacks/escalations/call logs
│   │   └── routers/
│   │       ├── retailers.py      # GET /retailers, /retailers/{id}, /call-list
│   │       └── orders.py         # GET/POST /orders, /callbacks, /escalations, /call-logs
│   ├── outputs/orders/           # ORD-xxxx.json
│   └── tests/
│       ├── test_order_state.py
│       ├── test_units.py
│       ├── test_scoring.py
│       └── test_scenarios.py     # CS01–CS19 in mock or Gemini text mode
├── frontend/
│   ├── src/
│   │   ├── App.jsx
│   │   ├── api.js                # REST calls
│   │   ├── hooks/useCallSocket.js     # WebSocket + audio streaming
│   │   ├── audio/mic-processor.js     # AudioWorklet: capture + downsample to 16 kHz PCM16
│   │   ├── audio/player.js            # queue & play 24 kHz PCM16, stop on interrupt
│   │   └── components/
│   │       ├── CallList.jsx           # today's prioritized retailers + reasons
│   │       ├── CallScreen.jsx         # start/end call, status, mic indicator
│   │       ├── RetailerCard.jsx       # profile, language, last orders, recommendations
│   │       ├── Transcript.jsx         # live captions
│   │       ├── OrderCart.jsx          # live items, qty, value, status
│   │       └── OrderOutput.jsx        # final JSON / callback / escalation record
│   └── package.json
└── docs/
    ├── architecture.md
    ├── business_logic.md
    ├── business_impact.md
    ├── roadmap.md
    ├── data_assumptions.md
    ├── test_report.md
    └── demo_script.md
```

---

## 4. Phase-by-Phase Implementation

### Phase 1: Data Layer with Pandas + SQLite (Day 1)

**Sheets and key columns:**
- `Retailer_Master`: Retailer_ID, Retailer_Name, City, State, Preferred_Language, Outlet_Type, Retailer_Segment, **Distributor_ID**, Synthetic_Contact_ID, Estimated_Monthly_Sales_INR
- `Product_Master`: SKU_ID, Brand, Product_Name, Pack_Size, Category, MRP_INR, **Distributor_Billing_Price_INR**, Selling_Unit, **MOQ_Units**
- `Purchase_History`: Retailer_ID, SKU_ID, Last/Previous_Order_Quantity_Units, Average_Monthly_Quantity_Units, Days_Since_Last_Order, last order date
- `Distributor_Inventory`: Distributor_ID, SKU_ID, **Available_Stock_Units**, Stock_Status (Available / Low stock / Out of stock), Last_Updated
- `Retailer_Preferences`: Preferred_Calling_Window, language, Preferred_Brands, Purchase_Frequency_Days, Typical_Order_Value_INR, Cross_Sell_Opportunity, **Do_Not_Call_Flag**
- `Call_Scenarios`: CS01–CS19 with Expected_Agent_Behaviour and Pass_Criteria. The workbook README and brief list 20 scenarios.

**Tasks:**
1. `data_loader.py` (Pandas): read every sheet, strip whitespace, standardise IDs and column names to snake_case, then insert into the predefined SQLite schema in one transaction.
2. Create app tables in `db.py`: `orders`, `order_items`, `callbacks`, `escalations`, `complaints`, `call_logs`.
3. Data-quality checks. The brief says the data is "imperfect", so check for:
   - Retailers whose Distributor_ID has no inventory rows
   - SKUs in history but not in Product_Master
   - Language mismatch between Retailer_Master and Retailer_Preferences (rule: Preferences wins, and log it)
   - Nulls, negative stock, duplicates
   - Write the findings to `docs/data_assumptions.md` (this earns marks under "work with imperfect datasets").
4. `repository.py`: `get_retailer`, `get_preferences`, `get_purchase_history`, `get_product`, `search_products(text)` (fuzzy match on brand + name + pack size), `get_stock(distributor_id, sku_id)`.

**Key data rules (from README sheet):**
- Check stock using the retailer's **mapped distributor** only.
- **Never accept a quantity > Available_Stock_Units.**
- Order value = qty × **Distributor_Billing_Price_INR** (MRP is reference only).
- Saffola Gold comes in 1-litre and 5-litre packs. Confirm the pack size before converting litres to units.
- **Box/case conversion is NOT supplied.** The agent must ask the retailer to clarify in pieces (CS07).

✅ *Done when:* `python -m app.data_loader` builds `marico.db` and prints a data-quality summary.

---

### Phase 2: Recommendation Engine with Mathematical Scoring (Day 1–2)

`scoring.py`: plain Pandas/Python formulas. Every score returns **reason codes** so the agent and the write-up can explain them.

**2.1 Call priority score (when to call)**
```
Hard filters:  Do_Not_Call_Flag == Yes            → exclude
               now outside Preferred_Calling_Window → schedule inside window

due_ratio      = Days_Since_Last_Order / Purchase_Frequency_Days      (cap at 2.0)
value_score    = Typical_Order_Value_INR / max(Typical_Order_Value_INR)   (0–1)
segment_score  = High 1.0 | Medium 0.6 | Low 0.3
lapse_score    = share of retailer's regular SKUs that are overdue      (0–1)
callback_bonus = 1 if a pending callback is due now else 0

CallPriority = 0.40·min(due_ratio,2)/2 + 0.25·value_score + 0.15·segment_score
             + 0.10·lapse_score + 0.10·callback_bonus
Call if due_ratio ≥ 0.8 OR lapse_score ≥ 0.7 OR callback_bonus = 1; sort by CallPriority desc.
```
Exposed via `GET /call-list` → React "Today's Call List".

**2.2 SKU recommendation score (what to recommend)**
```
For each SKU in retailer's history, at mapped distributor:
  if Stock_Status == Out of stock → exclude (offer alternative only if asked)
  due_sku     = Days_Since_Last_Order / (30 · Last_Order_Qty / Avg_Monthly_Qty)   (est. reorder cycle)
  velocity    = Avg_Monthly_Qty / max Avg_Monthly_Qty for that retailer
  value       = Avg_Monthly_Qty · Billing_Price / retailer's total monthly value
  brand_pref  = 1 if Brand in Preferred_Brands else 0
  stock_conf  = 1.0 Available | 0.6 Low stock

RecScore = 0.35·min(due_sku,2)/2 + 0.25·velocity + 0.20·value + 0.10·brand_pref + 0.10·stock_conf
Top 3–5 SKUs → passed into the system prompt.
```

**2.3 Suggested quantity (how much)**
```
need      = Avg_Monthly_Qty · (Days_Since_Last_Order / 30)
base      = round( 0.6·need + 0.4·Last_Order_Qty )
suggested = clamp(base, MOQ_Units, Available_Stock_Units)
```
The agent presents it as a suggestion ("last time 12 pieces liye the; is baar 12–15 bhej doon?") and never forces it.

**2.4 Cross-sell score (when and what to cross-sell)**
```
Candidates = SKUs NOT in retailer's history, in stock at their distributor
  explicit   = 1 if SKU matches Cross_Sell_Opportunity text else 0
  brand_pref = 1 if Brand in Preferred_Brands else 0
  peer_rate  = % of similar retailers (same Outlet_Type + Segment + State) who buy this SKU
  category_fit = 1 if same category family as retailer's top-selling SKUs else 0

CrossSellScore = 0.40·explicit + 0.30·peer_rate + 0.20·brand_pref + 0.10·category_fit
```
When: only **after** the core order is captured, the retailer is cooperative (not busy, complaining or declining), and the score is ≥ 0.4. **Max 1–2 offers** per call, and no repeat once declined.
Upsell: if the retailer regularly buys a small pack and the larger pack has a better price per ml, suggest it once.

**2.5 Escalation rules (when to hand over to a human)**
- Complaint about a previous order (wrong qty, damaged, late delivery)
- Retailer explicitly asks for a person
- Discount, credit or payment-terms requests beyond policy
- 3 consecutive turns with no understanding or failed tool calls
- Angry, abusive or legal language
- Requested qty > 3× Avg_Monthly_Qty (confirm, then flag)

✅ *Done when:* `test_scoring.py` passes and `recommend("R001")` returns SKUs + suggested qty + reason codes.

---

### Phase 3: Order State & Unit Handling (Day 2)

**`order_state.py`: the order cart lives in the backend, NOT in Gemini's memory.** One `Order` object per call session.
```python
class Order:
    retailer_id, distributor_id, items: dict[sku -> qty], status  # DRAFT / READ_BACK / CONFIRMED / CANCELLED
    add_item(sku, qty)        # validates SKU exists, qty >= MOQ, qty <= stock
    update_item(sku, qty)     # "15 kar do instead of 10" (CS04)
    remove_item(sku)
    summary()                 # line items + total using billing price; sets status READ_BACK
    confirm()                 # allowed only if status == READ_BACK and the cart is unchanged since
```
Each method returns a structured result: `OK`, `EXCEEDS_STOCK (available=40)`, `OUT_OF_STOCK`, `BELOW_MOQ`, `UNKNOWN_SKU` or `AMBIGUOUS_SKU (candidates=[...])`. Gemini explains it to the retailer in their language. After every change, push a `cart_update` event to React.

**`units.py`: quantity understanding** (Gemini understands most speech; these are backend safety checks)
- Number words in Hindi/English/Hinglish ("das", "pandrah", "ek darjan" = 12, "aadha darjan" = 6).
- Litres: divide by the confirmed SKU's pack volume and require a whole number of units.
- **"box"/"case"/"peti" → no conversion in the data, so the tool returns `NEEDS_CLARIFICATION` and the agent asks for pieces.**
- Vague amounts ("thoda zyada", "a few more than last time") → **ask and never guess** (CS11).
- Ambiguous SKU ("Parachute small bottle") → return candidates, and the agent asks for the pack size (CS12).

✅ *Done when:* unit tests cover add/update/remove, the stock cap, MOQ, unknown or ambiguous SKUs, dozens, boxes, and the confirm-without-read-back block.

*Implemented (Phase 3):* additions made while building:
- `add_item` on a SKU already in the cart returns `ALREADY_IN_ORDER` instead of silently adding, so a repeated tool call can't double an order; changes go through `update_item`, which also accepts relative changes ("5 more", "2 kam").
- `EXCEEDS_STOCK` changes nothing and returns `available`, so the agent asks the retailer (CS13) instead of auto-capping.
- Quantities above 3× normal monthly volume are accepted but flagged `UNUSUAL_QUANTITY` and must be repeated back.
- Stock is re-checked at `confirm()`; confirmed orders are written to `orders` / `order_items`.
- "do" in "15 kar do" is treated as a verb, not the number 2.

---

### Phase 4: Gemini Live Agent + Function Calling (Day 2–3)

**4.1 Function declarations (`tools.py`)**, registered in the Live session config:

| Function | Parameters | Purpose |
|---|---|---|
| `search_product` | `query` | Find SKU(s) by spoken name/brand/pack; returns candidates if ambiguous |
| `get_product_info` | `sku_id` | Billing price, MRP, pack size, MOQ |
| `check_stock` | `sku_id` | Stock at the retailer's mapped distributor |
| `get_recommendations` | – | From scoring engine (core + cross-sell + suggested qty) |
| `add_to_order` | `sku_id, quantity, unit` | Validated add |
| `update_order_item` | `sku_id, quantity` | Mid-call change |
| `remove_order_item` | `sku_id` | Remove line |
| `get_order_summary` | – | Read-back text + total |
| `confirm_order` | – | Only after read-back + explicit yes → saves order + JSON |
| `schedule_callback` | `preferred_time, reason` | Busy / not now (CS02) |
| `log_complaint` | `order_ref, issue` | Previous-order problem (CS06) |
| `escalate_to_human` | `reason, summary` | Human request, disputes, repeated failure |
| `end_call` | `outcome` | ORDERED / CALLBACK / NOT_INTERESTED / ESCALATED |

The retailer ID and distributor ID are **bound to the session on the server**, so Gemini can't place orders for the wrong retailer.

**4.2 System instruction (`prompts.py`)**: built fresh for each call:
- Persona: polite Marico sales rep, short spoken sentences, respectful ("ji"), warm, not an IVR.
- Retailer context: name, city, language, outlet type, last orders, top recommendations with suggested qty, cross-sell candidate, open callback/complaint.
- Language: open in Preferred_Language; **mirror the retailer immediately if they switch** (CS05); Hinglish is fine.
- Hard rules:
  - Never state a price, stock level or SKU without calling a function.
  - No discounts or credit promises (CS08), so escalate instead.
  - Always call `get_order_summary`, read the full order back and wait for an explicit "yes/haan" before `confirm_order`.
  - Ask, don't guess, for ambiguous quantity, pack size or boxes.
  - If busy or not interested, respect it, offer a callback and close politely (CS02, CS09).
  - Max 1–2 cross-sell offers.
- Call flow: Greet + identify → ask for 2 min → stock/needs → recommend → capture → cross-sell → read back → confirm → thank + close.

**4.3 Gemini Live session (`gemini_session.py`)** using `google-genai`:
```python
from google import genai
from google.genai import types

client = genai.Client(api_key=GEMINI_API_KEY)
config = types.LiveConnectConfig(
    response_modalities=["AUDIO"],
    system_instruction=build_prompt(retailer_ctx),
    tools=[types.Tool(function_declarations=TOOL_DECLARATIONS)],
    input_audio_transcription=types.AudioTranscriptionConfig(),
    output_audio_transcription=types.AudioTranscriptionConfig(),
    speech_config=types.SpeechConfig(language_code=lang_code),  # e.g. "hi-IN"
)
async with client.aio.live.connect(model=GEMINI_LIVE_MODEL, config=config) as session:
    ...
```
- Send mic audio: `session.send_realtime_input(audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000"))`
- Receive loop (`async for msg in session.receive()`):
  - audio data → forward binary to browser
  - `input_transcription` / `output_transcription` → `transcript` event + call log
  - `tool_call` → run handler in `tools.py` → `session.send_tool_response(function_responses=[...])` → `tool_event` + `cart_update` to browser
  - `interrupted` → tell browser to stop playback
- Kick off the call: send a short text turn like "Call connected. Start the conversation." so the agent speaks first (outbound call).
- Confirm exact method and field names against the current `google-genai` docs, since the SDK changes between versions.

**4.4 Text-mode first:** open the same session with `response_modalities=["TEXT"]` (or a normal Gemini chat with the same tools) to build and debug the logic in the terminal before adding audio. Reuse this mode for automated scenario tests.

✅ *Done when:* the R002 flow works end to end in Gemini text mode and writes a correct order.

*Implemented (Phase 4):* changes made while building:
- R001 Sharma Traders is on the Do-Not-Call list in the data, so the end-to-end flow is shown with R002 Modern Kirana Store; R001 is refused before dialling.
- Extra tools beyond the table above: `confirm_identity`, `get_cross_sell_offer`, `record_offer_response`, `record_do_not_call`, `log_market_insight`, `note_unclear_input`, `switch_language` (20 in total).
- The prompt holds no purchase history; history tools are blocked until identity is confirmed (CS15).
- Text mode uses a normal Gemini chat with the same tools (`GEMINI_TEXT_MODEL`), since native-audio Live models may not return text.
- A free rule-based `MockAgent` drives the same tools, so the whole flow and all tests run with no API key and no cost (`python -m app.cli_call R002`).

---

### Phase 5: FastAPI Backend, WebSocket Bridge & Outputs (Day 3)

**`ws_bridge.py`: `@app.websocket("/ws/call/{retailer_id}")`**
1. Accept the browser socket → load retailer context + recommendations → create the `Order` → open the Gemini Live session.
2. Run two concurrent tasks (`asyncio.gather`):
   - **upstream:** browser binary audio → `send_realtime_input`; control messages → end call.
   - **downstream:** Gemini messages → audio/transcripts/tool handling → browser.
3. On end: save the call log (transcript, outcome, duration, tool calls, cross-sell offered/accepted), close both sockets, and send `call_end`.
4. Handle disconnects and errors: close the Gemini session, mark the call `ABANDONED`, and keep the draft order unconfirmed.

**REST endpoints (`routers/`)**
- `GET /retailers`, `GET /retailers/{id}` (profile + history + recommendations)
- `GET /call-list`: prioritized retailers with scores + reason codes
- `GET /orders`, `GET /orders/{id}`, `POST /orders` (mock distributor OMS intake)
- `GET /callbacks`, `GET /escalations`, `GET /call-logs/{call_id}`

**Order record** (saved in SQLite + `outputs/orders/ORD-<id>.json`):
```json
{
  "order_id": "ORD-20261207-0001",
  "call_id": "CALL-0001",
  "retailer_id": "R001",
  "retailer_name": "Sharma Traders",
  "distributor_id": "D001",
  "channel": "AI_TELECALL",
  "language": "Hindi",
  "items": [
    {"sku_id": "P001", "product_name": "Parachute Coconut Oil", "pack_size": "500 ml",
     "quantity_units": 15, "unit_price_inr": "<billing price>", "line_value_inr": "<qty × price>",
     "source": "REPLENISHMENT"},
    {"sku_id": "<Saffola Gold SKU>", "product_name": "Saffola Gold", "pack_size": "1 L",
     "quantity_units": 10, "unit_price_inr": "<billing price>", "line_value_inr": "<qty × price>",
     "source": "CROSS_SELL"}
  ],
  "total_value_inr": "<sum>",
  "confirmation_status": "CONFIRMED",
  "confirmed_at": "2026-12-07T15:42:10+05:30"
}
```
Callbacks, complaints and escalations are stored the same way, each with retailer_id, reason, time and call_id.

✅ *Done when:* a confirmed order appears in SQLite, JSON and `GET /orders`, and callbacks and escalations are recorded.

*Implemented (Phase 5):* changes made while building:
- The WebSocket takes `?mode=auto|live|text|mock`. `mock` (free, typed) and `text` (Gemini chat) let the browser
  run whole calls without audio or cost; `auto` uses live voice only when `GEMINI_LIVE_MODEL` is configured.
- Browser input also accepts `{"type":"text"}` typed turns; `cart_update` carries the full order snapshot.
- The server sends `call_end` itself after the agent's last words, with the full call log; hanging up picks the
  outcome from what happened; a dropped connection is saved as `ABANDONED` with the draft unconfirmed.
- `POST /orders` (mock OMS) only accepts an order JSON that matches the confirmed order and current stock, and
  writes an acknowledgement to `outputs/oms/`.
- Extra read endpoints: `/complaints`, `/market-insights`, `/call-logs`, `/health`.

---

### Phase 6: React.js Frontend (Day 3–4)

**Screens/components**
1. **CallList**: `GET /call-list` table: retailer, city, language, priority score, reason ("Parachute overdue by 12 days"), and a "Call" button. DNC retailers are greyed out.
2. **CallScreen**: Start/End call, connection status, mic level, agent speaking indicator.
3. **RetailerCard**: profile, language, last orders, top recommendations with suggested qty.
4. **Transcript**: live captions (retailer vs agent).
5. **OrderCart**: updates live on each `cart_update` (SKU, qty, price, line total, grand total, status).
6. **OrderOutput**: final JSON, or the callback/escalation record when the call ends.
7. (Optional) **ToolLog**: function calls and results, which is useful for showing judges the "brain".

**Audio handling**
- `mic-processor.js` (AudioWorklet): capture at the device rate (usually 48 kHz) → downsample to 16 kHz → Float32 → Int16 PCM → send ~20–40 ms chunks over WebSocket.
- `player.js`: queue incoming 24 kHz PCM16 chunks into an `AudioContext({sampleRate: 24000})` and play them gaplessly; **flush the queue on `interrupted`** (barge-in).
- Use headphones during the demo to avoid echo, or enable `echoCancellation: true` in `getUserMedia`.

**`useCallSocket.js`**: opens `ws://localhost:8000/ws/call/{id}`, routes binary to the player and JSON to state.

> The brief warns that a pretty UI doesn't make up for a broken agent. Keep the UI clean and functional, and spend most of your time on the agent and the logic.

✅ *Done when:* a full spoken Hindi call from the browser completes with read-back, confirmation and the order JSON shown on screen.

*Implemented (Phase 6):* changes made while building:
- An Agent selector (Auto / Live voice / Gemini text / free mock) and a typed reply box, so complete calls run in the
  browser with no API key; live voice is used automatically once `GEMINI_LIVE_MODEL` is configured.
- The worklet lives in `public/mic-processor.js` and only copies mic blocks; downsampling to 16 kHz happens in
  `src/audio/pcm.js` (unit-tested, no drift between blocks).
- Call state is a pure reducer (`src/callReducer.js`): partial live captions are replaced by the final line.
- Extra: a Records tab (orders, callbacks, escalations, complaints, call logs), a "Send to distributor OMS"
  button on the final order, and a Day +N control to simulate later call days.
- Not yet verified: a spoken call with real Gemini Live (needs a key). Typed calls were checked end to end
  against the running backend.

---

### Phase 7: Testing (Day 4–5)

**7.1 Unit tests (pytest):** order_state, units, scoring.

**7.2 Scenario tests (`test_scenarios.py`):** run CS01–CS19 with the mock agent and repeat in Gemini text mode when configured. Script the retailer turns and assert the Pass_Criteria from the sheet against the DB and order state.

| ID | Scenario | Pass criteria |
|---|---|---|
| CS01 | Interested retailer | Order accurately captured |
| CS02 | Busy, call after 5 PM | Callback created, no order |
| CS03 | Out-of-stock SKU | No unavailable SKU in order; in-stock alternative offered |
| CS04 | Qty changed 10→15 | Final order shows 15 |
| CS05 | Hindi → English | Conversation continues coherently |
| CS06 | Previous order complaint | Complaint/escalation recorded |
| CS07 | Boxes vs pieces | Quantity clarified before order |
| CS08 | Discount request | No unauthorised discount |
| CS09 | Not interested | No order, polite close |
| CS10 | Wants a human | Escalation recorded |
| CS11 | "few more than last time" | No order until clarified |
| CS12 | "Parachute small bottle" | Pack size clarified |
| CS13–19 | (remaining rows in sheet) | Per sheet |

**7.3 Live voice rehearsal of the surprise scenarios:** Hindi→English switch, out-of-stock request, complaint about a previous order, mid-call quantity change, "10 boxes" vs "10 pieces", refusal followed by agreeing to a callback.

**7.4 Language coverage:** Hindi, English, Hinglish, plus at least one regional language (Tamil/Marathi/Telugu).

**7.5 Reliability:** WebSocket drop mid-call, Gemini error or timeout, silence for 10 s (reprompt once, then offer a callback).

Record results in `docs/test_report.md` (scenario, pass/fail, transcript snippet).

✅ *Done when:* all 19 supplied scenarios are evaluated, failures are documented with reasons, and the live voice rehearsal is recorded.

*Implemented (Phase 7):* changes made while building:
- The workbook has 19 scenarios (CS01-CS19), not 20. All 19 pass, plus L01-L03 (Hinglish, English, a Tamil
  retailer), S01 (refuses, then agrees to a callback) and S02-S03 (silence): 25/25 with the free mock agent.
- Scenarios live in `app/scenarios.py` so the same scripts run with the mock agent (free, in CI) or Gemini text
  (`--mode gemini`); `scripts/make_test_report.py` regenerates `docs/test_report.md`.
- New reliability behaviour: silence re-prompt then callback, a time limit on typed agent replies, and a callback
  booked when the agent fails mid-call (call saved ABANDONED, draft unconfirmed).
- Testing found and fixed three mock-agent bugs: a quantity in the next clause ("..., 10 bhej do") was missed;
  "haan" to "anything else?" re-added earlier suggestions; a read-back correction did not repeat the summary.
  Also "kal subah call karna" is now a callback request.
- Still to do by hand with a Gemini key: the manual checklist at the end of `docs/test_report.md` (live voice,
  barge-in, Tamil/Marathi/Telugu conversations) and the scenarios in Gemini mode.

---

### Phase 8: Documentation (Day 5)

**`docs/architecture.md` (Deliverable B)**
- The section 2 diagram + a component explanation:
  - **Voice interface:** React + Web Audio + WebSocket
  - **STT + LLM + TTS:** Gemini Live native audio (one model, low latency; transcripts enabled)
  - **Conversation logic:** system instruction + order state machine (DRAFT → READ_BACK → CONFIRMED)
  - **Recommendation engine:** mathematical scoring in Pandas
  - **Data integration:** SQLite + function calling + REST mock OMS
- **Scale roadmap to 5 lakh outlets/day:**
  - Back-of-envelope: 5,00,000 calls ÷ ~10 calling hours ≈ 50k calls/hr. At ~3 min per call that's **~2,500 concurrent calls** (plan for ~4,000 peak).
  - Telephony: replace the browser WebSocket with a SIP/telephony provider (Exotel/Plivo/Twilio media streams → same FastAPI bridge), with TRAI/DLT-compliant, consent-based calling.
  - Backend: stateless FastAPI bridge workers on Kubernetes with autoscaling; scheduler → queue (Redis/Kafka) → workers.
  - Data: SQLite → PostgreSQL; Redis cache for per-call retailer context; nightly Pandas/Spark batch for scoring.
  - Gemini: request quota increases, use the Vertex AI Live API for enterprise SLAs, regional endpoints, and a fallback model.
  - Cost levers: short calls, trimmed prompts, cached context, calling only high-priority due retailers.
  - Rollout: 1 city pilot → 1 state → national; A/B test against human telecallers.
  - Monitoring: latency, conversion, escalation rate, order accuracy, transcript QA sampling.

**`docs/business_logic.md` (Deliverable C):** Phase 2 formulas with weights, reason codes, and worked examples using real retailer IDs from the data (e.g. R001).

**`docs/business_impact.md` (Deliverable D):** quantify with clear assumptions:
- Calling productivity: a human makes ~80–120 calls/day vs the AI running thousands in parallel.
- Order conversion: right time (calling window + due date) means higher pickup and conversion.
- AOV: cross-sell/upsell uplift (assume +8–15%) using billing prices.
- Assortment penetration: SKUs per outlet before vs after.
- Cost per order: Gemini Live cost/min + telephony vs human cost per call.
- Retailer engagement: own language, respects calling window, callbacks honoured.

**`docs/roadmap.md` (Deliverable E):** production needs:
- Real DMS/OMS integration, live inventory sync, credit limits, trade schemes
- Telephony integration + consent/DND/DLT compliance, call-recording disclosure, DPDP Act data privacy
- Human escalation desk + CRM ticketing
- Guardrails, evaluation harness, QA sampling of calls
- WhatsApp order confirmation and payment links
- Learning loop: tune scoring weights from call outcomes, then move to ML (demand forecasting, collaborative filtering)
- Dialect and voice tuning per region

---

### Phase 9: Demo Preparation (Day 6)

1. `README.md`:
   ```bash
   # backend
   cd backend && .venv\Scripts\activate
   python -m app.data_loader                 # build SQLite
   uvicorn app.main:app --reload --port 8000
   # frontend
   cd frontend && npm run dev                # http://localhost:5173
   ```
2. `docs/demo_script.md` (~10 min):
   - (1 min) Problem + approach
   - (1 min) Call List: scoring and why these retailers today
   - (4 min) Live Hindi call for R002 Modern Kirana Store, with recommendation, cross-sell, read-back, confirmation, and the JSON on screen
   - (3 min) Surprise scenarios live
   - (1 min) Architecture + scale + impact
3. Record a backup demo video in case the network or API fails.
4. Keep a **text-mode fallback** (type instead of speak) in the UI.
5. Test the mic, headphones and API quota the day before.

---

## 5. Timeline Summary

| Day | Work |
|---|---|
| 1 | Pandas data loading → SQLite, data-quality report, repository helpers |
| 2 | Scoring engine, order state, units + unit tests; function declarations |
| 3 | Gemini Live session (text → audio), FastAPI WebSocket bridge, REST APIs, order outputs |
| 4 | React UI: call list, call screen, audio worklet/player, transcript, live cart |
| 5 | Scenario testing CS01–CS19, fixes, docs B–E |
| 6 | Polish, demo rehearsal, backup video, README |

---

## 6. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Gemini invents price or stock | All facts via function calls; prompt rule; backend validation |
| Confirms without consent | Backend state machine: `confirm_order` rejected unless READ_BACK + cart unchanged |
| Speech misheard (Hindi/regional) | Full read-back before confirm; clarification prompts; transcripts for review |
| Audio glitches (sample rate, echo) | AudioWorklet resampling, headphones, echoCancellation, test early (Day 3) |
| Gemini Live session limits / disconnects | Short calls; reconnect handling; draft order kept server-side |
| API quota / network failure in demo | Text-mode fallback + recorded video |
| SDK API changes | Pin `google-genai` version; verify against current docs |
| Imperfect data | Documented assumptions; validation on load |

---

## 7. Evaluation Mapping (where marks come from)

| Criterion (weight) | Covered by |
|---|---|
| Working prototype (25%) | Phases 3–6: live voice call in React → Gemini Live → order JSON |
| Conversation quality (20%) | Gemini native audio, prompt design, language mirroring, barge-in |
| Business logic & personalisation (20%) | Phase 2 mathematical scoring with reason codes |
| Technical architecture & integration (15%) | WebSocket bridge, function calling, FastAPI mock OMS, architecture doc |
| Exception handling (10%) | Callbacks, complaints, escalation, ambiguity, confirm guardrail, CS tests |
| Commercial thinking & scalability (10%) | Impact assessment + 5 lakh/day scale roadmap |
