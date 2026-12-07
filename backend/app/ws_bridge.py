"""`/ws/call/{retailer_id}`: one browser socket = one call.

Modes (query `?mode=`):
    live   Gemini Live speech-to-speech. Browser sends PCM16 16 kHz mic audio as binary frames and
           gets PCM16 24 kHz agent audio back as binary frames.
    text   Gemini text chat with the same tools (typed input, needs a free AI Studio key).
    mock   Free rule-based agent with the same tools (typed input, no key, no cost).
    auto   live if Gemini Live is configured, otherwise mock (default).

Browser -> server
    binary                                   mic audio chunk (live mode)
    {"type": "text", "text": "..."}          typed retailer turn (all modes)
    {"type": "control", "action": "end_call"}  hang up
    {"type": "control", "action": "mic_off"}   mic paused (live: flushes Gemini's audio buffer)

Server -> browser
    binary                                   agent audio (live mode)
    {"type": "call_start", ...}              call id, mode, retailer, language, audio formats
    {"type": "transcript", "role", "text", "final"}   partial (live) and final lines
    {"type": "tool_event", "name", "args", "status", "ok", "message"}
    {"type": "cart_update", "order": {...}}  live order cart
    {"type": "interrupted"} / {"type": "turn_complete"}  barge-in / end of agent turn (live)
    {"type": "error", "code", "message"}
    {"type": "call_end", "outcome", "order_id", "call": {...full call log...}}   then the socket closes

The call is always saved: an explicit end, the agent's end_call, or ABANDONED on a dropped connection
(a draft order then stays unconfirmed).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from . import config
from .gemini_session import (INPUT_AUDIO_MIME, OUTPUT_SAMPLE_RATE, GeminiConfigError, GeminiLiveCall,
                             GeminiTextAgent)
from .mock_agent import MockAgent
from .tools import CallSession

log = logging.getLogger(__name__)
router = APIRouter(tags=["call"])

MODES = ("auto", "live", "text", "mock")
_STOP = object()


def available_modes() -> dict[str, bool]:
    key = bool(config.GEMINI_API_KEY)
    return {"mock": True, "text": key and bool(config.GEMINI_TEXT_MODEL),
            "live": key and bool(config.GEMINI_LIVE_MODEL)}


def resolve_mode(mode: str) -> str:
    if mode == "auto":
        return "live" if available_modes()["live"] else "mock"
    return mode


class _Disconnected(Exception):
    pass


class CallBridge:
    """Runs one call over one accepted WebSocket."""

    def __init__(self, ws: WebSocket, call: CallSession, mode: str):
        self.ws, self.call, self.mode = ws, call, mode
        self.loop = asyncio.get_running_loop()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.client_gone = False
        call.on_event(self._on_call_event)

    # --- outbound: everything goes through one queue so frames never interleave ----------------
    def push(self, item) -> None:
        """Thread-safe: tools run in worker threads."""
        self.loop.call_soon_threadsafe(self.queue.put_nowait, item)

    def _on_call_event(self, ev: dict) -> None:
        if ev["type"] != "call_end":       # the bridge sends call_end itself, after the last words
            self.push(ev)

    async def sender(self) -> None:
        while True:
            item = await self.queue.get()
            if item is _STOP:
                return
            if self.client_gone:
                continue
            try:
                if isinstance(item, (bytes, bytearray)):
                    await self.ws.send_bytes(bytes(item))
                else:
                    await self.ws.send_text(json.dumps(item, ensure_ascii=False, default=str))
            except Exception:  # noqa: BLE001 - browser went away; keep draining
                self.client_gone = True

    # --- inbound ---------------------------------------------------------------------------------
    async def receive(self) -> tuple[str, object]:
        """('audio', bytes) | ('text', str) | ('control', action). Raises _Disconnected."""
        while True:
            msg = await self.ws.receive()
            if msg["type"] == "websocket.disconnect":
                raise _Disconnected()
            if msg.get("bytes") is not None:
                return "audio", msg["bytes"]
            raw = msg.get("text")
            if raw is None:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = {"type": "text", "text": raw}
            kind = data.get("type")
            if kind == "text" and str(data.get("text", "")).strip():
                return "text", str(data["text"]).strip()
            if kind == "control" and data.get("action"):
                return "control", data["action"]
            self.push({"type": "error", "code": "BAD_MESSAGE", "message": f"Ignored message: {raw[:100]}"})

    # --- typed modes (mock / Gemini text) ---------------------------------------------------------
    async def run_text(self, agent) -> None:
        await asyncio.to_thread(agent.start)              # its line arrives as a transcript event
        warned = False
        while not self.call.ended:
            kind, value = await self.receive()
            if kind == "text":
                await asyncio.to_thread(agent.respond, value)
            elif kind == "control" and value == "end_call":
                self.call.finish("Call ended by the user.")
            elif kind == "audio" and not warned:
                warned = True
                self.push({"type": "error", "code": "AUDIO_NEEDS_LIVE",
                           "message": f"Audio is only used in live mode; this call is in {self.mode} mode."})

    # --- live audio mode ----------------------------------------------------------------------------
    async def run_live(self, live: GeminiLiveCall) -> None:
        async def upstream():
            while not self.call.ended:
                kind, value = await self.receive()
                if kind == "audio":
                    await live.send_audio(value)
                elif kind == "text":
                    await live.send_text(value)
                elif value == "mic_off":
                    await live.end_audio_stream()
                elif value == "end_call":
                    self.call.finish("Call ended by the user.")
                    return

        async def downstream():
            async for ev in live.events():
                t = ev["type"]
                if t == "audio":
                    self.push(ev["data"])
                elif t == "transcript":
                    self.push(ev)                    # partial; the final line comes from the call session
                elif t in {"interrupted", "turn_complete", "go_away"}:
                    self.push({"type": t})
                elif t == "ended":
                    return

        up, down = asyncio.create_task(upstream()), asyncio.create_task(downstream())
        try:
            done, _ = await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (up, down):
                t.cancel()
            await asyncio.gather(up, down, return_exceptions=True)
        for t in done:
            t.result()                               # re-raise _Disconnected / Gemini errors

    # --- whole call ------------------------------------------------------------------------------
    async def run(self) -> None:
        send_task = asyncio.create_task(self.sender())
        r = self.call.retailer
        self.push({"type": "call_start", "call_id": self.call.call_id, "mode": self.mode,
                   "retailer": {k: r.get(k) for k in ("retailer_id", "retailer_name", "city", "state",
                                                       "preferred_language", "outlet_type", "distributor_id")},
                   "language": self.call.language,
                   "audio": {"input": INPUT_AUDIO_MIME, "output_sample_rate": OUTPUT_SAMPLE_RATE}
                   if self.mode == "live" else None})
        abandon_reason = None
        try:
            if self.mode == "live":
                async with GeminiLiveCall(self.call) as live:
                    await self.run_live(live)
            else:
                agent = MockAgent(self.call) if self.mode == "mock" else GeminiTextAgent(self.call)
                await self.run_text(agent)
        except _Disconnected:
            self.client_gone = True
            abandon_reason = "Browser disconnected before the call ended."
        except GeminiConfigError as e:
            self.push({"type": "error", "code": "GEMINI_NOT_CONFIGURED", "message": str(e)})
            abandon_reason = f"Gemini not configured: {e}"
        except Exception as e:  # noqa: BLE001 - never leave the call unsaved
            log.exception("Call %s failed", self.call.call_id)
            self.push({"type": "error", "code": "AGENT_ERROR", "message": f"The agent failed: {e}"})
            abandon_reason = f"Agent error: {e}"
        finally:
            if not self.call.ended:
                self.call.abandon(abandon_reason or "Call stopped before it ended.")
            else:
                self.call.save_call_log()            # re-save: includes the closing words
            self.push({"type": "call_end", "outcome": self.call.outcome, "order_id": self.call.order.order_id,
                       "call": self.call.call_log()})
            self.push(_STOP)
            await send_task


@router.websocket("/ws/call/{retailer_id}")
async def call_socket(ws: WebSocket, retailer_id: str, mode: str = "auto", days_elapsed: int = 0) -> None:
    await ws.accept()

    async def refuse(code: str, message: str) -> None:
        await ws.send_json({"type": "error", "code": code, "message": message})
        await ws.close(code=1008)

    if mode not in MODES:
        return await refuse("BAD_MODE", f"mode must be one of {', '.join(MODES)}")
    mode = resolve_mode(mode)
    if not available_modes()[mode]:
        return await refuse("GEMINI_NOT_CONFIGURED",
                            f"{mode} mode needs GEMINI_API_KEY and the model name in backend/.env. "
                            "Use mode=mock to run free.")
    try:
        call = await asyncio.to_thread(CallSession, retailer_id.strip().upper(), days_elapsed=max(0, days_elapsed))
    except KeyError:
        return await refuse("UNKNOWN_RETAILER", f"Unknown retailer {retailer_id}")
    if not call.can_call:
        return await refuse("DO_NOT_CALL", f"{call.retailer['retailer_name']} is on the Do-Not-Call list.")

    await CallBridge(ws, call, mode).run()
    if ws.client_state == WebSocketState.CONNECTED:
        with contextlib.suppress(Exception):
            await ws.close()
