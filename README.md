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

Open http://localhost:5173 and choose **Typed (free mock)** with retailer **R002**. This mode uses synthetic data and requires no key. For Gemini, copy `backend/.env.example` to `backend/.env`, fill in the key and model names available to your account, and restart the backend. The browser offers **Live voice** and **Typed (Gemini text)** when configured.

## Project documentation

- [Architecture and scale design](docs/architecture.md)
- [Business logic and worked examples](docs/business_logic.md)
- [Business impact and measurement](docs/business_impact.md)
- [Production roadmap](docs/roadmap.md)
- [Data assumptions](docs/data_assumptions.md) and [test report](docs/test_report.md)
- [Demo script](docs/demo_script.md) and [implementation plan](plan.md)
