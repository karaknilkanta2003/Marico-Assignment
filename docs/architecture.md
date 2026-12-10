# Product and technology architecture

The prototype simulates an outbound sales call in the browser using synthetic retailer identities. The operator selects a retailer from a ranked list. The agent greets the retailer, verifies the shop, discusses replenishment, reads back the proposed order, and asks for explicit confirmation.

```mermaid
flowchart LR
    Browser["React call screen and Web Audio"] <-->|PCM audio, transcript, cart events| Bridge["FastAPI WebSocket"]
    Browser <-->|Retailers, call list, records| API["FastAPI REST"]
    Bridge <-->|Audio, transcriptions, function calls| Gemini["Gemini Live"]
    Bridge --> Session["Call session and tool handlers"]
    Session --> Scoring["Recommendation engine"]
    Session --> Cart["Order validation and confirmation"]
    API --> DB[("SQLite")]
    Scoring --> DB
    Cart --> DB
    Excel["Synthetic Excel workbook"] -->|Pandas import| DB
    Session --> Outputs["Order and call JSON"]
    API -->|Validate submitted order| OMS["Mock distributor OMS"]
```

| Component | Responsibility |
|---|---|
| React and Web Audio | Capture mono microphone input, send 16 kHz PCM16, play 24 kHz PCM16, and show transcripts, cart changes, and records. Barge-in flushes queued playback. |
| Gemini Live | Handles speech understanding, conversational reasoning, native audio replies, and input/output transcription. Gemini text and a rule-based mock exercise the same tools. |
| Call session and tools | Bind retailer and distributor IDs on the server, gate shopping context behind identity confirmation, and record callbacks, complaints, escalations, and DNC requests. |
| Scoring and order cart | Rank retailers and products with reason codes. Check SKU, MOQ, quantity, and mapped stock, and require a fresh order summary and explicit confirmation before persisting. |
| Data and integration | Pandas validates Excel imports into SQLite. Orders and call records are exported as JSON. The mock OMS checks submitted order data against the stored confirmation and stock snapshot. |

## Scale to 5 lakh outlets per day

Assuming 500,000 call attempts in a 10-hour calling window and a three-minute average session, plan for 50,000 attempts per hour and about **2,500 concurrent sessions** on average. An initial peak-load target of **4,000 sessions** gives 60% headroom before accounting for retries. If the target counts unique outlets, add retry capacity based on pilot pickup rates.

Move scheduling to a queue with retailer-level deduplication and calling-window controls. Scale stateless media bridge workers using concurrent sessions and audio latency. Validate telephony and model quotas under peak load. Move transactional data to PostgreSQL, precompute recommendation candidates, and use versioned inventory or reservations backed by the distributor system. Use idempotent submission and reconciliation for confirmed orders. Track connection success, audio latency, tool errors, and order accuracy per market and language.
