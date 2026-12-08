# Prototype-to-production roadmap

| Stage | Scope | Exit criteria |
|---|---|---|
| Prototype | Run the supplied workbook scenarios and browser voice rehearsals with synthetic retailers. Record results and known failures. | Demonstrate a spoken, explicitly confirmed order and all surprise-case responses. |
| Controlled pilot | Connect approved calling channels, verify consent and DNC handling, and route complaints and escalations to staffed queues. Start with a small set of outlets in one market. | Review local calling and data-handling requirements with the responsible teams. Meet agreed thresholds for order accuracy, opt-out handling, latency, and escalation resolution. |
| Distributor integration | Integrate catalogue, prices, stock and inventory reservations with the distributor system. Add idempotent submission, reconciliation, and duplicate-order monitoring. | Reconcile confirmed orders with distributor acknowledgments and fulfillment. Reject stale or conflicting quantities without double-booking stock. |
| Multi-market rollout | Expand language coverage, test telephony and model capacity, and measure conversion and cost by market. Roll out gradually with the ability to pause individual campaigns. | Hit regional service and commercial targets under peak load. Track complaints, callback completion, and failures by language and retailer segment. |

Apply access controls, retention limits, and auditable handling of recordings, transcripts, and order data before production. Use human review of uncertain calls and retailer feedback to improve prompts and scoring, then evaluate any statistical recommendation model against the weighted baseline.
