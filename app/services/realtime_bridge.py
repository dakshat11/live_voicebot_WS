import json
import base64
import websockets
from app.core.config import settings

OPENAI_URL = f"wss://api.openai.com/v1/realtime?model={settings.model}"

class RealtimeBridge:
    """
    Manages our WebSocket connection to the OpenAI Realtime API.
    One instance = one user session.

    Separation of concerns:
    - Bridge knows about OpenAI's protocol (events, audio encoding, message types)
    - Bridge does NOT know about our DB, our agent, or our business logic
    - The WebSocket endpoint (websocket.py) uses the bridge and adds business logic
    """

    def __init__(self, session_id: str, system_prompt: str, tools: list = None):
        self.session_id = session_id
        self.system_prompt = system_prompt
        self.tools = tools or []
        self._ws = None  # not connected yet — connect() is a separate step

    async def connect(self):
        """
        Step 1: Open WebSocket to OpenAI with auth headers.
        Step 2: Consume the automatic session.created event OpenAI always sends first.
        Step 3: Send session.update to configure voice, audio format, VAD, system prompt, tools.
        Nothing works until this is called.
        """
        if not settings.openai_api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is not configured. Add it to .env or set it in the shell before starting the server."
            )

        headers = {
            "Authorization": f"Bearer {settings.openai_api_key}",
            "OpenAI-Beta": "realtime=v1"
        }

        self._ws = await websockets.connect(OPENAI_URL, additional_headers=headers)

        # OpenAI always fires session.created immediately on connect.
        # We MUST consume it or it blocks the recv() queue — we don't need its contents.
        await self._ws.recv()

        session_config = {
            "type": "session.update",   # dot notation — OpenAI rejects session_update (underscore)
            "session": {
                # Both text and audio must be listed — text-only won't return audio chunks
                "modalities": ["audio", "text"],
                "instructions": self.system_prompt,
                "voice": settings.voice,
                # pcm16 = raw 16-bit PCM samples. No MP3, no WAV headers, just raw bytes.
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                # Whisper transcribes the user's audio into text in parallel
                "input_audio_transcription": {"model": "whisper-1"},
                # server_vad = OpenAI detects when user stops speaking automatically.
                # After silence_duration_ms of quiet, it commits the buffer and generates a response.
                # In testing we bypass this with commit_audio() since we send a file, not a live mic.
                "turn_detection": {           # singular — "turn_detections" (plural) is rejected
                    "type": "server_vad",
                    "threshold": 0.5,         # sensitivity: 0=always trigger, 1=never trigger
                    "silence_duration_ms": 600,  # wait 600ms of silence before committing
                    "prefix_padding_ms": 300,    # include 300ms before speech started
                },
                "temperature": 0.7,
            }
        }

        # Attach tools if provided — used in Phase 6 with LangGraph agent
        if self.tools:
            session_config["session"]["tools"] = self.tools
            session_config["session"]["tool_choice"] = "auto"

        await self._ws.send(json.dumps(session_config))
        print(f"[{self.session_id}] Bridge connected to OpenAI | tools: {[t['name'] for t in self.tools]}")

    async def send_audio_chunk(self, audio_bytes: bytes):
        """
        Stream a raw PCM16 audio chunk to OpenAI's input buffer.

        Flow: Mic bytes → base64 encode → append to OpenAI's buffer.
        OpenAI accumulates these chunks. server_vad watches for silence
        and auto-commits the buffer when the user stops speaking.
        """
        await self._ws.send(json.dumps({
            "type": "input_audio_buffer.append",
            # OpenAI expects base64-encoded audio — WebSocket text frames can't carry raw bytes
            "audio": base64.b64encode(audio_bytes).decode("utf-8")
        }))

    async def commit_audio(self):
        """
        Manually tell OpenAI to process the buffered audio and generate a response.

        Why this exists: server_vad auto-commits when it detects silence in a live mic stream.
        But in testing (sending a WAV file), the stream ends abruptly with no silence — VAD
        never triggers. This manually fires the commit + response.create that VAD would have done.

        Also useful if you want to disable VAD and control turn-taking yourself.
        """
        # Tell OpenAI: "the user has finished speaking, process what's in the buffer"
        await self._ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
        # Tell OpenAI: "now generate a response based on the committed audio"
        await self._ws.send(json.dumps({"type": "response.create"}))

    async def send_function_result(self, call_id: str, result: dict):
        """
        After the LangGraph agent runs a tool, send the result back to OpenAI
        so it can continue generating its spoken response with the tool's data.
        """
        await self._ws.send(json.dumps({
            "type": "conversation.item.create",
            "call_id": call_id,
            "output": json.dumps(result)
        }))
        # Tell OpenAI to resume speaking now that it has the tool result
        await self._ws.send(json.dumps({"type": "response.create"}))

    async def cancel_response(self):
        """
        User interrupted the bot — stop generating the current audio response immediately.
        This is a voice-specific concept that didn't exist in the text milestone.
        """
        await self._ws.send(json.dumps({"type": "response.cancel"}))

    async def receive_events(self):
        """
        Async generator — yields one parsed OpenAI event at a time.

        Usage in the route:
            async for event in bridge.receive_events():
                handle event...

        The bridge owns the raw WebSocket loop. The route handler
        only sees clean Python dicts and decides what to do with each event type.
        """
        async for raw in self._ws:
            yield json.loads(raw)

    async def disconnect(self):
        """Close the OpenAI WebSocket cleanly. Always call this — leaked connections cost money."""
        if self._ws:
            await self._ws.close()
            print(f"[{self.session_id}] Bridge disconnected from OpenAI")
