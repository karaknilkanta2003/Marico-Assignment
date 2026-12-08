"""Reliability of the call bridge: silence, agent timeouts, Gemini errors and dropped connections.
Fake Gemini sessions and short timeouts; no network, no cost."""
import asyncio
import json
import time

import pytest

from app import config, ws_bridge
from app.mock_agent import MockAgent


def collect(ws, send=()):
    """Send JSON messages, then read until call_end. Returns (json_messages, audio_frames)."""
    for m in send:
        ws.send_json(m)
    msgs, audio = [], []
    while True:
        m = ws.receive()
        if m.get("bytes") is not None:
            audio.append(m["bytes"])
            continue
        data = json.loads(m["text"])
        msgs.append(data)
        if data["type"] == "call_end":
            return msgs, audio


def kinds(msgs):
    return [m["type"] for m in msgs]


@pytest.fixture()
def gemini_on(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(config, "GEMINI_LIVE_MODEL", "fake-live")
    monkeypatch.setattr(config, "GEMINI_TEXT_MODEL", "fake-text")


class BaseFakeLive:
    def __init__(self, call):
        self.call, self.notes, self.audio = call, [], []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def send_audio(self, pcm):
        self.audio.append(pcm)

    async def send_text(self, text):
        self.call.add_transcript("retailer", text)

    async def send_note(self, text):
        self.notes.append(text)

    async def end_audio_stream(self):
        pass

    async def wait_notes(self, n, limit=5.0):
        end = time.monotonic() + limit
        while len(self.notes) < n:
            if time.monotonic() > end:
                raise AssertionError(f"expected {n} silence notes, got {len(self.notes)}")
            await asyncio.sleep(0.01)


# --- silence ------------------------------------------------------------------------------------
class SilentRetailerLive(BaseFakeLive):
    """The model greets, gets two silence notes, and (as the prompt tells it) books a callback and hangs up."""
    instances = []

    def __init__(self, call):
        super().__init__(call)
        SilentRetailerLive.instances.append(self)

    async def events(self):
        self.call.add_transcript("agent", "Namaste ji, kya ye Modern Kirana Store hai?")
        yield {"type": "turn_complete"}
        await self.wait_notes(1)
        self.call.add_transcript("agent", "Hello ji, kya aap sun pa rahe hain?")
        yield {"type": "turn_complete"}
        await self.wait_notes(2)
        await asyncio.to_thread(self.call.handle, "schedule_callback",
                                {"preferred_time": "next calling window", "reason": "No response on the call"})
        await asyncio.to_thread(self.call.handle, "end_call", {"outcome": "CALLBACK"})
        yield {"type": "turn_complete"}
        yield {"type": "ended", "outcome": self.call.outcome}


def test_live_silence_reprompts_then_books_callback(client, gemini_on, monkeypatch):
    monkeypatch.setattr(config, "SILENCE_TIMEOUT_S", 0.2)
    monkeypatch.setattr(ws_bridge, "GeminiLiveCall", SilentRetailerLive)
    SilentRetailerLive.instances.clear()
    with client.websocket_connect("/ws/call/R002?mode=live") as ws:
        msgs, _ = collect(ws)
    live = SilentRetailerLive.instances[0]
    assert len(live.notes) == 2 and "hear you" in live.notes[0] and "schedule_callback" in live.notes[1]
    assert [m["count"] for m in msgs if m["type"] == "silence"] == [1, 2]
    assert msgs[-1]["outcome"] == "CALLBACK"
    assert len(client.get("/callbacks").json()) == 1


class TalkingRetailerLive(BaseFakeLive):
    """The retailer answers within the timeout: no silence note is ever sent."""

    async def events(self):
        for _ in range(3):
            yield {"type": "turn_complete"}
            await asyncio.sleep(0.05)
            yield {"type": "transcript", "role": "retailer", "text": "haan ji", "final": False}
        await asyncio.to_thread(self.call.handle, "end_call", {"outcome": "NOT_INTERESTED"})
        yield {"type": "ended", "outcome": self.call.outcome}


def test_live_no_silence_note_when_retailer_talks(client, gemini_on, monkeypatch):
    monkeypatch.setattr(config, "SILENCE_TIMEOUT_S", 0.2)
    monkeypatch.setattr(ws_bridge, "GeminiLiveCall", TalkingRetailerLive)
    with client.websocket_connect("/ws/call/R002?mode=live") as ws:
        msgs, _ = collect(ws)
    assert "silence" not in kinds(msgs) and msgs[-1]["outcome"] == "NOT_INTERESTED"


def test_typed_silence_reprompts_then_books_callback(client, monkeypatch):
    monkeypatch.setattr(config, "TYPED_SILENCE_TIMEOUT_S", 0.2)
    with client.websocket_connect("/ws/call/R002?mode=mock") as ws:
        msgs, _ = collect(ws, [{"type": "text", "text": "haan ji"}])
    agent_lines = [m["text"] for m in msgs if m["type"] == "transcript" and m["role"] == "agent"]
    assert [m["count"] for m in msgs if m["type"] == "silence"] == [1, 2]
    assert "sun pa rahe" in agent_lines[-2] and "baad mein call" in agent_lines[-1]
    assert msgs[-1]["outcome"] == "CALLBACK"
    cb = client.get("/callbacks").json()
    assert len(cb) == 1 and "No response" in cb[0]["reason"]


# --- agent failures --------------------------------------------------------------------------------
class SlowMockAgent(MockAgent):
    def respond(self, text):
        time.sleep(0.6)
        return super().respond(text)


def test_agent_timeout_saves_call_and_books_callback(client, monkeypatch):
    monkeypatch.setattr(config, "AGENT_TURN_TIMEOUT_S", 0.2)
    monkeypatch.setattr(ws_bridge, "MockAgent", SlowMockAgent)
    with client.websocket_connect("/ws/call/R002?mode=mock") as ws:
        msgs, _ = collect(ws, [{"type": "text", "text": "haan ji"}])
    errors = [m for m in msgs if m["type"] == "error"]
    assert errors and errors[0]["code"] == "AGENT_TIMEOUT"
    assert msgs[-1]["outcome"] == "ABANDONED"
    cb = client.get("/callbacks").json()
    assert len(cb) == 1 and "Call failed" in cb[0]["reason"]
    assert client.get("/call-logs").json()[0]["outcome"] == "ABANDONED"
    time.sleep(0.7)                         # let the slow worker thread finish: it must not change anything
    assert client.get("/call-logs").json()[0]["outcome"] == "ABANDONED"
    assert client.get("/orders").json() == []


class BrokenTextAgent:
    def __init__(self, call):
        self.call = call

    def start(self):
        self.call.add_transcript("agent", "Namaste ji!")
        return "Namaste ji!"

    def respond(self, text):
        raise RuntimeError("503 UNAVAILABLE: model overloaded")


def test_gemini_text_error_is_reported_and_recovered(client, gemini_on, monkeypatch):
    monkeypatch.setattr(ws_bridge, "GeminiTextAgent", BrokenTextAgent)
    with client.websocket_connect("/ws/call/R002?mode=text") as ws:
        msgs, _ = collect(ws, [{"type": "text", "text": "haan ji"}])
    err = [m for m in msgs if m["type"] == "error"][0]
    assert err["code"] == "AGENT_ERROR" and "overloaded" in err["message"]
    assert msgs[-1]["outcome"] == "ABANDONED" and len(client.get("/callbacks").json()) == 1


class CrashingLive(BaseFakeLive):
    wrong_person = False

    async def events(self):
        yield {"type": "audio", "data": b"\x00\x01"}
        if self.wrong_person:
            await asyncio.to_thread(self.call.handle, "confirm_identity", {"is_correct_retailer": False})
        else:
            await asyncio.to_thread(self.call.handle, "confirm_identity", {"is_correct_retailer": True})
            await asyncio.to_thread(self.call.handle, "add_to_order", {"sku_id": "P004", "quantity": "10"})
        raise ConnectionError("Gemini Live connection closed (1011)")


def test_gemini_live_error_keeps_draft_unconfirmed(client, gemini_on, monkeypatch):
    monkeypatch.setattr(ws_bridge, "GeminiLiveCall", CrashingLive)
    with client.websocket_connect("/ws/call/R002?mode=live") as ws:
        msgs, audio = collect(ws)
    assert audio == [b"\x00\x01"]
    assert [m["code"] for m in msgs if m["type"] == "error"] == ["AGENT_ERROR"]
    end = msgs[-1]
    assert end["outcome"] == "ABANDONED" and end["call"]["order"]["confirmation_status"] == "DRAFT"
    assert client.get("/orders").json() == [] and len(client.get("/callbacks").json()) == 1


def test_no_rescue_callback_for_wrong_person(client, gemini_on, monkeypatch):
    class WrongPersonCrash(CrashingLive):
        wrong_person = True
    monkeypatch.setattr(ws_bridge, "GeminiLiveCall", WrongPersonCrash)
    with client.websocket_connect("/ws/call/R002?mode=live") as ws:
        msgs, _ = collect(ws)
    assert msgs[-1]["outcome"] == "ABANDONED" and client.get("/callbacks").json() == []


# --- dropped browser connection ---------------------------------------------------------------------
class WaitingLive(BaseFakeLive):
    instances = []

    def __init__(self, call):
        super().__init__(call)
        WaitingLive.instances.append(self)

    async def events(self):
        await asyncio.to_thread(self.call.handle, "confirm_identity", {"is_correct_retailer": True})
        await asyncio.to_thread(self.call.handle, "add_to_order", {"sku_id": "P004", "quantity": "10"})
        yield {"type": "turn_complete"}
        await asyncio.sleep(3600)


def test_browser_drop_in_live_call_is_abandoned(client, gemini_on, monkeypatch):
    monkeypatch.setattr(ws_bridge, "GeminiLiveCall", WaitingLive)
    WaitingLive.instances.clear()
    with client.websocket_connect("/ws/call/R002?mode=live") as ws:
        ws.receive_json()                                   # call_start
        ws.send_bytes(b"\x00\x00" * 320)
        while True:
            m = ws.receive_json()
            if m["type"] == "cart_update" and m["order"]["items"]:
                break
    log = client.get("/call-logs").json()
    assert len(log) == 1 and log[0]["outcome"] == "ABANDONED"
    full = client.get(f"/call-logs/{log[0]['call_id']}").json()
    assert full["order"]["confirmation_status"] == "DRAFT" and "disconnected" in full["summary"]
    assert client.get("/orders").json() == [] and client.get("/callbacks").json() == []
    assert WaitingLive.instances[0].audio == [b"\x00\x00" * 320]
