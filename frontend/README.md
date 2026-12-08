# Frontend: Marico AI Telecaller (React + Vite)

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173  (backend must be running on :8000)
npm test           # unit tests: audio maths + call state
npm run build      # production build in dist/
```
Backend address: `VITE_API_URL` (default `http://localhost:8000`, see `.env.example`).

## Screens
- **Calls tab**
  - *Call list* (left): today's prioritised retailers from `GET /call-list` with score, main reason and call time.
    "Show not eligible" adds Do-Not-Call and other ineligible retailers, greyed out.
  - *Retailer card* (middle): profile, why call today, suggested order with quantities and stock,
    possible add-ons, purchase history (`GET /retailers/{id}`).
  - *Call* (right): Start / End call, status, mode, mic level and "agent speaking"; live transcript with a box to
    type the retailer's reply; live order cart; final result (order JSON or callback / escalation / complaint
    record) with a button to send the order to the mock distributor OMS; the agent's tool calls.
- **Records tab**: orders, callbacks, escalations, complaints and call logs from the REST API.

**Agent** selector: *Auto* (live voice if Gemini Live is configured, otherwise the free mock),
*Live voice*, *Typed (Gemini text)*, *Typed (free mock)*. Modes the backend cannot run are disabled.
**Day +N** simulates calling N days after the data snapshot (changes the call list and suggestions).

## Audio (live mode)
| File | Role |
|---|---|
| `public/mic-processor.js` | AudioWorklet: hands each 128-frame mic block to the main thread |
| `src/audio/pcm.js` | Downsample to 16 kHz (averaging, no drift between blocks), Float32 ↔ PCM16, 40 ms chunks, level |
| `src/audio/mic.js` | `getUserMedia` with echo cancellation → worklet → PCM16 16 kHz chunks to the socket |
| `src/audio/player.js` | Gapless playback of 24 kHz PCM16 agent audio; `stop()` flushes on `interrupted` (barge-in) |
| `src/hooks/useCallSocket.js` | One call: JSON → state, binary → player, mic → socket |
| `src/callReducer.js` | Call state from server messages (partial captions, cart, tools, errors, final result) |

Use headphones for voice calls to avoid echo. Typed modes need no microphone.
