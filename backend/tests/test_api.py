"""FastAPI REST endpoints and the /ws/call WebSocket bridge (mock mode and a fake Gemini Live session).
No network, no API key, no cost."""
import asyncio
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from app import config, ws_bridge
from app.main import app


@pytest.fixture()
def client(loaded, tmp_path, monkeypatch, _outputs_to_tmp):
    db = tmp_path / "api.db"
    shutil.copy(loaded.db_path, db)
    monkeypatch.setattr(config, "DB_PATH", db)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    with TestClient(app) as c:
        c.outputs = _outputs_to_tmp
        yield c


def run_call(client, lines, retailer="R002", mode="mock", end=False):
    """Type `lines` as the retailer; return all JSON messages up to call_end."""
    msgs = []
    with client.websocket_connect(f"/ws/call/{retailer}?mode={mode}") as ws:
        for line in lines:
            ws.send_json({"type": "text", "text": line})
        if end:
            ws.send_json({"type": "control", "action": "end_call"})
        while True:
            m = ws.receive_json()
            msgs.append(m)
            if m["type"] == "call_end":
                break
    return msgs


def of(msgs, kind):
    return [m for m in msgs if m["type"] == kind]


ORDER_LINES = ["haan ji", "haan bhej do", "Jasmine 10", "bas", "nahi", "haan"]


# --- REST -----------------------------------------------------------------------------------
def test_health_reports_free_mock_mode(client):
    h = client.get("/health").json()
    assert h["as_of_date"] == "2026-11-20" and h["modes"] == {"mock": True, "text": False, "live": False}
    assert h["default_mode"] == "mock"


def test_call_list_excludes_dnc(client):
    rows = client.get("/call-list").json()
    assert rows and all(r["eligible"] for r in rows) and "R001" not in {r["retailer_id"] for r in rows}
    assert [r["rank"] for r in rows] == list(range(1, len(rows) + 1)) and rows[0]["reasons"]
    every = client.get("/call-list", params={"include_ineligible": True}).json()
    assert any(r["retailer_id"] == "R001" and r["rank"] is None for r in every)


def test_retailer_profile_with_plan(client):
    r = client.get("/retailers/R002").json()
    assert r["retailer"]["retailer_name"] == "Modern Kirana Store" and r["purchase_history"]
    assert r["plan"]["core_recommendations"] and "retailer" not in r["plan"]
    assert client.get("/retailers/R999").status_code == 404
    assert len(client.get("/retailers", params={"language": "Hindi"}).json()) >= 1


def test_unknown_order_and_call_log_404(client):
    assert client.get("/orders/ORD-NOPE").status_code == 404
    assert client.get("/call-logs/CALL-NOPE").status_code == 404


# --- mock call over the WebSocket ---------------------------------------------------------------
def test_mock_call_places_order_everywhere(client):
    msgs = run_call(client, ORDER_LINES)
    assert msgs[0]["type"] == "call_start" and msgs[0]["mode"] == "mock" and msgs[0]["audio"] is None
    roles = [m["role"] for m in of(msgs, "transcript")]
    assert roles[:3] == ["agent", "retailer", "agent"]
    assert of(msgs, "cart_update")[-1]["order"]["status"] == "CONFIRMED"
    assert any(t["name"] == "confirm_order" and t["ok"] for t in of(msgs, "tool_event"))
    end = msgs[-1]
    assert end["outcome"] == "ORDERED" and end["order_id"].startswith("ORD-")
    oid = end["order_id"]
    # SQLite + REST
    assert [o["order_id"] for o in client.get("/orders").json()] == [oid]
    saved = client.get(f"/orders/{oid}").json()
    assert saved["confirmation_status"] == "CONFIRMED" and saved["record"]["order_id"] == oid
    # JSON files
    rec = json.loads((client.outputs / "orders" / f"{oid}.json").read_text(encoding="utf-8"))
    assert rec["retailer"]["retailer_id"] == "R002" and rec["total_value_inr"] == saved["total_value_inr"]
    log = client.get(f"/call-logs/{end['call']['call_id']}").json()
    assert log["outcome"] == "ORDERED" and log["transcript"][-1]["role"] == "agent"
    assert client.get("/call-logs", params={"retailer_id": "r002"}).json()[0]["outcome"] == "ORDERED"


