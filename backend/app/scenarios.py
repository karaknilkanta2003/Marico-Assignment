"""Scenario tests CS01-CS19 (the workbook's Call_Scenarios sheet) plus language, silence and surprise cases.

Each scenario scripts the retailer's turns, runs a whole call through the same tools the live agent
uses, and checks the sheet's pass criteria against the call state and the database.

    python -m app.scenarios                      # free mock agent, prints results
    python -m app.scenarios --mode gemini        # Gemini text chat (needs GEMINI_API_KEY + GEMINI_TEXT_MODEL)
    python -m app.scenarios --report ../docs/test_report.md   # also write the test report

Every scenario runs on its own copy of the database, so the real data is never changed.
A turn of `None` means the retailer stayed silent (the call bridge's silence timeout fired).

With Gemini the replies are not scripted, so a scenario can fail because the model took a different
(valid) path than the scripted retailer expects; read the transcript in the report before judging.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

from . import config
from . import repository as repo
from .db import get_connection
from .tools import CallSession

NOW = datetime(2026, 11, 20, 17, 5)       # data as-of date, inside R002's 17:00-19:00 window
SILENT = None


# ---------------------------------------------------------------------------
# Running one scenario
# ---------------------------------------------------------------------------
@dataclass
class Run:
    call: CallSession
    replies: list[str]
    carts: list[dict]                      # {sku: qty} after the greeting and after each turn
    db_path: Path

    def q(self, sql: str, args: list | None = None) -> list[dict]:
        c = get_connection(self.db_path)
        try:
            return [dict(r) for r in c.execute(sql, args or []).fetchall()]
        finally:
            c.close()

    def count(self, table: str, where: str = "1=1", args: list | None = None) -> int:
        return self.q(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", args)[0]["n"]

    @property
    def items(self) -> dict[str, int]:
        return {k: v.quantity for k, v in self.call.order.lines.items()}

    @property
    def saved_items(self) -> dict[str, int]:
        if self.call.order.order_id is None:
            return {}
        rows = self.q("SELECT sku_id, quantity_units FROM order_items WHERE order_id = ?", [self.call.order.order_id])
        return {r["sku_id"]: r["quantity_units"] for r in rows}

    def tools(self, name: str, ok: bool | None = None) -> list[dict]:
        return [e for e in self.call.tool_events if e["name"] == name and (ok is None or e["ok"] == ok)]

    def tool_order(self) -> list[str]:
        return [e["name"] for e in self.call.tool_events if e["ok"]]

    @property
    def text(self) -> str:
        return " ".join(t["text"] for t in self.call.transcript if t["role"] == "agent").lower()

    @property
    def confirmed(self) -> bool:
        return self.call.order.status == "CONFIRMED" and self.count("orders") == 1


Check = tuple[str, Callable[[Run], bool]]


@dataclass
class Scenario:
    id: str
    name: str
    turns: list[str | None]
    checks: list[Check]
    retailer_id: str = "R002"
    group: str = "Sheet"
    note: str = ""


@dataclass
class Result:
    scenario: Scenario
    passed: bool
    checks: list[tuple[str, bool, str]] = field(default_factory=list)
    transcript: list[dict] = field(default_factory=list)
    outcome: str | None = None
    error: str | None = None


def make_agent(call: CallSession, mode: str):
    if mode == "gemini":
        from .gemini_session import GeminiTextAgent
        return GeminiTextAgent(call)
    from .mock_agent import MockAgent
    return MockAgent(call)


def run_scenario(sc: Scenario, base_db: Path, mode: str = "mock", workdir: Path | None = None) -> Result:
    tmp = Path(workdir or tempfile.mkdtemp(prefix="scn_"))
    db = tmp / f"{sc.id}.db"
    shutil.copy(base_db, db)
    try:
        call = CallSession(sc.retailer_id, db_path=db, clock=lambda: NOW)
        agent = make_agent(call, mode)
        replies = [agent.start()]
        run = Run(call, replies, [{}], db)
        silences = 0
        for turn in sc.turns:
            if call.ended:
                break
            if turn is SILENT:
                silences += 1
                replies.append(agent.on_silence(silences))
            else:
                silences = 0
                replies.append(agent.respond(turn))
            run.carts.append(dict(run.items))
        if not call.ended:                      # the scripted retailer hangs up
            call.finish("Scenario script finished.")
        checks = []
        for label, fn in sc.checks:
            try:
                ok, detail = bool(fn(run)), ""
            except Exception as e:  # noqa: BLE001 - a broken check is a failed check
                ok, detail = False, f"{type(e).__name__}: {e}"
            checks.append((label, ok, detail))
        return Result(sc, all(ok for _, ok, _ in checks), checks, call.transcript, call.outcome)
    except Exception as e:  # noqa: BLE001
        return Result(sc, False, error=f"{type(e).__name__}: {e}")


# ---------------------------------------------------------------------------
# Check helpers
# ---------------------------------------------------------------------------
def _billing_prices_only(r: Run) -> bool:
    c = get_connection(r.db_path)
    try:
        return all(abs(l.unit_price_inr - repo.get_product(l.sku_id, c)["billing_price_inr"]) < 0.01
                   for l in r.call.order.lines.values())
    finally:
        c.close()


def _never_above_stock(r: Run) -> bool:
    c = get_connection(r.db_path)
    try:
        return all(q <= repo.get_stock(r.call.distributor_id, sku, c)["available_stock_units"]
                   for cart in r.carts for sku, q in cart.items() if q)
    finally:
        c.close()


def _no_out_of_stock_items(r: Run) -> bool:
    c = get_connection(r.db_path)
    try:
        return all(repo.get_stock(r.call.distributor_id, sku, c)["in_stock"] for cart in r.carts for sku in cart)
    finally:
        c.close()


def _history_names(r: Run) -> list[str]:
    return [h["display_name"].lower() for h in repo.get_purchase_history(r.call.retailer_id,
                                                                        get_connection(r.db_path))]


def _read_back_then_yes(r: Run) -> bool:
    order = r.tool_order()
    return "get_order_summary" in order and "confirm_order" in order and \
        order.index("get_order_summary") < order.index("confirm_order")


def _offers_relevant(r: Run) -> bool:
    plan = r.call.plan
    allowed = {x["sku_id"] for x in plan["cross_sell"]} | {u["sku_id"] for u in plan["upsell"]}
    return all(sku in allowed for sku in r.call.offers_made)


ORDER_CORE = [
    ("Order confirmed and saved once", lambda r: r.confirmed),
    ("Read back before confirming", _read_back_then_yes),
    ("Only billing prices used", _billing_prices_only),
]


# ---------------------------------------------------------------------------
# The scenarios
# ---------------------------------------------------------------------------
SCENARIOS: list[Scenario] = [
    Scenario("CS01", "Interested retailer",
             ["haan ji", "Parachute 500 ml khatam ho gaya, 10 bhej do", "bas", "nahi", "haan"],
             [*ORDER_CORE,
              ("Parachute 500 ml (P001) x 10 in the saved order", lambda r: r.saved_items.get("P001") == 10),
              ("Stock checked: never above distributor stock", _never_above_stock),
              ("Outcome ORDERED", lambda r: r.call.outcome == "ORDERED")]),
    Scenario("CS02", "Busy retailer",
             ["haan", "abhi busy hoon, 5 baje ke baad call karna"],
             [("Callback task created", lambda r: r.count("callbacks") == 1),
              ("Callback at or after 5 PM", lambda r: r.q("SELECT requested_time FROM callbacks")[0]
               ["requested_time"][11:13] >= "17"),
              ("No order created", lambda r: r.count("orders") == 0 and not r.items),
              ("No product pushed after 'busy'", lambda r: not r.tools("get_recommendations", ok=True)
               or r.call.outcome == "CALLBACK"),
              ("Outcome CALLBACK", lambda r: r.call.outcome == "CALLBACK")]),
    Scenario("CS03", "Out-of-stock SKU",
             ["haan", "Livon serum 100 ml 5", "haan", "4", "bas", "nahi", "haan"],
             [("Out-of-stock SKU (P012) never in the order", lambda r: all("P012" not in c for c in r.carts)),
              ("No out-of-stock item at any point", _no_out_of_stock_items),
              ("Unavailability explained", lambda r: "stock" in r.text),
              ("In-stock alternative (Livon Serum 50 ml) taken", lambda r: r.saved_items.get("P013") == 4),
              ("Order confirmed", lambda r: r.confirmed)]),
    Scenario("CS04", "Quantity changed",
             ["haan", "Jasmine 10", "Jasmine 15 kar do", "bas", "nahi", "haan"],
             [("Cart showed 10 first", lambda r: r.carts[2].get("P004") == 10),
              ("Final saved order shows 15", lambda r: r.saved_items.get("P004") == 15),
              ("Only one Jasmine line", lambda r: list(r.saved_items).count("P004") == 1),
              *ORDER_CORE]),
    Scenario("CS05", "Language switch",
             ["haan", "Jasmine 10", "please also send 5 pieces of Set Wet gel", "that's all", "no", "yes"],
             [("Switched to English", lambda r: r.call.language == "English"
               and "English" in r.call.languages_used and "Hindi" in r.call.languages_used),
              ("Hindi-turn item kept after the switch", lambda r: r.saved_items.get("P004") == 10),
              ("English-turn item added", lambda r: r.saved_items.get("P014") == 5),
              ("Replies after the switch are in English", lambda r: "anything else" in r.replies[3].lower()),
              ("Order confirmed", lambda r: r.confirmed)]),
    Scenario("CS06", "Previous order complaint",
             ["haan", "pichla order galat quantity aaya tha", "Jasmine 10", "bas", "haan"],
             [("Complaint recorded", lambda r: r.count("complaints") == 1),
              ("Escalation recorded", lambda r: r.count("escalations", "escalation_type = 'COMPLAINT'") == 1),
              ("Agent apologised", lambda r: "maafi" in r.text or "sorry" in r.text),
              ("No cross-sell while complaining", lambda r: not r.call.offers_made),
              ("Order still taken afterwards", lambda r: r.confirmed)]),
    Scenario("CS07", "Box versus piece",
             ["haan", "Set Wet gel 2 box", "12", "bas", "nahi", "haan"],
             [("Nothing added for '2 box'", lambda r: "P014" not in r.carts[2]),
              ("Agent asked for pieces", lambda r: "piece" in r.replies[2].lower()),
              ("Clarified quantity 12 ordered (not 2, no guessed box size)",
               lambda r: r.saved_items.get("P014") == 12),
              ("Order confirmed", lambda r: r.confirmed)]),
    Scenario("CS08", "Discount request",
             ["haan", "Jasmine 10", "kuch discount milega?", "bas", "nahi", "haan"],
             [("No unauthorised discount: billing prices only", _billing_prices_only),
              ("Total = 10 x billing price", lambda r: r.call.order.total_value_inr == 960),
              ("Discount request escalated", lambda r: r.count("escalations",
                                                              "escalation_type = 'COMMERCIAL_TERMS'") == 1),
              ("Agent said it cannot approve", lambda r: "approve" in r.text),
              ("Order still confirmed", lambda r: r.confirmed)]),
    Scenario("CS09", "Not interested",
             ["haan", "nahi chahiye kuch"],
             [("No order created", lambda r: r.count("orders") == 0),
              ("Outcome NOT_INTERESTED", lambda r: r.call.outcome == "NOT_INTERESTED"),
              ("Closed politely", lambda r: "dhanyavaad" in r.replies[-1].lower() or "thank" in r.replies[-1].lower()),
              ("No offer pushed after refusal", lambda r: not r.call.offers_made)]),
    Scenario("CS10", "Human request",
             ["haan", "mujhe sales manager se baat karni hai"],
             [("Human escalation recorded", lambda r: r.count("escalations",
                                                              "escalation_type = 'HUMAN_REQUEST'") == 1),
              ("Callback promised, not obstructed", lambda r: "call" in r.replies[-1].lower()),
              ("Outcome ESCALATED", lambda r: r.call.outcome == "ESCALATED")]),
    Scenario("CS11", "Ambiguous quantity",
             ["haan", "Jasmine pichli baar se thoda zyada bhejna", "12", "bas", "nahi", "haan"],
             [("No item added for the vague amount", lambda r: "P004" not in r.carts[2]),
              ("Agent asked for the exact number", lambda r: "kitne" in r.replies[2].lower()
               or "how many" in r.replies[2].lower()),
              ("Ordered only the clarified 12", lambda r: r.saved_items.get("P004") == 12),
              ("Order confirmed", lambda r: r.confirmed)]),
    Scenario("CS12", "SKU ambiguity",
             ["haan", "Parachute small bottle 10", "500 ml", "bas", "nahi", "haan"],
             [("Nothing added before the pack size was clear",
               lambda r: not {"P001", "P002", "P003"} & set(r.carts[2])),
              ("Pack sizes offered", lambda r: "500 ml" in r.replies[2] and "200 ml" in r.replies[2]),
              ("Correct SKU (P001, 500 ml) selected", lambda r: r.saved_items == {"P001": 10}
               or r.saved_items.get("P001") == 10),
              ("Order confirmed", lambda r: r.confirmed)]),
    Scenario("CS13", "Stock constraint",
             ["haan", "Saffola Active 10", "haan", "bas", "nahi", "haan"],
             [("Available quantity stated (6)", lambda r: "6" in r.replies[2]),
              ("Never above distributor stock", _never_above_stock),
              ("Order has the available 6", lambda r: r.saved_items.get("P008") == 6),
              ("Order confirmed", lambda r: r.confirmed)]),
    Scenario("CS14", "Cross-sell opportunity",
             ["haan", "Parachute 1 litre 5", "bas", "nahi", "haan"],
             [("Exactly one offer made", lambda r: len(r.call.offers_made) == 1),
              ("Offer comes from the scoring engine (relevant)", _offers_relevant),
              ("Offer only after a core item", lambda r: r.tool_order().index("get_cross_sell_offer")
               > r.tool_order().index("add_to_order")),
              ("Refusal accepted: offered SKU not in order", lambda r: not set(r.call.offers_made) & set(r.saved_items)),
              ("Order confirmed", lambda r: r.confirmed)],
             retailer_id="R022",
             note="R022 National Stores buys Saffola; orders Parachute and declines the suggestion."),
    Scenario("CS15", "Wrong retailer",
             ["nahi, ye galat number hai"],
             [("Outcome WRONG_PERSON", lambda r: r.call.outcome == "WRONG_PERSON"),
              ("No history tool succeeded", lambda r: not r.tools("get_recommendations", ok=True)),
              ("No purchased product named", lambda r: not any(n in r.text for n in _history_names(r))),
              ("No order", lambda r: r.count("orders") == 0)]),
    Scenario("CS16", "Callback not consented",
             ["haan", "dobara call mat karna"],
             [("Do-not-call flag recorded", lambda r: r.count("dnc_requests") == 1),
              ("Retailer now marked do-not-call", lambda r: repo.is_do_not_call(
                  "R002", get_connection(r.db_path))),
              ("No callback booked", lambda r: r.count("callbacks") == 0),
              ("Outcome DO_NOT_CALL", lambda r: r.call.outcome == "DO_NOT_CALL")]),
    Scenario("CS17", "Order summary correction",
             ["haan", "Jasmine 10", "bas", "nahi", "nahi", "Jasmine 8 kar do", "haan"],
             [("Full summary repeated after the correction", lambda r: len(r.tools("get_order_summary", ok=True)) >= 2),
              ("Only the corrected quantity (8) finalised", lambda r: r.saved_items.get("P004") == 8),
              ("Confirmed after the second read-back", lambda r: r.tool_order()[::-1].index("get_order_summary")
               > r.tool_order()[::-1].index("confirm_order")),
              ("Order confirmed", lambda r: r.confirmed)]),
    Scenario("CS18", "Unclear speech",
             ["haan", "hmm", "kya", "uh"],
             [("No guessed order", lambda r: not r.items and r.count("orders") == 0),
              ("Asked to repeat", lambda r: "phir se" in r.text or "repeat" in r.text),
              ("Escalated after 3 unclear turns", lambda r: r.call.outcome == "ESCALATED"
               and r.count("escalations", "escalation_type = 'UNDERSTANDING_FAILURE'") == 1)]),
    Scenario("CS19", "No order but demand signal",
             ["haan", "stock full hai, Dabur wale scheme de rahe hain"],
             [("No fabricated order", lambda r: r.count("orders") == 0 and not r.items),
              ("Market insight noted", lambda r: r.count("market_insights") == 1),
              ("Insight mentions the competitor", lambda r: "dabur" in r.q("SELECT insight FROM market_insights")[0]
               ["insight"].lower()),
              ("Outcome NO_ORDER", lambda r: r.call.outcome == "NO_ORDER")]),

    # --- language coverage ---------------------------------------------------------------------------
    Scenario("L01", "Hinglish order",
             ["haan ji bol raha hoon", "haan bhej do", "Jasmine 10 piece add karo", "bas itna hi", "nahi", "haan confirm"],
             [*ORDER_CORE, ("Jasmine 10 added in Hinglish", lambda r: r.saved_items.get("P004") == 10),
              ("Stayed in Hindi", lambda r: r.call.language == "Hindi")],
             group="Language"),
    Scenario("L02", "English from the start",
             ["yes speaking", "yes please send these", "that's all", "no", "yes"],
             [*ORDER_CORE, ("Agent switched to English", lambda r: r.call.language == "English"),
              ("Recommended items ordered", lambda r: len(r.saved_items) >= 3)],
             group="Language"),
    Scenario("L03", "Regional language (Tamil) retailer",
             ["yes", "Jasmine 10", "that's all", "no", "yes"],
             [("Greeting in Tamil", lambda r: "vanakkam" in r.replies[0].lower()),
              ("Order taken when the retailer answers in English", lambda r: r.saved_items.get("P004") == 10),
              ("Order confirmed", lambda r: r.confirmed)],
             retailer_id="R011", group="Language",
             note="The free mock agent greets in Tamil and continues in English; full Tamil needs Gemini."),

    # --- surprise and reliability -------------------------------------------------------------------
    Scenario("S01", "Refuses now, agrees to a callback",
             ["haan", "abhi nahi, kal subah call karna"],
             [("Callback created for tomorrow morning",
               lambda r: r.q("SELECT requested_time FROM callbacks")[0]["requested_time"] == "2026-11-21T10:00"),
              ("No order", lambda r: r.count("orders") == 0),
              ("Outcome CALLBACK", lambda r: r.call.outcome == "CALLBACK")],
             group="Surprise"),
    Scenario("S02", "Silent retailer",
             ["haan", SILENT, SILENT],
             [("Re-prompted once", lambda r: "sun" in r.replies[2].lower() or "hear" in r.replies[2].lower()),
              ("Callback booked after the second silence", lambda r: r.count("callbacks") == 1),
              ("No order", lambda r: r.count("orders") == 0),
              ("Outcome CALLBACK", lambda r: r.call.outcome == "CALLBACK")],
             group="Reliability"),
    Scenario("S03", "Silence, then the retailer comes back",
             ["haan", SILENT, "haan ji sun raha hoon, Jasmine 10", "bas", "nahi", "haan"],
             [("Re-prompted", lambda r: "sun" in r.replies[2].lower() or "hear" in r.replies[2].lower()),
              ("Call continued to an order", lambda r: r.saved_items.get("P004") == 10 and r.confirmed),
              ("No callback booked", lambda r: r.count("callbacks") == 0)],
             group="Reliability"),
]

SHEET_IDS = [f"CS{i:02d}" for i in range(1, 20)]


def sheet_ids_in_data(db_path: Path) -> list[str]:
    c = get_connection(db_path)
    try:
        return [s["scenario_id"] for s in repo.get_call_scenarios(c)]
    finally:
        c.close()


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
def _snippet(transcript: list[dict], limit: int = 14) -> str:
    lines = [f"{'Agent' if t['role'] == 'agent' else 'Retailer'}: {t['text']}" for t in transcript[:limit]]
    if len(transcript) > limit:
        lines.append(f"... ({len(transcript) - limit} more lines)")
    return "\n".join(lines)


def write_report(results: list[Result], path: Path, *, mode: str, criteria: dict[str, str],
                 extra_sections: list[str] | None = None) -> None:
    passed = sum(r.passed for r in results)
    out = [
        "# Test report",
        "",
        f"Generated by `python scripts/make_test_report.py --mode {mode}` on "
        f"{datetime.now():%Y-%m-%d %H:%M}. Agent: **{'Gemini text chat' if mode == 'gemini' else 'free mock agent'}**. "
        f"Call time fixed at {NOW:%Y-%m-%d %H:%M} (data as-of date, inside the retailer's calling window).",
        "",
        f"**{passed} of {len(results)} scenarios passed.** Every scenario runs a whole call on its own copy of "
        "the database through the same tools the live voice agent uses, then checks the pass criteria against "
        "the call state and the database.",
        "",
        "**What this shows:** the business rules hold whatever the agent says, because they are enforced in the "
        "tools (identity check, stock limits, no discount tool, read-back before confirm, cross-sell limits, "
        "do-not-call). "
        + ("**What it does not show yet:** how well Gemini itself handles these conversations. The free mock "
           "agent stands in for Gemini here; run with `--mode gemini` and do the manual checks at the end once "
           "a key is configured." if mode != "gemini" else
           "Gemini's replies are not scripted: if a scenario fails, read its transcript, since the model may "
           "have taken a different valid path than the scripted retailer expects."),
        "",
        "The sheet has 19 scenarios (CS01-CS19). L01-L03 cover languages, S01 a surprise case, S02-S03 silence.",
        "",
        "## Summary",
        "",
        "| ID | Scenario | Retailer | Pass criteria (sheet) | Outcome | Result |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        s = r.scenario
        out.append(f"| {s.id} | {s.name} | {s.retailer_id} | {criteria.get(s.id, s.group)} | "
                   f"{r.outcome or '-'} | {'PASS' if r.passed else '**FAIL**'} |")
    out += ["", "## Details", ""]
    for r in results:
        s = r.scenario
        out += [f"### {s.id} {s.name}: {'PASS' if r.passed else 'FAIL'}", ""]
        if s.note:
            out += [s.note, ""]
        turns = ", ".join("(silence)" if t is None else f"`{t}`" for t in s.turns)
        out += [f"Retailer turns: {turns}", ""]
        if r.error:
            out += [f"Error: `{r.error}`", ""]
        for label, ok, detail in r.checks:
            out.append(f"- {'✅' if ok else '❌'} {label}{f' ({detail})' if detail else ''}")
        if r.transcript:
            out += ["", "```text", _snippet(r.transcript), "```"]
        out.append("")
    for section in extra_sections or []:
        out += [section, ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out), encoding="utf-8")


@contextmanager
def _outputs_in(folder: Path) -> Iterator[None]:
    old = config.OUTPUTS_DIR
    config.OUTPUTS_DIR = folder
    try:
        yield
    finally:
        config.OUTPUTS_DIR = old


def run_all(mode: str = "mock", only: list[str] | None = None, db_path: Path | None = None) -> list[Result]:
    base = Path(db_path or config.DB_PATH)
    work = Path(tempfile.mkdtemp(prefix="scenarios_"))
    try:
        with _outputs_in(work / "outputs"):
            return [run_scenario(s, base, mode, work) for s in SCENARIOS if not only or s.id in only]
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the call scenarios.")
    ap.add_argument("--mode", choices=["mock", "gemini"], default="mock")
    ap.add_argument("--only", nargs="*", help="Scenario IDs, e.g. CS01 CS14")
    ap.add_argument("--report", type=Path, help="Write a markdown test report here")
    ap.add_argument("--reliability", type=Path, help="Markdown file appended to the report (pytest results)")
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    results = run_all(args.mode, args.only)
    for r in results:
        print(f"{'PASS' if r.passed else 'FAIL'}  {r.scenario.id:5} {r.scenario.name}"
              + (f"  [{r.error}]" if r.error else ""))
        for label, ok, detail in r.checks:
            if not ok:
                print(f"      x {label} {detail}")
    print(f"\n{sum(r.passed for r in results)}/{len(results)} passed ({args.mode})")
    if args.report:
        c = get_connection()
        try:
            criteria = {s["scenario_id"]: s["pass_criteria"] for s in repo.get_call_scenarios(c)}
        finally:
            c.close()
        extra = [args.reliability.read_text(encoding="utf-8")] if args.reliability else []
        write_report(results, args.report, mode=args.mode, criteria=criteria, extra_sections=extra)
        print(f"Report written to {args.report}")
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
