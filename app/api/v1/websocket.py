import base64
import json
import asyncio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from app.services.realtime_bridge import RealtimeBridge
from app.core.config import settings

router = APIRouter(prefix="/ws", tags=["websocket"])

# System prompt is built once at startup from config.
# {bot_name} and {company_name} come from .env — one codebase, multiple clients.
SYSTEM_PROMPT = f"""You are {settings.bot_name}, a helpful customer support agent for {settings.company_name}.

Personality:
- Warm, helpful, professional
- This is a VOICE conversation — speak naturally, no bullet points
- Keep responses short (1-2 sentences unless asked for detail)

Rules:
- Only answer questions about {settings.company_name}'s products and services
- If you don't know, say so honestly — never guess
"""


@router.websocket("/voice/{session_id}")
async def voice_bridge(websocket: WebSocket, session_id: str):
    """
    Main production audio endpoint.
    Flow: Browser <-> FastAPI (this route) <-> RealtimeBridge <-> OpenAI Realtime API

    session_id: unique per user connection (e.g. "user-abc-123")
    Must be str — FastAPI rejects non-numeric strings if typed as int.
    """
    # Complete the WebSocket handshake with the browser
    await websocket.accept()

    # One bridge instance = one isolated OpenAI session for this user
    bridge = RealtimeBridge(session_id=session_id, system_prompt=SYSTEM_PROMPT)
    try:
        await bridge.connect()  # opens OpenAI WebSocket + configures session
    except Exception as exc:
        message = (
            "Backend is reachable, but the OpenAI Realtime bridge could not connect. "
            f"Model `{settings.model}` may be unavailable or the API key may not have access. "
            f"Details: {exc}"
        )
        print(f"[{session_id}] Bridge connection failed: {exc}")
        await websocket.send_text(json.dumps({"type": "error", "message": message}))
        await websocket.close(code=1011, reason="OpenAI bridge connection failed")
        return

    # In-memory transcript buffers for this session.
    # These accumulate streamed deltas into full sentences, then reset each turn.
    user_transcript = ""
    bot_transcript = ""

    # ── Loop 1: Browser → OpenAI ──────────────────────────────────────────────
    # Inbound traffic cop — the browser sends two types of data on the same WebSocket:
    #   bytes  → raw PCM16 audio from the microphone
    #   text   → JSON control messages (interrupt, commit, etc.)
    async def browser_to_openai():
        try:
            while True:
                # websocket.receive() catches BOTH bytes and text frames
                # (unlike receive_text() or receive_bytes() which only catch one type)
                data = await websocket.receive()

                if "bytes" in data:
                    # Raw mic audio — forward to OpenAI's input buffer.
                    # Bridge base64-encodes it since WebSocket text frames can't carry raw bytes.
                    # OpenAI's server_vad watches the buffer and auto-commits when silence detected.
                    await bridge.send_audio_chunk(data["bytes"])

                elif "text" in data:
                    msg = json.loads(data["text"])
                    msg_type = msg.get("type")

                    if msg_type == "interrupt":
                        # User started speaking while bot is talking — stop the current response
                        await bridge.cancel_response()

                    elif msg_type == "commit":
                        # Manually commit the audio buffer and request a response.
                        # Used in testing: WAV file has no live silence so VAD never triggers.
                        # In production with a real mic, VAD handles this automatically.
                        await bridge.commit_audio()

        except WebSocketDisconnect:
            print(f"[{session_id}] Browser disconnected")

    # ── Loop 2: OpenAI → Browser ──────────────────────────────────────────────
    # Post office — OpenAI fires a stream of mixed events for each turn.
    # Each event type has a different destination: speaker, UI transcript, logs, etc.
    async def openai_to_browser():
        nonlocal user_transcript, bot_transcript  # write to the session-level buffers

        async for event in bridge.receive_events():
            etype = event.get("type", "")

            if etype == "response.audio.delta":
                # A chunk of the bot's voice audio, base64-encoded.
                # Decode to raw bytes and forward immediately — don't buffer.
                # Browser starts playing before OpenAI finishes generating (real-time feel).
                await websocket.send_bytes(
                    base64.b64decode(event.get("delta", ""))
                )

            elif etype == "response.audio_transcript.delta":
                # Bot's spoken reply arriving word by word as text (parallel to audio).
                # Accumulate locally and forward to browser so the UI can show it live.
                bot_transcript += event.get("delta", "")
                await websocket.send_text(json.dumps({
                    "type": "bot_transcript_delta",
                    "text": event.get("delta", "")
                }))

            elif etype == "conversation.item.input_audio_transcription.completed":
                # Whisper finished transcribing what the user said.
                # The mic sent raw audio; this is the text version of it.
                # Forward to the UI so it can show "You said: ..." on screen.
                user_transcript = event.get("transcript", "")
                print(f"[{session_id}] 🎤 User: {user_transcript}")
                await websocket.send_text(json.dumps({
                    "type": "user_transcript",
                    "text": user_transcript
                }))

            elif etype == "response.text.delta":
                # Bot's reply in text, arriving word by word.
                # We don't forward this to the browser — user hears the audio version.
                # We accumulate it here for logging and future conversation saving.
                bot_transcript += event.get("delta", "")

            elif etype == "response.done":
                # Full reply is complete — log it, notify browser, reset buffers for next turn.
                print(f"[{session_id}] 🤖 Bot: {bot_transcript[:80]}...")
                await websocket.send_text(json.dumps({
                    "type": "response_done",
                    "transcript": bot_transcript  # send full transcript so UI can finalise bubble
                }))
                user_transcript = ""
                bot_transcript = ""

            elif etype == "input_audio_buffer.speech_started":
                # VAD detected the user starting to speak.
                # Tell the UI to show a "listening" indicator.
                await websocket.send_text(json.dumps({"type": "speech_started"}))

            elif etype == "input_audio_buffer.speech_stopped":
                # VAD detected the user stopped speaking.
                # Tell the UI to go back to idle state.
                await websocket.send_text(json.dumps({"type": "speech_stopped"}))

            elif etype == "error":
                err = event.get("error", {}).get("message", "Unknown")
                print(f"[{session_id}] ❌ OpenAI error: {err}")
                await websocket.send_text(json.dumps({"type": "error", "message": err}))

    # ── Run both loops concurrently ───────────────────────────────────────────
    # asyncio.gather runs browser_to_openai and openai_to_browser at the same time.
    # return_exceptions=True: if one loop dies, don't crash the other —
    # e.g. browser disconnects mid-response, openai_to_browser can still drain cleanly.
    try:
        await asyncio.gather(
            browser_to_openai(),
            openai_to_browser(),
            return_exceptions=True
        )
    finally:
        # Always runs — even on exception.
        # Closes the OpenAI connection cleanly. Leaked connections cost money.
        await bridge.disconnect()
