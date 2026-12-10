# Demo script

## Setup

Start the backend and frontend using the [root README](../README.md). Select **R002 Modern Kirana Store** for the order flow. **R001 Sharma Traders** is a separate Do-Not-Call example. Select **Live voice** for the challenge demonstration and use headphones. Run **Typed (free mock)** for an offline rehearsal.

## Ten-minute walkthrough

| Time | Show |
|---|---|
| 0:00–1:00 | Explain the replenishment problem and the simulated calling environment. Show R002's call-priority reason and R001's DNC status. |
| 1:00–5:00 | Start R002's call in Hindi. Confirm the shop. Ask for ten pieces of Parachute Coconut Oil 500 ml, finish the basket, and answer any cross-sell offer. Wait for the complete read-back and say “haan, confirm kar dijiye.” Show the order ID, distributor, SKU, quantity, billing total, and confirmation status. Open Records and send the order to the mock OMS. |
| 5:00–8:00 | Rehearse three of the six surprise scenarios from the table below using fresh calls. |
| 8:00–10:00 | Show how the voice session, tools, SQLite and mock OMS interact. Present the scale assumptions and the pilot metrics. |

| Surprise scenario | Expected result |
|---|---|
| Switch from Hindi to English | Agent replies in English and keeps the existing cart. |
| Ask for Livon Serum 100 ml at R002 | Agent explains that it is out of stock and checks an available alternative. |
| Report an incorrect previous order | Agent acknowledges the issue and records the complaint or escalation. |
| Change Jasmine from 10 to 15 pieces | Cart and final read-back show 15. |
| Request 10 boxes | Agent asks for the quantity in pieces. |
| Decline the order and agree to a callback | Callback appears in Records and the call creates no order. |

Offline rehearsal sequence for R002: `haan ji` → `Parachute 500 ml khatam ho gaya, 10 bhej do` → `bas` → `nahi` → `haan`. After configuring Gemini, record the live rehearsal results in the [test report](test_report.md) and capture a backup demo video from a successful voice run.
