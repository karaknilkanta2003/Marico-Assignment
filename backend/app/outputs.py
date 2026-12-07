"""JSON output files: the simulated hand-off to the distributor's order system and the sales team.

    outputs/orders/ORD-....json          confirmed order record (written at confirmation)
    outputs/callbacks/CB-....json        callback requests
    outputs/escalations/ESC-....json     escalations for the human sales team
    outputs/complaints/CMP-....json      complaints about earlier orders
    outputs/market_insights/INS-....json market feedback
    outputs/dnc_requests/R....json       do-not-call requests
    outputs/call_logs/CALL-....json      full call log (transcript, tool calls, outcome)
    outputs/oms/ACK-....json             mock distributor OMS acknowledgements (POST /orders)

SQLite stays the source of truth; these files are what a downstream system would pick up.
The folder is read from `config.OUTPUTS_DIR` at call time so tests can point it elsewhere.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import config

# record kind -> id field used as the file name
RECORD_ID_FIELDS = {
    "callbacks": "callback_id",
    "escalations": "escalation_id",
    "complaints": "complaint_id",
    "market_insights": "insight_id",
    "dnc_requests": "retailer_id",
}


def outputs_dir() -> Path:
    return Path(config.OUTPUTS_DIR)


def _write(kind: str, name: str, data: dict) -> Path:
    folder = outputs_dir() / kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(path)          # atomic: a reader never sees a half-written file
    return path


def write_order(record: dict) -> Path:
    if not record.get("order_id"):
        raise ValueError("Only confirmed orders (with an order_id) are written.")
    return _write("orders", record["order_id"], record)


def write_record(kind: str, row: dict) -> Path:
    field = RECORD_ID_FIELDS[kind]
    return _write(kind, str(row[field]), row)


def write_call_log(log: dict) -> list[Path]:
    """Write the call log plus every record created during the call."""
    paths = [_write("call_logs", log["call_id"], log)]
    for kind, rows in (log.get("records") or {}).items():
        if kind in RECORD_ID_FIELDS:
            paths += [write_record(kind, row) for row in rows]
    return paths


def write_oms_ack(ack: dict) -> Path:
    return _write("oms", ack["ack_id"], ack)


def read_json(kind: str, name: str) -> dict | None:
    path = outputs_dir() / kind / f"{name}.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