def test_oms_accepts_matching_order_and_rejects_tampered(client):
    oid = run_call(client, ORDER_LINES)[-1]["order_id"]
    rec = client.get(f"/orders/{oid}").json()["record"]
    ack = client.post("/orders", json=rec).json()
    assert ack["status"] == "ACCEPTED" and ack["issues"] == []
    assert (client.outputs / "oms" / f"{ack['ack_id']}.json").is_file()
    rec["items"][0]["quantity_units"] += 1
    rec["items"][1]["unit_price_inr"] = 1.0
    bad = client.post("/orders", json=rec).json()
    assert bad["status"] == "REJECTED" and len(bad["issues"]) == 2
    ghost = client.post("/orders", json={"order_id": "ORD-FAKE", "items": [{"sku_id": "P004", "quantity_units": 1}]})
    assert ghost.json()["status"] == "REJECTED"
    assert client.post("/orders", json={"order_id": "X", "items": [{"sku_id": "P004",
                                                                    "quantity_units": 0}]}).status_code == 422


def test_busy_retailer_gets_callback(client):
    msgs = run_call(client, ["haan", "abhi busy hoon, shaam 7 baje call karna"])
    assert msgs[-1]["outcome"] == "CALLBACK" and msgs[-1]["order_id"] is None
    cbs = client.get("/callbacks", params={"retailer_id": "R002"}).json()
    assert len(cbs) == 1 and cbs[0]["status"] == "PENDING"
    assert (client.outputs / "callbacks" / f"{cbs[0]['callback_id']}.json").is_file()
    assert client.get("/orders").json() == []


def test_human_request_escalates(client):
    msgs = run_call(client, ["haan", "mujhe sales manager se baat karni hai"])
    assert msgs[-1]["outcome"] == "ESCALATED"
    esc = client.get("/escalations").json()
    assert len(esc) == 1 and esc[0]["escalation_type"] == "HUMAN_REQUEST"
    assert (client.outputs / "escalations" / f"{esc[0]['escalation_id']}.json").is_file()


def test_complaint_is_listed(client):
    run_call(client, ["haan", "pichla order galat quantity aaya tha"], end=True)
    assert len(client.get("/complaints").json()) == 1


def test_user_hangs_up_with_draft_cart(client):
    msgs = run_call(client, ["haan", "Jasmine 10"], end=True)
    assert msgs[-1]["outcome"] == "NO_ORDER"
    assert msgs[-1]["call"]["order"]["confirmation_status"] == "CANCELLED"
    assert client.get("/orders").json() == []


def test_disconnect_marks_call_abandoned(client):
    with client.websocket_connect("/ws/call/R002?mode=mock") as ws:
        ws.receive_json()                                   # call_start
        ws.send_json({"type": "text", "text": "haan"})
        ws.send_json({"type": "text", "text": "Jasmine 10"})
        while True:                                         # wait until the item is in the cart
            m = ws.receive_json()
            if m["type"] == "cart_update" and m["order"]["items"]:
                break
    logs = client.get("/call-logs").json()
    assert len(logs) == 1 and logs[0]["outcome"] == "ABANDONED"
    full = client.get(f"/call-logs/{logs[0]['call_id']}").json()
    assert full["order"]["confirmation_status"] == "DRAFT"      # kept unconfirmed, never sent
    assert client.get("/orders").json() == []


