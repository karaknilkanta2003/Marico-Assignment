"""Regenerate docs/test_report.md: scenarios + reliability + the full automated suites + the manual checklist.

    cd backend
    .venv\\Scripts\\python scripts\\make_test_report.py                 # free mock agent
    .venv\\Scripts\\python scripts\\make_test_report.py --mode gemini   # scenarios with Gemini text (needs a key)

Runs pytest (backend) and, if npm is available, vitest (frontend), then the scenario runner.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent

RELIABILITY = {
    "test_live_silence_reprompts_then_books_callback":
        "Live voice: retailer silent 10 s → agent asks once if they can hear → still silent → callback booked, CALLBACK",
    "test_live_no_silence_note_when_retailer_talks": "Live voice: no silence prompt while the retailer keeps talking",
    "test_typed_silence_reprompts_then_books_callback": "Typed call: same silence handling (longer timeout for typing)",
    "test_agent_timeout_saves_call_and_books_callback":
        "Agent reply takes too long → error shown, callback booked, call saved ABANDONED; late reply changes nothing",
    "test_gemini_text_error_is_reported_and_recovered":
        "Gemini text error (503) → error shown, callback booked, call saved ABANDONED",
    "test_gemini_live_error_keeps_draft_unconfirmed":
        "Gemini Live connection error mid-order → draft order stays unconfirmed, callback booked, ABANDONED",
    "test_no_rescue_callback_for_wrong_person": "Gemini error after 'wrong person' → no callback for that number",
    "test_browser_drop_in_live_call_is_abandoned":
        "Browser drops mid live call → ABANDONED, draft unconfirmed, no order sent",
    "test_disconnect_marks_call_abandoned": "Browser drops mid typed call → ABANDONED, draft unconfirmed",
    "test_calls_refused": "Do-not-call / unknown retailer / unconfigured mode refused before the call starts",
    "test_user_hangs_up_with_draft_cart": "User hangs up with an unconfirmed cart → cart cancelled, no order",
}

MANUAL = """## Manual checks (to do with a Gemini key, in the browser)

These need a real Gemini key, a microphone and a person. Run them once the key is in `backend/.env`.
The scenarios above can also be run with Gemini: `python scripts/make_test_report.py --mode gemini`.

| # | Check | How | Result |
|---|---|---|---|
| M1 | Full spoken Hindi call (Phase 6 done-criterion) | R002, Live voice: confirm shop, accept suggestions, read-back, "haan" → order JSON on screen | |
| M2 | Hindi → English mid-call | Start in Hindi, switch to English; cart kept, agent replies in English | |
| M3 | Out-of-stock request | Ask for "Livon serum 100 ml": agent says out of stock, offers 50 ml only | |
| M4 | Complaint about the previous order | "Pichla order galat quantity aaya tha": apology, complaint in Records | |
| M5 | Mid-call quantity change | "Jasmine 10" then "15 kar do": cart shows 15 | |
| M6 | "10 box" vs "10 piece" | Agent asks for pieces, does not guess a box size | |
| M7 | Refuses, then agrees to a callback | "Abhi nahi" → "kal subah call karna": callback in Records | |
| M8 | Barge-in | Talk over the agent: its audio stops at once | |
| M9 | Silence 10 s | Say nothing: agent asks once, then books a callback and ends | |
| M10 | Regional language | A Tamil retailer (e.g. R011): greeting and conversation in Tamil | |
| M11 | Marathi or Telugu retailer | R008 (Marathi) or R013 (Telugu) | |
| M12 | Network drop | Close the tab mid-call: Records shows the call as ABANDONED | |
"""


def run_pytest(xml_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pytest", "-q", f"--junitxml={xml_path}"], cwd=BACKEND,
                          capture_output=True, text=True)


def parse_junit(xml_path: Path) -> tuple[Counter, dict[str, Counter], dict[str, str]]:
    totals, per_file, by_test = Counter(), {}, {}
    for case in ET.parse(xml_path).getroot().iter("testcase"):
        cls = case.get("classname", "")
        file = cls.split(".")[1] if cls.startswith("tests.") else cls
        name = case.get("name", "").split("[")[0]
        state = "skipped" if case.find("skipped") is not None else \
            "failed" if case.find("failure") is not None or case.find("error") is not None else "passed"
        totals[state] += 1
        per_file.setdefault(file, Counter())[state] += 1
        if name not in by_test or state == "failed":      # parametrised: one failure fails the check
            by_test[name] = state
    return totals, per_file, by_test


def run_vitest() -> str:
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm or not (ROOT / "frontend" / "node_modules").is_dir():
        return "Frontend tests not run (npm or node_modules missing): `cd frontend && npm install && npm test`."
    p = subprocess.run([npm, "test", "--", "--reporter=dot"], cwd=ROOT / "frontend", capture_output=True,
                       text=True, encoding="utf-8", errors="replace", shell=sys.platform == "win32")
    lines = [ln for ln in (p.stdout + p.stderr).splitlines() if "Tests" in ln or "Test Files" in ln]
    clean = " / ".join(" ".join(ln.split()) for ln in lines)
    for code in ("\x1b[32m", "\x1b[39m", "\x1b[22m", "\x1b[1m", "\x1b[2m", "\x1b[90m", "\x1b[31m"):
        clean = clean.replace(code, "")
    return f"Frontend (vitest, `npm test`): {clean or 'see npm test output'}."


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["mock", "gemini"], default="mock")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "test_report.md")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        xml = Path(tmp) / "junit.xml"
        proc = run_pytest(xml)
        totals, per_file, by_test = parse_junit(xml)
        frontend = run_vitest()

        rel = ["## Reliability (automated, fake Gemini sessions)", "",
               "| Check | Result |", "|---|---|"]
        for name, text in RELIABILITY.items():
            state = by_test.get(name, "not found")
            rel.append(f"| {text} | {'PASS' if state == 'passed' else state.upper()} |")
        suite = ["## Automated test suites", "",
                 f"Backend (pytest): **{totals['passed']} passed, {totals['failed']} failed, {totals['skipped']} "
                 "skipped** (skipped = the opt-in Gemini scenario runs).", "",
                 "| File | Passed | Failed | Skipped |", "|---|---|---|---|"]
        for f, c in sorted(per_file.items()):
            suite.append(f"| {f} | {c['passed']} | {c['failed']} | {c['skipped']} |")
        suite += ["", frontend]
        extra = Path(tmp) / "extra.md"
        extra.write_text("\n".join(rel + [""] + suite + ["", MANUAL]), encoding="utf-8")

        sys.path.insert(0, str(BACKEND))
        from app import scenarios
        code = scenarios.main(["--mode", args.mode, "--report", str(args.out), "--reliability", str(extra)])
    if proc.returncode != 0:
        print(proc.stdout[-3000:])
    print(f"pytest: {dict(totals)} | {frontend}")
    return code or proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
