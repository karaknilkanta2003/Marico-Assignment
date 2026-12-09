# Marico-Assignment

Simulated General Trade sales calls with retailer-specific recommendations, distributor stock checks, explicit order confirmation, and a mock distributor OMS.

## Run locally

Start the backend in PowerShell from the repository root.

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app.data_loader
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

Start the frontend in a second terminal.

```powershell
cd frontend
npm ci
npm run dev
```

Open http://localhost:5173 and select retailer **R002**. **Auto** uses the local typed mock, including when a Gemini key is configured. The app and its offline tests require no API key.

## Zero-cost Gemini testing

For the optional voice rehearsal and Gemini text scenarios, use a dedicated Gemini API project on the **Free tier with billing disabled**. Copy `backend/.env.example` to `backend/.env`, enter the project's key and models available on its free tier, and restart the backend. Choose **Live voice** or **Typed (Gemini text)** explicitly. Google controls quota and billing at the project level. If the quota runs out, wait for it to reset or use the local mock.

## Project documentation

- [Architecture and scale design](docs/architecture.md)
- [Business logic and worked examples](docs/business_logic.md)
- [Business impact and measurement](docs/business_impact.md)
- [Production roadmap](docs/roadmap.md)
- [Data assumptions](docs/data_assumptions.md) and [test report](docs/test_report.md)
- [Demo script](docs/demo_script.md) and [implementation plan](plan.md)