def test_audio_in_mock_mode_is_explained(client):
    with client.websocket_connect("/ws/call/R002?mode=mock") as ws:
        ws.receive_json()
        ws.receive_json()                                   # greeting
        ws.send_bytes(b"\x00\x00" * 160)
        m = ws.receive_json()
        assert m["type"] == "error" and m["code"] == "AUDIO_NEEDS_LIVE"
        ws.send_text("not json at all")                     # plain text counts as a typed turn
        assert ws.receive_json()["type"] == "transcript"


@pytest.mark.parametrize("path,code", [
    ("/ws/call/R001?mode=mock", "DO_NOT_CALL"),
    ("/ws/call/R999?mode=mock", "UNKNOWN_RETAILER"),
    ("/ws/call/R002?mode=live", "GEMINI_NOT_CONFIGURED"),
    ("/ws/call/R002?mode=text", "GEMINI_NOT_CONFIGURED"),
    ("/ws/call/R002?mode=fax", "BAD_MODE"),
])
def test_calls_refused(client, path, code):
    with client.websocket_connect(path) as ws:
        assert ws.receive_json()["code"] == code
    assert client.get("/call-logs").json() == []


def test_dnc_request_removes_retailer_from_call_list(client):
    assert run_call(client, ["haan", "dobara call mat karna"])[-1]["outcome"] == "DO_NOT_CALL"
    assert "R002" not in {r["retailer_id"] for r in client.get("/call-list").json()}
    with client.websocket_connect("/ws/call/R002?mode=mock") as ws:
        assert ws.receive_json()["code"] == "DO_NOT_CALL"


# --- live mode with a fake Gemini Live session ----------------------------------------------------
class FakeLive:
    """Stands in for GeminiLiveCall: speaks, waits for mic audio, then runs tools and hangs up."""
    instances = []

    def __init__(self, call):
        self.call, self.audio_in, self.texts = call, [], []
        self.got_audio = asyncio.Event()
        FakeLive.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def send_audio(self, pcm):
        self.audio_in.append(pcm)
        self.got_audio.set()

    async def send_text(self, text):
        self.texts.append(text)

    async def end_audio_stream(self):
        pass

    async def events(self):
        yield {"type": "transcript", "role": "agent", "text": "Namaste", "final": False}
        yield {"type": "audio", "data": b"\x01\x02\x03\x04"}
        yield {"type": "turn_complete"}
        await self.got_audio.wait()
        self.call.add_transcript("retailer", "haan ji")
        yield {"type": "interrupted"}
        await asyncio.to_thread(self.call.handle, "confirm_identity", {"is_correct_retailer": True})
        await asyncio.to_thread(self.call.handle, "end_call", {"outcome": "NOT_INTERESTED"})
        yield {"type": "ended", "outcome": self.call.outcome}


def test_live_mode_relays_audio_and_events(client, monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(config, "GEMINI_LIVE_MODEL", "fake-live-model")
    monkeypatch.setattr(ws_bridge, "GeminiLiveCall", FakeLive)
    FakeLive.instances.clear()
    assert client.get("/health").json()["default_mode"] == "live"
    frames = []
    with client.websocket_connect("/ws/call/R002") as ws:          # mode=auto -> live
        start = ws.receive_json()
        assert start["mode"] == "live" and start["audio"]["output_sample_rate"] == 24000
        ws.send_bytes(b"\x00\x00" * 320)                            # mic chunk
        while True:
            m = ws.receive()
            if m.get("bytes") is not None:
                frames.append(("audio", m["bytes"]))
                continue
            data = json.loads(m["text"])
            frames.append((data["type"], data))
            if data["type"] == "call_end":
                break
    kinds = [k for k, _ in frames]
    assert ("audio", b"\x01\x02\x03\x04") in frames
    assert "interrupted" in kinds and "turn_complete" in kinds and kinds[-1] == "call_end"
    assert frames[-1][1]["outcome"] == "NOT_INTERESTED"
    assert FakeLive.instances[0].audio_in == [b"\x00\x00" * 320]
    log = client.get("/call-logs").json()[0]
    assert log["outcome"] == "NOT_INTERESTED"
