"""Gemini connections for a call.

- `GeminiLiveCall`: speech-to-speech over the Gemini Live API (used by the WebSocket bridge in Phase 5).
  16 kHz PCM16 mic audio in, 24 kHz PCM16 audio out, transcripts both ways, tool calls executed on
  the server via `CallSession.handle()`, barge-in (`interrupted`) passed through.
- `GeminiTextAgent`: the same prompt and tools over a normal text chat, to build and debug the agent
  in the terminal (`python -m app.cli_call R002 --mode gemini`).

Both need GEMINI_API_KEY (a free AI Studio key works) and a model name in backend/.env.
The free alternative with no API at all is `mock_agent.MockAgent`.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator

from . import config
from .prompts import KICKOFF_TEXT, SILENCE_NOTES, build_system_prompt
from .tools import CallSession, gemini_function_declarations

INPUT_AUDIO_MIME = "audio/pcm;rate=16000"
OUTPUT_SAMPLE_RATE = 24000


class GeminiConfigError(RuntimeError):
    pass


def _client(api_key: str | None = None, *, api_version: str | None = None):
    key = api_key or config.GEMINI_API_KEY
    if not key:
        raise GeminiConfigError("GEMINI_API_KEY is not set. Add a free key from https://aistudio.google.com "
                                "to backend/.env, or use the free mock mode (--mode mock).")
    from google import genai
    return genai.Client(api_key=key, http_options={"api_version": api_version} if api_version else None)


def _for_model(result: dict) -> dict:
    """Tool result as sent back to the model: drop bulky fields it does not need."""
    out = {k: v for k, v in result.items() if k not in {"record"}}
    if isinstance(out.get("order"), dict):
        o = out["order"]
        out["order"] = {"status": o["status"], "total_value_inr": o["total_value_inr"],
                        "items": [{"sku_id": i["sku_id"], "name": i["display_name"], "qty": i["quantity_units"],
                                   "line_value_inr": i["line_value_inr"]} for i in o["items"]]}
    return json.loads(json.dumps(out, default=str))


# ---------------------------------------------------------------------------
# Live (audio) session
# ---------------------------------------------------------------------------
class GeminiLiveCall:
    """One Gemini Live session bound to one CallSession.

    Usage:
        async with GeminiLiveCall(call) as live:
            # task 1: await live.send_audio(pcm16_chunk)  for each mic chunk
            # task 2: async for event in live.events(): forward to the browser
    Events: {"type": "audio", "data": bytes}, {"type": "transcript", "role", "text", "final"},
            {"type": "interrupted"}, {"type": "turn_complete"}, {"type": "tool_call", "name", "args", "result"},
            {"type": "ended", "outcome"}.
    Cart and call_end events come from `call.on_event`.
    """

    def __init__(self, call: CallSession, *, model: str | None = None, api_key: str | None = None,
                 voice: str | None = None, set_language_code: bool | None = None):
        self.call = call
        self.model = model or config.GEMINI_LIVE_MODEL
        if not self.model:
            raise GeminiConfigError("GEMINI_LIVE_MODEL is not set in backend/.env (pick a Live model available "
                                    "on your key in AI Studio).")
        # Live WebSockets use the beta endpoint. Newer SDKs default to v1.
        self._client = _client(api_key, api_version="v1beta")
        self.voice = voice or config.GEMINI_VOICE
        self.set_language_code = config.GEMINI_SET_LANGUAGE_CODE if set_language_code is None else set_language_code
        self._cm = None
        self.session = None
        self._agent_buf: list[str] = []
        self._retailer_buf: list[str] = []
        self.closed = False

    def live_config(self):
        from google.genai import types
        speech = {}
        if self.voice:
            speech["voice_config"] = types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice))
        if self.set_language_code:
            speech["language_code"] = self.call.retailer.get("language_code") or "hi-IN"
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=build_system_prompt(self.call.plan),
            tools=[types.Tool(function_declarations=gemini_function_declarations())],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            speech_config=types.SpeechConfig(**speech) if speech else None,
        )

    async def __aenter__(self) -> "GeminiLiveCall":
        self._cm = self._client.aio.live.connect(model=self.model, config=self.live_config())
        self.session = await self._cm.__aenter__()
        await self.session.send_realtime_input(text=KICKOFF_TEXT)   # outbound call: the agent speaks first
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        if self._cm is not None and not self.closed:
            self.closed = True
            self._flush_transcripts()
            await self._cm.__aexit__(None, None, None)

    async def send_audio(self, pcm16: bytes) -> None:
        from google.genai import types
        if not self.closed:
            await self.session.send_realtime_input(audio=types.Blob(data=pcm16, mime_type=INPUT_AUDIO_MIME))

    async def send_text(self, text: str) -> None:
        """Typed retailer input (debugging / accessibility)."""
        if not self.closed:
            self.call.add_transcript("retailer", text)
            await self.session.send_realtime_input(text=text)

    async def send_note(self, text: str) -> None:
        """A call-system note to the model (e.g. silence); not part of the transcript."""
        if not self.closed:
            await self.session.send_realtime_input(text=text)

    async def end_audio_stream(self) -> None:
        if not self.closed:
            await self.session.send_realtime_input(audio_stream_end=True)

    def _flush_transcripts(self) -> None:
        if self._retailer_buf:
            self.call.add_transcript("retailer", "".join(self._retailer_buf))
            self._retailer_buf = []
        if self._agent_buf:
            self.call.add_transcript("agent", "".join(self._agent_buf))
            self._agent_buf = []

    async def _run_tools(self, tool_call) -> AsyncIterator[dict]:
        from google.genai import types
        responses = []
        for fc in tool_call.function_calls or []:
            args = dict(fc.args or {})
            result = await asyncio.to_thread(self.call.handle, fc.name, args)
            responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response={"result": _for_model(result)}))
            yield {"type": "tool_call", "name": fc.name, "args": args, "result": result}
        if responses:
            await self.session.send_tool_response(function_responses=responses)

    async def events(self) -> AsyncIterator[dict]:
        """Receive loop. Runs until the call ends (end_call) or the session closes."""
        end_after_turn = False
        while not self.closed:
            async for msg in self.session.receive():
                if msg.tool_call:
                    async for ev in self._run_tools(msg.tool_call):
                        yield ev
                    if self.call.ended:
                        end_after_turn = True
                sc = msg.server_content
                if sc is None:
                    if msg.go_away is not None:
                        yield {"type": "go_away"}
                    continue
                if sc.input_transcription and sc.input_transcription.text:
                    if self._agent_buf:
                        self.call.add_transcript("agent", "".join(self._agent_buf))
                        self._agent_buf = []
                    self._retailer_buf.append(sc.input_transcription.text)
                    yield {"type": "transcript", "role": "retailer", "text": sc.input_transcription.text,
                           "final": False}
                if sc.output_transcription and sc.output_transcription.text:
                    if self._retailer_buf:
                        self.call.add_transcript("retailer", "".join(self._retailer_buf))
                        self._retailer_buf = []
                    self._agent_buf.append(sc.output_transcription.text)
                    yield {"type": "transcript", "role": "agent", "text": sc.output_transcription.text,
                           "final": False}
                if sc.model_turn and sc.model_turn.parts:
                    for part in sc.model_turn.parts:
                        if part.inline_data and part.inline_data.data:
                            yield {"type": "audio", "data": part.inline_data.data,
                                   "sample_rate": OUTPUT_SAMPLE_RATE}
                if sc.interrupted:
                    yield {"type": "interrupted"}
                if sc.turn_complete:
                    self._flush_transcripts()
                    yield {"type": "turn_complete"}
                    if end_after_turn:
                        yield {"type": "ended", "outcome": self.call.outcome}
                        await self.close()
                        return
            await asyncio.sleep(0)


# ---------------------------------------------------------------------------
# Text chat (terminal development)
# ---------------------------------------------------------------------------
class GeminiTextAgent:
    """Same prompt and tools as the Live call, over a text chat with manual function calling."""

    MAX_TOOL_ROUNDS = 8

    def __init__(self, call: CallSession, *, model: str | None = None, api_key: str | None = None):
        from google.genai import types
        self.call = call
        self.model = model or config.GEMINI_TEXT_MODEL
        if not self.model:
            raise GeminiConfigError("GEMINI_TEXT_MODEL is not set in backend/.env (any Gemini text model with "
                                    "function calling available on your key).")
        client = _client(api_key)
        self.chat = client.chats.create(model=self.model, config=types.GenerateContentConfig(
            system_instruction=build_system_prompt(call.plan),
            tools=[types.Tool(function_declarations=gemini_function_declarations())],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=0.4,
        ))
        self.tool_log: list[dict] = []

    def _send(self, message: Any) -> str:
        from google.genai import types
        response = self.chat.send_message(message)
        for _ in range(self.MAX_TOOL_ROUNDS):
            calls = response.function_calls or []
            if not calls:
                break
            parts = []
            for fc in calls:
                result = self.call.handle(fc.name, dict(fc.args or {}))
                self.tool_log.append({"name": fc.name, "args": dict(fc.args or {}), "status": result.get("status")})
                parts.append(types.Part.from_function_response(name=fc.name, response={"result": _for_model(result)}))
            response = self.chat.send_message(parts)
        text = (response.text or "").strip()
        self.call.add_transcript("agent", text)
        return text

    def start(self) -> str:
        return self._send(KICKOFF_TEXT)

    def respond(self, text: str) -> str:
        if self.call.ended:
            return ""
        self.call.add_transcript("retailer", text)
        return self._send(text)

    def on_silence(self, count: int) -> str:
        if self.call.ended:
            return ""
        return self._send(SILENCE_NOTES[min(count, 2)])
