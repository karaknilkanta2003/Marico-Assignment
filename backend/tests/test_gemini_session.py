"""Gemini session wiring, tested offline with fake Gemini objects (no network, no API key, no cost)."""
import asyncio
import shutil
from datetime import datetime
from types import SimpleNamespace

import pytest
from google.genai import types

from app.gemini_session import GeminiConfigError, GeminiLiveCall, GeminiTextAgent
from app.prompts import build_system_prompt, opening_line
from app.tools import CallSession

NOW = datetime(2026, 11, 20, 17, 5)


@pytest.fixture()
def call(loaded, tmp_path):
    path = tmp_path / "call.db"
    shutil.copy(loaded.db_path, path)
    return CallSession("R002", db_path=path, clock=lambda: NOW)


# --- prompt ---------------------------------------------------------------------
def test_prompt_has_rules_but_no_purchase_history(call):
    p = build_system_prompt(call.plan, now=NOW)
    assert "Modern Kirana Store" in p and "Hindi" in p and "confirm_identity" in p
    assert "NO discounts" in p and "get_order_summary" in p
    for rec in call.plan["core_recommendations"]:            # history only via tools (CS15)
        assert rec["display_name"] not in p


def test_opening_line_in_preferred_language(call):
    assert opening_line(call.retailer).startswith("Namaste ji")
    assert opening_line(call.retailer, "English").startswith("Hello")


# --- config errors ------------------------------------------------------------------
def test_missing_key_or_model(call, monkeypatch):
    monkeypatch.setattr("app.config.GEMINI_API_KEY", "")
    with pytest.raises(GeminiConfigError):
        GeminiLiveCall(call, model="m")
    monkeypatch.setattr("app.config.GEMINI_LIVE_MODEL", "")
    with pytest.raises(GeminiConfigError):
        GeminiLiveCall(call, api_key="k")


def test_live_config_builds(call):
    cfg = GeminiLiveCall(call, model="test-model", api_key="test-key").live_config()
    assert cfg.response_modalities == [types.Modality.AUDIO] or cfg.response_modalities == ["AUDIO"]
    assert len(cfg.tools[0].function_declarations) == 20
    assert cfg.input_audio_transcription is not None and cfg.output_audio_transcription is not None


# --- live receive loop with a fake session ---------------------------------------------
def _msg(**kw):
    return types.LiveServerMessage(**kw)


def _fc(i, name, args):
    return types.FunctionCall(id=str(i), name=name, args=args)


class FakeLiveSession:
    def __init__(self, turns):
        self.turns = list(turns)
        self.tool_responses = []
        self.sent = []

    async def receive(self):
        if self.turns:
            for m in self.turns.pop(0):
                yield m

    async def send_tool_response(self, *, function_responses):
        self.tool_responses.extend(function_responses)

    async def send_realtime_input(self, **kw):
        self.sent.append(kw)


class FakeCM:
    async def __aexit__(self, *a):
        return None


def test_live_events_run_tools_and_forward_audio(call):
    turns = [
        [_msg(server_content=types.LiveServerContent(
            output_transcription=types.Transcription(text="Namaste ji!"),
            model_turn=types.Content(parts=[types.Part(inline_data=types.Blob(data=b"\x00\x01",
                                                                                mime_type="audio/pcm"))]))),
         _msg(server_content=types.LiveServerContent(turn_complete=True))],
        [_msg(server_content=types.LiveServerContent(input_transcription=types.Transcription(text="haan ji"))),
         _msg(tool_call=types.LiveServerToolCall(function_calls=[
             _fc(1, "confirm_identity", {"is_correct_retailer": True}),
             _fc(2, "add_to_order", {"sku_id": "P004", "quantity": "10"})])),
         _msg(server_content=types.LiveServerContent(interrupted=True)),
         _msg(server_content=types.LiveServerContent(turn_complete=True))],
        [_msg(tool_call=types.LiveServerToolCall(function_calls=[
            _fc(3, "end_call", {"outcome": "NOT_INTERESTED"})])),
         _msg(server_content=types.LiveServerContent(turn_complete=True))],
    ]
    live = GeminiLiveCall(call, model="test-model", api_key="test-key")
    live.session, live._cm = FakeLiveSession(turns), FakeCM()

    async def collect():
        return [ev async for ev in live.events()]

    events = asyncio.run(collect())
    kinds = [e["type"] for e in events]
    assert kinds.count("audio") == 1 and "interrupted" in kinds and kinds[-1] == "ended"
    assert [e["name"] for e in events if e["type"] == "tool_call"] == ["confirm_identity", "add_to_order", "end_call"]
    assert [r.id for r in live.session.tool_responses] == ["1", "2", "3"]
    assert live.session.tool_responses[1].response["result"]["status"] == "OK"
    assert "record" not in live.session.tool_responses[1].response["result"]
    assert [(t["role"], t["text"]) for t in call.transcript] == [("agent", "Namaste ji!"), ("retailer", "haan ji")]
    assert call.outcome == "NOT_INTERESTED" and live.closed


def test_send_audio_uses_16k_pcm(call):
    live = GeminiLiveCall(call, model="test-model", api_key="test-key")
    live.session = FakeLiveSession([])
    asyncio.run(live.send_audio(b"\x00\x00"))
    assert live.session.sent[0]["audio"].mime_type == "audio/pcm;rate=16000"


# --- text agent with a fake chat ----------------------------------------------------------
class FakeChat:
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []

    def send_message(self, message):
        self.sent.append(message)
        return self.responses.pop(0)


def test_text_agent_runs_function_calls(call):
    agent = GeminiTextAgent(call, model="test-model", api_key="test-key")
    agent.chat = FakeChat([
        SimpleNamespace(function_calls=[_fc(1, "confirm_identity", {"is_correct_retailer": True})], text=None),
        SimpleNamespace(function_calls=[_fc(2, "get_recommendations", {})], text=None),
        SimpleNamespace(function_calls=None, text="Dhanyavaad ji! Nihar 500 ml 8 piece bhej doon?"),
    ])
    reply = agent.respond("haan ji, bol raha hoon")
    assert reply.startswith("Dhanyavaad")
    assert [t["status"] for t in agent.tool_log] == ["OK", "OK"]
    assert call.identity_confirmed and call.transcript[-1]["role"] == "agent"
