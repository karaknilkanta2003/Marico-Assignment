# Marico AI Telecalling Agent

## Run the project locally

You need Python 3.12, Node.js 24 with npm, and the supplied `Marico_Synthetic_Data.xlsx` in the repository root. The commands below use PowerShell. The default typed demo runs locally without a Gemini key or microphone.

### 1. Get the source code

Skip this step if you already have the repository open.

```powershell
git clone https://github.com/karaknilkanta2003/Marico-Assignment.git
cd Marico-Assignment
```

### 2. Install and start the backend

From the repository root, open a PowerShell terminal and run:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app.data_loader
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

Keep this terminal running. The loader imports the workbook into `backend/data/marico.db`. The backend also creates the database on first startup if it is missing. Check [backend health](http://localhost:8000/health) for the data snapshot date and available agent modes. [FastAPI docs](http://localhost:8000/docs) provides an interactive REST API reference.

### 3. Install and start the frontend

Open a second terminal at the repository root.

```powershell
cd frontend
npm.cmd ci
npm.cmd run dev -- --port 5173 --strictPort
```

Open [the app](http://localhost:5173). The default backend URL is `http://localhost:8000`. If the backend uses a different address, copy `frontend/.env.example` to `frontend/.env`, set `VITE_API_URL`, and restart Vite. The backend allows browser requests from `localhost:5173` and `127.0.0.1:5173`.

### 4. Try a complete order without Gemini

1. On **Calls**, select **R002 Modern Kirana Store**. Leave the agent on **Auto** or select **Typed (free mock)**.
2. Click **Start call**. Enter these retailer replies one at a time, waiting for the agent after each: `haan ji` → `haan bhej do` → `Jasmine 10` → `bas` → `nahi` → `haan`.
3. Check the confirmed order JSON below the transcript. Click **Send to distributor OMS (mock)** to see the mock acknowledgment. Open **Records** to view the saved order and call log.

To see Do Not Call behavior, enable **Show not eligible** and look for **R001 Sharma Traders**. Use **Day +N** to simulate later days and see how call priorities and replenishment suggestions change.

### 5. Enable Gemini Live voice or Gemini text

From the repository root, copy the backend template if you do not already have a local environment file.

```powershell
if (-not (Test-Path backend/.env)) {
    Copy-Item backend/.env.example backend/.env
}
```

Edit `backend/.env` locally. Keep the API key in this file and out of Git.

| Setting | What to enter |
| --- | --- |
| `GEMINI_API_KEY` | Your Gemini API key from Google AI Studio. |
| `GEMINI_LIVE_MODEL` | A Gemini Live native-audio model available to your API project. Required for **Live voice**. |
| `GEMINI_TEXT_MODEL` | A Gemini text model with function calling. Required for **Typed (Gemini text)**. |
| `GEMINI_VOICE` | Optional prebuilt voice name. Leave blank to use the model default. |
| `GEMINI_SET_LANGUAGE_CODE` | Leave at `0` for automatic language detection. Set to `1` to pass the retailer’s preferred language code when available. |

For a free rehearsal, use a Gemini project on the free tier with billing disabled and choose models available on that tier. Restart the backend after changing the file, then refresh the app. Select **Live voice**, start a call, allow microphone access, and use headphones. Select **Typed (Gemini text)** to exercise Gemini with typed replies. **Auto** always selects the free local mock. If a Gemini mode is disabled, check that its key and model settings are loaded in [backend health](http://localhost:8000/health).

## Project overview

Marico’s General Trade AI Telecalling Agent simulates a sales call with a synthetic retailer. It uses purchase history to suggest replenishment, checks the assigned distributor’s inventory, and captures an order after read-back and explicit approval. The browser serves as the call interface. Callbacks, complaints, and escalations become follow-up records.

## Architecture

```mermaid
flowchart LR
    Browser["React · Vite · Web Audio"]
    API["FastAPI REST"]
    Bridge["FastAPI call WebSocket"]
    Agent["Gemini Live / Gemini text / Local mock"]
    Tools["Call session · Tool handlers"]
    Logic["Recommendation scoring · Order cart"]
    Workbook["Synthetic Excel workbook"]
    DB[("SQLite")]
    Export["Order and call JSON"]
    OMS["Mock distributor OMS"]

    Browser <-->|"Retailers, ranked call list, records"| API
    Browser <-->|"Audio, typed replies, transcript, cart"| Bridge
    Bridge <-->|"Conversation and tool calls"| Agent
    Agent --> Tools
    Tools --> Logic
    Workbook -->|"Pandas validation and import"| DB
    API --> DB
    Logic --> DB
    Tools --> Export
    API -->|"Validate submitted order"| OMS
```

| Layer | How it works |
| --- | --- |
| **React and Web Audio** | Shows the call queue, retailer profile, transcript, cart, tool activity, and records. Live mode sends 16 kHz PCM microphone audio and plays 24 kHz PCM agent audio. The player clears queued audio on interruption. |
| **FastAPI** | Serves retailer and records APIs. Each call WebSocket owns a session bound to one retailer and their distributor. It streams transcript and cart events to the browser. |
| **Conversation engine** | Gemini Live handles speech understanding, multilingual conversation, speech output, and transcription. Gemini text and the rule-based mock use the same backend tools. |
| **Business logic** | Python tools look up catalogue and prices, score recommendations, validate stock and quantities, and manage order revisions. |
| **Data and integration** | Pandas imports the workbook into SQLite. SQLite stores confirmed orders and operational records. JSON exports support distributor hand-off through the mock OMS. |

## How a call works

1. **Prioritize retailers.** The call list uses replenishment signals, purchase cadence, retailer preferences, and callbacks. It shows the recommended calling window and why each retailer is ranked. Do Not Call retailers are excluded from the default list and blocked when starting a call.
2. **Identify the shop.** The agent greets the retailer using the preferred language. Identity confirmation unlocks purchase history and ordering tools. The voice path can adapt when the retailer switches languages.
3. **Recommend products and quantities.** The scoring engine uses buying patterns, time since the last order, and past quantities to suggest products and starting quantities. It checks stock at the retailer’s mapped distributor and offers relevant add-ons or larger packs after a core item is in the cart.
4. **Build and validate the basket.** The backend resolves SKUs and pack sizes, applies minimum order quantities, and caps orders at available stock. Ambiguous packs, vague quantities, and boxes without conversion data prompt clarification. Totals use distributor billing prices, with MRP available as reference.
5. **Read back and confirm.** The agent summarizes every line and the total, then asks for approval. Any cart edit invalidates the summary. Confirmation requires a fresh summary and an explicit yes. The backend rechecks stock before saving the confirmed order.
6. **Record the outcome.** A confirmed order has a retailer ID, distributor ID, SKU lines, quantities, prices, total, and confirmation status. The operator can submit it to the mock distributor OMS. Busy retailers can request a callback. Complaints and requests for human support are recorded for follow-up.

## APIs and generated files

| Interface | Purpose |
| --- | --- |
| `GET /health` | Shows the workbook snapshot date and configured agent modes. |
| `GET /call-list`, `GET /retailers/{id}` | Ranked calling list and retailer profile with purchase history and recommendations. |
| `WS /ws/call/{retailer_id}` | Call session for typed replies or audio, transcripts, tool events, cart changes, and final outcome. |
| `GET /orders`, `GET /orders/{id}`, `POST /orders` | Read orders and submit a confirmed record to the mock distributor intake. |
| `GET /callbacks`, `/complaints`, `/escalations`, `/call-logs`, `/market-insights` | Read operational records captured during calls. |

SQLite is the source of truth. Look under `backend/outputs/` for exported orders, call logs, follow-up records, and mock OMS acknowledgments. `backend/.env.example` also documents optional workbook, database, and timeout settings. Reloading the workbook normally preserves operational records.

## Run the tests

Run the backend checks from `backend/`.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m app.scenarios
```

The offline scenario suite covers all 19 supplied workbook cases and six additional language, callback, and silence cases. For a configured Gemini text rehearsal, run `python -m app.scenarios --mode gemini` using the backend virtual environment. For a browser voice rehearsal, complete a spoken order and check language switching, interruption, out-of-stock alternatives, and callback capture.

Run the frontend checks from `frontend/`.

```powershell
npm.cmd test
npm.cmd run build
```

## Repository guide

| Path | Contents |
| --- | --- |
| [backend/app/](backend/app/) | Workbook import, data access, scoring, conversation tools, order state, REST APIs, and call WebSocket. |
| [frontend/src/](frontend/src/) | Call console, audio capture and playback, transcript, live cart, and records. |
| [backend/tests/](backend/tests/) and [frontend/tests/](frontend/tests/) | Unit, API, scenario, reliability, and frontend checks. |
| [Marico_Synthetic_Data.xlsx](Marico_Synthetic_Data.xlsx) | Synthetic retailers, products, purchase history, inventory, preferences, and call scenarios. |

## Scaling beyond the prototype

Start with a consent-based pilot in one market, then expand by distributor and language after measuring order accuracy, opt-out handling, callback completion, and cost per order. At 5 lakh attempts over a 10-hour window and three minutes per session, the system would average about 2,500 concurrent calls. A production rollout would add regional call queues, autoscaled media workers, and distributor-backed inventory reservations and order reconciliation.

## Challenge documentation

- [Demo script](docs/demo_script.md) for the main order flow and surprise cases.
- [Architecture and scalability design](docs/architecture.md) for the approach to 5 lakh outlets per day.
- [Business logic and worked examples](docs/business_logic.md) for scoring, recommendations, and escalation.
- [Data assumptions](docs/data_assumptions.md) and [test report](docs/test_report.md) for workbook handling and validation evidence.
- [Business impact assessment](docs/business_impact.md) and [production roadmap](docs/roadmap.md) for pilot measurement and rollout.
