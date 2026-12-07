"""Talk to the agent in the terminal, typing as the retailer.

    python -m app.cli_call R002                 # free mock agent (no API key, no cost)
    python -m app.cli_call R002 --mode gemini   # Gemini text chat with the same tools (free-tier key)
    python -m app.cli_call R002 --show-tools    # also print every tool call and its result status

Type the retailer's replies. Ctrl+C or 'quit' ends the call. At the end the call log, order
record and anything recorded (callbacks, complaints, escalations...) are printed and saved to SQLite.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import outputs
from .tools import CallSession


def _print_event(ev: dict) -> None:
    if ev["type"] == "tool_event":
        print(f"    [tool] {ev['name']}({json.dumps(ev['args'], ensure_ascii=False)}) -> {ev['status']}")
    elif ev["type"] == "cart_update":
        o = ev["order"]
        items = ", ".join(f"{i['quantity_units']} x {i['display_name']}" for i in o["items"]) or "empty"
        print(f"    [cart] {o['status']}: {items} | total ₹{o['total_value_inr']:,.0f}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Terminal call with the Marico agent.")
    ap.add_argument("retailer_id")
    ap.add_argument("--mode", choices=["mock", "gemini"], default="mock")
    ap.add_argument("--days-elapsed", type=int, default=0, help="Simulate calling N days after the data snapshot.")
    ap.add_argument("--show-tools", action="store_true")
    ap.add_argument("--db", default=None, help="SQLite file (default: configured DB).")
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

    call = CallSession(args.retailer_id.upper(), days_elapsed=args.days_elapsed, db_path=args.db)
    r = call.retailer
    print(f"Calling {r['retailer_name']} ({r['retailer_id']}), {r['city']} | language {call.language} | "
          f"distributor {call.distributor_id} | mode {args.mode}")
    if not call.can_call:
        print("This retailer is on the Do-Not-Call list. The call is not placed.")
        return 1
    if args.show_tools:
        call.on_event(_print_event)

    if args.mode == "gemini":
        from .gemini_session import GeminiConfigError, GeminiTextAgent
        try:
            agent = GeminiTextAgent(call)
        except GeminiConfigError as e:
            print(f"Gemini not configured: {e}")
            return 2
    else:
        from .mock_agent import MockAgent
        agent = MockAgent(call)

    print(f"\nAgent: {agent.start()}")
    try:
        while not call.ended:
            text = input("You (retailer): ").strip()
            if text.lower() in {"quit", "exit"}:
                break
            if not text:
                continue
            reply = agent.respond(text)
            if reply:
                print(f"Agent: {reply}")
    except (KeyboardInterrupt, EOFError):
        print()
    if not call.ended:
        call.finish("Call ended from the terminal.")

    log = call.call_log()
    print(f"\n--- Call {log['call_id']} ended: {log['outcome']} ---")
    if log["order"] and log["order"]["confirmation_status"] == "CONFIRMED":
        print(json.dumps(log["order"], indent=2, ensure_ascii=False))
    for kind, rows in log["records"].items():
        for row in rows:
            print(f"{kind}: {json.dumps(row, ensure_ascii=False)}")
    print(f"JSON files written under {outputs.outputs_dir()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
