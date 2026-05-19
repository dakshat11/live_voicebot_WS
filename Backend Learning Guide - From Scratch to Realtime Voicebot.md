# Backend Learning Guide - From Scratch to Realtime Voicebot

> Purpose: This guide is for explaining this project confidently in an interview, demo, or first live project deployment.
>
> Tone: We are not pretending the frontend was hand-built. The frontend is AI-generated and useful for demoing. The backend is the focus: WebSockets, OpenAI Realtime, the bridge architecture, and the future LangGraph/database layers.

---

## 1. The Story of This Project

This project started with one learning goal:

> "I want to understand how a live voicebot backend works."

The final visible demo looks like a voice chatbot, but the backend was built in learning phases:

1. Start a basic FastAPI app.
2. Learn WebSocket basics with an echo endpoint.
3. Connect to OpenAI Realtime in text mode to understand the protocol.
4. Build a double WebSocket bridge.
5. Add raw audio streaming from browser to OpenAI.
6. Stream OpenAI audio back to the browser.
7. Add transcript and UI events.
8. Prepare the architecture for LangGraph tools, database memory, and production upgrades.

This is important because a real project is not built by magically writing the final code. We reduce uncertainty one layer at a time.

---

## 2. Current Project Map

The important backend files are:

```text
main.py
app/core/config.py
app/api/v1/dev.py
app/api/v1/websocket.py
app/services/realtime_bridge.py
tests/test_openai_connection.py
tests/test_audio_bridge.py
```

What each file does:

```text
main.py
  Creates the FastAPI app.
  Includes routers.
  Serves the frontend at /frontend/index.html.
  Provides a basic health route.

app/core/config.py
  Reads .env values using pydantic-settings.
  Stores model, OpenAI key, voice, bot name, company name.

app/api/v1/dev.py
  Contains learning/demo endpoints.
  /dev/echo proves basic WebSocket works.
  /dev/chat/{session_id} proves browser -> FastAPI -> OpenAI text bridge works.

app/services/realtime_bridge.py
  Owns the OpenAI Realtime WebSocket connection.
  Connects to OpenAI.
  Sends session.update.
  Sends microphone audio chunks.
  Receives OpenAI events.
  Cancels responses and commits audio when needed.

app/api/v1/websocket.py
  Owns the browser-facing WebSocket endpoint.
  Accepts browser connection at /ws/voice/{session_id}.
  Creates one RealtimeBridge per browser session.
  Runs two loops at the same time:
    Browser -> OpenAI
    OpenAI -> Browser
```

The frontend exists mainly to exercise the backend:

```text
frontend/index.html
  Captures mic audio.
  Sends PCM16 audio bytes to backend.
  Receives bot audio bytes.
  Plays them with AudioContext.
  Shows transcript/status events.
```

---

## 3. The Big Architecture

The core architecture is the "double WebSocket bridge".

```text
Browser
  |
  | WebSocket 1
  | ws://127.0.0.1:8000/ws/voice/{session_id}
  | Sends: raw PCM16 audio bytes
  | Receives: raw PCM16 bot audio bytes + JSON status events
  v
FastAPI Backend
  |
  | WebSocket 2
  | wss://api.openai.com/v1/realtime?model=...
  | Sends: JSON events, base64 audio
  | Receives: JSON events, base64 bot audio
  v
OpenAI Realtime API
```

FastAPI plays two roles at once:

```text
For the browser: FastAPI is a WebSocket server.
For OpenAI: FastAPI is a WebSocket client.
```

That is the main backend concept.

---

## 4. Why WebSocket Instead of REST?

REST works like this:

```text
Client sends request.
Server sends response.
Connection ends.
```

That is good for:

```text
GET /users
POST /orders
Upload a recorded audio file
Ask a normal chatbot question
```

But live voice needs this:

```text
User speaks while connection remains open.
Backend forwards audio while user is still speaking.
OpenAI starts sending audio while still generating.
User can interrupt the bot.
Backend can push events anytime.
```

That requires a persistent, bidirectional connection. That is why we used WebSockets.

Alternatives:

```text
REST:
  Simpler, but too slow for live voice because you wait for full recording.

SSE:
  Good for server -> browser streaming text.
  Not enough for voice because browser also needs to stream mic audio to server.

WebRTC:
  Excellent for real production voice/media.
  More complex than needed for this learning demo.

WebSocket:
  Best middle ground for learning and a localhost demo.
```

Decision:

> Use WebSocket because live voice is bidirectional streaming.

---

## 5. Phase 1 - Basic FastAPI App

The first step was not voice. The first step was proving the app starts.

Current `main.py` does this:

```python
app = FastAPI(...)
app.include_router(ws_router)
app.include_router(dev_router)
app.mount("/frontend", StaticFiles(directory="frontend", html=True), name="frontend")

@app.get("/")
def health_check():
    return {"status": "ok", "frontend": "/frontend/index.html"}
```

Why this matters:

```text
Before debugging WebSockets, audio, or OpenAI, we need to know:
  - FastAPI imports correctly.
  - The server starts.
  - Routes are registered.
  - The environment loads.
```

If `/` does not work, do not debug OpenAI. Fix app startup first.

---

## 6. Phase 2 - Echo WebSocket

The echo endpoint is in `app/api/v1/dev.py`.

```python
@router.websocket("/echo")
async def websocket_echo(websocket: WebSocket):
    await websocket.accept()
    while True:
        message = await websocket.receive_text()
        await websocket.send_text(json.dumps({"echo": message}))
```

What this taught:

```text
await websocket.accept()
  Completes the WebSocket handshake.
  Without this, the browser cannot really talk to the server.

await websocket.receive_text()
  Waits for a text frame from the client.

await websocket.send_text(...)
  Sends a text frame back to the client.

WebSocketDisconnect
  Happens when browser closes tab, refreshes, or network drops.
```

Why we built this:

> Before adding OpenAI, we needed to prove we understood a basic WebSocket lifecycle.

If the echo endpoint fails, the problem is not OpenAI. It is basic WebSocket setup.

---

## 7. Phase 3 - OpenAI Realtime Text Demo

Before voice, we tested OpenAI Realtime in text mode.

Why?

Voice adds many variables:

```text
Microphone permissions
Audio sample rate
PCM16 encoding
VAD
Audio playback
Binary frames
```

Text mode removes those variables. It lets us learn the Realtime API protocol first.

The text demo proves:

```text
Can we connect to OpenAI Realtime?
Can we send auth headers?
Can we receive session.created?
Can we send session.update?
Can we create a user message?
Can we request a response?
Can we stream response text deltas?
```

Important OpenAI Realtime sequence:

```text
1. Connect to wss://api.openai.com/v1/realtime?model=...
2. Send Authorization header.
3. Send OpenAI-Beta: realtime=v1 header.
4. Receive session.created.
5. Send session.update.
6. Send conversation.item.create.
7. Send response.create.
8. Receive response.text.delta events.
9. Receive response.done.
```

Decision:

> Learn OpenAI Realtime with text first, then add audio.

What could have happened if we skipped this:

```text
If audio failed, we would not know whether the issue was:
  - API key
  - Realtime access
  - WebSocket connection
  - Session config
  - Audio format
  - Browser microphone
```

Text mode isolates the OpenAI protocol.

---

## 8. Phase 4 - RealtimeBridge Service

`app/services/realtime_bridge.py` is the backend service that knows the OpenAI Realtime protocol.

Its responsibility:

```text
Connect to OpenAI.
Configure the session.
Send audio chunks.
Commit audio manually when needed.
Cancel responses.
Yield OpenAI events.
Disconnect cleanly.
```

It does not know about:

```text
FastAPI routes
Browser UI
Database
LangGraph
Business logic
```

That separation is intentional.

Why?

Because `RealtimeBridge` is an adapter around OpenAI. If tomorrow we change the route, frontend, or database, this service should remain mostly stable.

### connect()

```python
self._ws = await websockets.connect(OPENAI_URL, additional_headers=headers)
await self._ws.recv()
await self._ws.send(json.dumps(session_config))
```

Meaning:

```text
Open WebSocket to OpenAI.
Consume the initial session.created event.
Send session.update to configure this call.
```

Why consume `session.created`?

OpenAI sends it automatically. We do not need to act on it here. If we leave it unread, the next receive might get an old event when we expect something else.

### session.update

Current session config:

```python
{
  "modalities": ["audio", "text"],
  "instructions": self.system_prompt,
  "voice": settings.voice,
  "input_audio_format": "pcm16",
  "output_audio_format": "pcm16",
  "input_audio_transcription": {"model": "whisper-1"},
  "turn_detection": {
    "type": "server_vad",
    "threshold": 0.5,
    "silence_duration_ms": 600,
    "prefix_padding_ms": 300
  },
  "temperature": 0.7
}
```

Meaning:

```text
modalities:
  We want both audio and text events.

instructions:
  The system prompt/persona.

voice:
  Which OpenAI voice to use.

input_audio_format:
  Browser sends raw PCM16 audio.

output_audio_format:
  OpenAI sends raw PCM16 audio back.

input_audio_transcription:
  Ask OpenAI to transcribe the user's audio.

turn_detection:
  Let OpenAI detect when the user starts/stops speaking.

temperature:
  Controls response creativity.
```

Decision:

> Use `server_vad` because OpenAI can detect speech boundaries for us.

Alternative:

```text
Manual turn taking:
  Browser records until user presses stop.
  Backend sends input_audio_buffer.commit.
  Backend sends response.create.

Pros:
  More control.

Cons:
  Less natural.
  User has to click or frontend must implement its own VAD.
```

For a live voicebot demo, server VAD is the right starting point.

---

## 9. Phase 5 - Browser-Facing WebSocket API

The main route is:

```python
@router.websocket("/voice/{session_id}")
async def voice_bridge(websocket: WebSocket, session_id: str):
```

Because the router has:

```python
router = APIRouter(prefix="/ws", tags=["websocket"])
```

The full URL is:

```text
/ws/voice/{session_id}
```

Example:

```text
ws://127.0.0.1:8000/ws/voice/session-abc123
```

### Why session_id is a string

```python
session_id: str
```

Reason:

```text
Browser-generated session IDs look like session-x8p2az.
If this was typed as int, FastAPI would reject it.
```

This is a small but important backend detail.

---

## 10. The Two Concurrent Loops

The most important part of `websocket.py` is this:

```python
await asyncio.gather(
    browser_to_openai(),
    openai_to_browser(),
    return_exceptions=True
)
```

Why two loops?

Because both directions must happen at the same time.

```text
Loop 1:
  Browser -> FastAPI -> OpenAI
  Handles microphone audio and browser control messages.

Loop 2:
  OpenAI -> FastAPI -> Browser
  Handles bot audio, transcripts, VAD events, errors, response completion.
```

If we did this sequentially:

```text
Read all browser audio first.
Then read OpenAI response.
```

The bot would not feel realtime. We need simultaneous streaming.

### browser_to_openai()

This loop reads browser WebSocket frames.

The browser sends two kinds of frames:

```text
Binary frame:
  Raw PCM16 microphone audio bytes.

Text frame:
  JSON control messages like {"type": "commit"} or {"type": "interrupt"}.
```

Why use `websocket.receive()`?

```python
data = await websocket.receive()
```

Because it can receive both text and bytes.

Alternative:

```python
await websocket.receive_text()
```

Problem:

```text
It only handles text frames.
It would break when browser sends binary audio.
```

Decision:

> Use `websocket.receive()` because this endpoint accepts mixed frame types.

### openai_to_browser()

This loop reads OpenAI events from `RealtimeBridge`.

OpenAI sends everything as JSON text events. Audio comes base64-encoded inside JSON.

When OpenAI sends:

```text
response.audio.delta
```

Backend does:

```python
base64.b64decode(event.get("delta", ""))
await websocket.send_bytes(audio_bytes)
```

Why send raw bytes to browser instead of JSON base64?

```text
Raw bytes are cheaper and faster.
Browser audio playback wants bytes anyway.
No need to force frontend to decode base64.
```

Decision:

> OpenAI side uses JSON/base64 because OpenAI protocol requires it. Browser side uses binary frames because we control that protocol and it is simpler/faster.

---

## 11. Full Live Flow

Here is one complete turn.

```text
1. User opens frontend.
2. Browser creates session id.
3. Browser connects to ws://127.0.0.1:8000/ws/voice/{session_id}.
4. FastAPI accepts browser WebSocket.
5. FastAPI creates RealtimeBridge.
6. RealtimeBridge connects to OpenAI Realtime.
7. RealtimeBridge sends session.update.
8. Browser requests microphone permission.
9. Browser captures audio samples.
10. Browser converts Float32 audio to Int16 PCM.
11. Browser sends audio bytes to FastAPI.
12. FastAPI receives bytes.
13. FastAPI calls bridge.send_audio_chunk(bytes).
14. RealtimeBridge base64-encodes bytes.
15. RealtimeBridge sends input_audio_buffer.append to OpenAI.
16. OpenAI server VAD detects speech_started.
17. FastAPI forwards speech_started to browser.
18. Browser updates UI to listening.
19. OpenAI detects speech_stopped after silence.
20. FastAPI forwards speech_stopped to browser.
21. Browser updates UI to processing.
22. OpenAI transcribes user audio.
23. FastAPI receives conversation.item.input_audio_transcription.completed.
24. FastAPI forwards user_transcript to browser.
25. OpenAI starts generating spoken response.
26. FastAPI receives response.audio.delta.
27. FastAPI decodes base64 to raw PCM bytes.
28. FastAPI sends bytes to browser.
29. Browser plays audio chunk.
30. OpenAI sends response.audio_transcript.delta.
31. FastAPI forwards bot_transcript_delta to browser.
32. Browser appends bot text to transcript.
33. OpenAI sends response.done.
34. FastAPI forwards response_done to browser.
35. Browser returns to listening state.
```

That is the whole demo.

---

## 12. WebSocket Events in This Project

There are two event protocols:

```text
Browser <-> FastAPI protocol
FastAPI <-> OpenAI protocol
```

Do not confuse them.

### Browser -> FastAPI

```text
Binary audio bytes
  Meaning:
    Raw microphone audio.
  Backend action:
    bridge.send_audio_chunk(data["bytes"])

{"type": "interrupt"}
  Meaning:
    User interrupted while bot was talking.
  Backend action:
    bridge.cancel_response()

{"type": "commit"}
  Meaning:
    Manually finalize audio buffer and request response.
  Backend action:
    bridge.commit_audio()
  Used for:
    Testing with WAV files.
```

### FastAPI -> Browser

```text
Binary audio bytes
  Meaning:
    Bot speech audio.
  Browser action:
    Play through AudioContext.

{"type": "speech_started"}
  Meaning:
    OpenAI VAD says user started speaking.
  Browser action:
    Show listening state.

{"type": "speech_stopped"}
  Meaning:
    OpenAI VAD says user stopped speaking.
  Browser action:
    Show processing state.

{"type": "user_transcript", "text": "..."}
  Meaning:
    OpenAI transcribed the user's audio.
  Browser action:
    Display user's message.

{"type": "bot_transcript_delta", "text": "..."}
  Meaning:
    A piece of the bot's spoken response transcript.
  Browser action:
    Append text to bot bubble.

{"type": "response_done", "transcript": "..."}
  Meaning:
    Bot finished the current answer.
  Browser action:
    Finalize bot bubble and resume listening.

{"type": "error", "message": "..."}
  Meaning:
    Backend/OpenAI error.
  Browser action:
    Show error.
```

### FastAPI -> OpenAI

```text
session.update
  Configure the Realtime session.

input_audio_buffer.append
  Add a base64 audio chunk to OpenAI's input buffer.

input_audio_buffer.commit
  Tell OpenAI the user turn is complete.
  Mostly used for manual tests.

response.create
  Ask OpenAI to generate a response.

response.cancel
  Stop current response.

conversation.item.create
  Used later for function/tool results.
```

### OpenAI -> FastAPI

```text
session.created
  OpenAI says the session exists.

session.updated
  OpenAI accepted session config.

input_audio_buffer.speech_started
  VAD detected user speech.

input_audio_buffer.speech_stopped
  VAD detected user stopped speaking.

conversation.item.input_audio_transcription.completed
  User audio transcription finished.

response.audio.delta
  Bot audio chunk.

response.audio_transcript.delta
  Transcript delta for bot audio.

response.text.delta
  Text delta. In this project we mostly rely on audio transcript delta.

response.done
  The bot response is finished.

error
  OpenAI error event.
```

---

## 13. Audio Format: What You Need to Know

Browser microphone audio starts as:

```text
Float32 samples between -1 and 1
```

OpenAI expects:

```text
PCM16 signed 16-bit integer samples
```

So frontend converts:

```text
Float32 -> Int16Array -> raw ArrayBuffer
```

Then backend forwards:

```text
raw bytes -> base64 -> input_audio_buffer.append
```

Important details:

```text
Sample rate:
  We request 24000 Hz because OpenAI Realtime PCM commonly uses 24kHz.

Channels:
  Mono is simpler and expected.

Chunk size:
  Browser ScriptProcessor requires power-of-two buffer sizes.
  We fixed CHUNK_SIZE from 4800 to 4096.

WAV vs raw PCM:
  WAV files have headers.
  OpenAI input_audio_buffer.append wants raw PCM bytes, not WAV headers.
```

Common mistake:

```text
Sending a WAV file directly including its header.
```

Correct:

```text
Read frames from the WAV file and send only PCM frame bytes.
```

That is what `tests/test_audio_bridge.py` is trying to simulate.

---

## 14. Why We Keep RealtimeBridge Separate

We could have put all OpenAI code inside `websocket.py`.

We did not.

Why?

```text
websocket.py should know:
  - FastAPI WebSocket
  - Browser protocol
  - Session flow
  - What to forward to UI

realtime_bridge.py should know:
  - OpenAI WebSocket URL
  - OpenAI headers
  - OpenAI event names
  - Audio base64 encoding
  - session.update shape
```

This is separation of concerns.

If OpenAI changes its event format, we mostly edit `RealtimeBridge`.
If frontend changes its browser events, we mostly edit `websocket.py`.
If we add LangGraph, we connect it between these layers.

---

## 15. Current Limitations

The current backend demo works, but it is not production-complete.

Limitations:

```text
No database persistence yet.
No conversation memory across sessions.
No authentication.
No rate limiting.
No structured logging.
No function/tool handling implemented yet.
No LangGraph agent connected yet.
No production deployment configuration.
No retry/circuit breaker if OpenAI fails.
No proper audio resampling if browser ignores 24kHz request.
No per-session cost tracking.
```

This is okay for the current stage.

How to explain it:

> "This is a working backend proof-of-concept for realtime voice. I built the bridge and event flow first. The next phases are tool orchestration with LangGraph, persistence, memory, and production hardening."

That sounds honest and strong.

---

## 16. Bugs We Hit and What They Teach

### Bug: frontend showed backend not connected

Causes found:

```text
Invalid escaped quotes in index.html.
Hardcoded localhost can resolve to IPv6 while Uvicorn listens on IPv4.
Backend bridge errors were not clearly sent to frontend.
```

Fixes:

```text
Clean invalid JS escaping.
Use 127.0.0.1 for local WebSocket backend.
Send clear error if OpenAI bridge fails.
Serve frontend through FastAPI at /frontend/index.html.
```

Lesson:

> Connection problems are often not one thing. Check frontend JS, browser URL, backend route, server binding, and upstream OpenAI separately.

### Bug: microphone access error

Causes:

```text
Browser permissions.
Insecure origin/file URL.
Over-specific audio constraints.
Generic error message hiding real cause.
```

Fix:

```text
Use http://127.0.0.1:8000/frontend/index.html.
Try preferred audio constraints first.
Fallback to audio: true.
Show actual microphone error.
```

Lesson:

> Browser audio APIs fail for many reasons. Always surface the real error.

### Bug: createScriptProcessor buffer size

Cause:

```text
CHUNK_SIZE was 4800.
createScriptProcessor requires 0 or a power of two between 256 and 16384.
```

Fix:

```text
CHUNK_SIZE = 4096
```

Lesson:

> Audio APIs have strict low-level constraints. Read the error literally.

---

## 17. Decision Log

### Decision: FastAPI

Why:

```text
Async support is good.
WebSocket support is built in.
Python ecosystem fits OpenAI/LangChain/LangGraph.
Easy local development.
```

Alternative:

```text
Node.js:
  Also good for WebSockets.
  But LangGraph/OpenAI Python ecosystem was more relevant here.
```

### Decision: WebSockets

Why:

```text
Live voice needs bidirectional streaming.
```

Alternative:

```text
REST for recorded audio.
SSE for one-way streaming text.
WebRTC for more production-grade media transport.
```

### Decision: Double WebSocket bridge

Why:

```text
Browser should not connect directly to OpenAI.
API key must stay on backend.
Backend can inject system prompt, tools, memory, logging, and business rules.
```

What if browser connected directly to OpenAI?

```text
API key would be exposed.
No backend control over business logic.
Harder to add database/memory/tools.
Security risk.
```

### Decision: Raw bytes browser -> FastAPI

Why:

```text
Efficient.
No base64 overhead in our own protocol.
FastAPI can receive bytes directly.
```

Alternative:

```text
Send base64 JSON from browser.
Simpler to inspect manually, but bigger and slower.
```

### Decision: Base64 FastAPI -> OpenAI

Why:

```text
OpenAI Realtime protocol expects JSON events.
Audio must be base64 inside JSON.
```

### Decision: `server_vad`

Why:

```text
OpenAI detects turn boundaries.
Less frontend complexity.
Natural conversation flow.
```

Alternative:

```text
Manual push-to-talk or frontend VAD.
More control, but more code and more tuning.
```

### Decision: One RealtimeBridge per session

Why:

```text
Each user conversation needs isolated OpenAI session state.
Avoids mixing audio and transcripts between users.
```

Alternative:

```text
Shared bridge.
Bad idea: sessions would leak into each other.
```

### Decision: Keep frontend AI-generated

Why:

```text
The learning goal is backend.
Frontend is a test client for the backend.
```

How to say it:

> "The frontend is AI-generated for demo purposes. My focus was the backend architecture: WebSocket flow, OpenAI Realtime bridge, event routing, and future LangGraph/tool integration."

---

## 18. How LangGraph Fits Later

Important:

LangGraph does not replace the Realtime API.

Current Realtime API handles:

```text
Speech-to-text
LLM response generation
Text-to-speech
Voice activity detection
Streaming response
```

LangGraph should handle:

```text
Business logic
Tool routing
Database/API calls
Multi-step workflows
Decision traces
```

Correct mental model:

```text
User asks: "What is my order status?"

OpenAI Realtime:
  hears the audio
  understands user intent
  decides it needs a tool
  emits a function call event

FastAPI:
  receives function call event
  calls LangGraph agent

LangGraph:
  validates inputs
  routes to check_order_status node
  calls database/external API
  returns structured result

FastAPI:
  sends function result back to OpenAI

OpenAI Realtime:
  speaks the final answer to user
```

LangGraph placement:

```text
Inside openai_to_browser(), when OpenAI emits a function/tool call event.
```

Future event types to handle:

```text
response.function_call_arguments.delta
response.function_call_arguments.done
```

Typical future flow:

```text
1. OpenAI decides to call a tool.
2. Backend accumulates function call arguments.
3. Backend invokes LangGraph with function name + arguments.
4. LangGraph returns result.
5. Backend sends conversation.item.create with function result.
6. Backend sends response.create.
7. OpenAI continues speaking with tool result.
```

Why not make LangGraph run every audio chunk?

```text
Too slow.
Wrong abstraction.
Audio chunks are transport data, not business intent.
LangGraph should run only when there is a meaningful business action.
```

---

## 19. Database and Memory Later

Current project uses in-memory transcript buffers:

```python
user_transcript = ""
bot_transcript = ""
```

These reset after every response.

Future database layer should store:

```text
sessions
conversation_turns
tool_calls
errors/events maybe
```

Minimal schema:

```text
sessions
  id
  user_identifier
  created_at
  last_active
  metadata

conversation_turns
  id
  session_id
  role
  content
  created_at
```

Memory strategy:

```text
At start of WebSocket session:
  load previous turns for this session_id
  format them into history text
  inject them into system_prompt

During call:
  collect user transcript
  collect bot transcript

On response.done:
  save user turn
  save assistant turn
```

Why inject memory into system prompt?

```text
Realtime sessions are live sessions.
The simplest way to give past context is to add history into instructions.
```

Production upgrade:

```text
Short sessions:
  inject last 5-10 turns.

Long sessions:
  summarize old history.
  inject summary + recent turns.
```

---

## 20. Production Readiness Checklist

Before going near production, think about these:

```text
Security:
  Do not expose OpenAI API key.
  Add auth to WebSocket endpoint.
  Validate session_id/user identity.

Reliability:
  Handle OpenAI connection failure.
  Add retry/backoff where safe.
  Add circuit breaker for repeated upstream failure.
  Add ping/pong keepalive.

Observability:
  Structured logs.
  Session id in every log.
  Track event types.
  Track latency: speech stopped -> first audio delta.
  Track errors by source: browser/backend/OpenAI/tool.

Cost:
  Track session duration.
  Track token/audio usage if available.
  Limit max session length.
  Disconnect idle users.

Data:
  Store transcripts if business requires it.
  Be careful with PII.
  Add retention policy.

Scaling:
  One WebSocket connection consumes server resources.
  Horizontal scaling needs sticky sessions or external session coordination.
  PostgreSQL instead of SQLite for multiple users.

Deployment:
  Use HTTPS/WSS.
  Configure reverse proxy for WebSockets.
  Set timeouts correctly.
  Store secrets in environment/secret manager.
```

---

## 21. How to Explain This Project in a Demo

Short version:

> "This is a realtime voicebot backend built with FastAPI WebSockets and OpenAI Realtime API. The browser streams microphone PCM audio to my backend. My backend maintains a second WebSocket connection to OpenAI, forwards audio chunks, receives realtime audio and transcript events, and sends them back to the browser. I started by building an echo WebSocket, then a text-only OpenAI Realtime bridge, then extracted the OpenAI connection into `RealtimeBridge`, and finally built the audio bridge route. The next phase is adding LangGraph for tool execution and database-backed memory."

If asked why backend exists:

> "The browser should not talk directly to OpenAI because the API key and business logic belong on the backend. The backend also gives us a place to add auth, logging, memory, tools, and production controls."

If asked what was AI-generated:

> "The frontend is AI-generated as a demo client. The backend is what I focused on: the WebSocket route, OpenAI Realtime bridge, event forwarding, session config, and the planned LangGraph/database layers."

If asked what you are still learning:

> "I am new to production WebSocket systems, but I understand this project's event flow end to end. I built it incrementally: echo WebSocket, text bridge, realtime audio bridge, then planned tools and memory. My next focus is production hardening: auth, logging, reconnect behavior, and persistent memory."

That answer is honest and strong.

---

## 22. Debugging Method

When something breaks, do not guess. Walk the chain.

```text
1. Does FastAPI start?
   Test: GET /

2. Does browser load from the right URL?
   Use: http://127.0.0.1:8000/frontend/index.html

3. Does browser JS parse?
   Check browser console.

4. Does browser get microphone?
   Check permission and error message.

5. Does browser connect to WebSocket?
   Check server logs and browser debug panel.

6. Does backend connect to OpenAI?
   Check "Bridge connected to OpenAI" log.

7. Does backend receive audio bytes?
   Log byte lengths in browser_to_openai.

8. Does OpenAI detect speech_started/speech_stopped?
   Log all OpenAI event types.

9. Does OpenAI send response.audio.delta?
   If no, check session config and input audio format.

10. Does browser receive audio bytes?
    Check debug panel.

11. Does browser play audio?
    Check AudioContext and sample format.
```

Rule:

> Debug one boundary at a time.

Boundaries:

```text
Browser -> FastAPI
FastAPI -> OpenAI
OpenAI -> FastAPI
FastAPI -> Browser
Browser -> Speaker
```

---

## 23. What You Should Know Cold

Before joining the live project, be able to explain these without reading:

```text
What is a WebSocket?
Why WebSocket instead of REST?
What is the double WebSocket bridge?
What does RealtimeBridge do?
What does websocket.py do?
Why do we need asyncio.gather?
What is server_vad?
What is PCM16?
Why base64 for OpenAI but raw bytes for browser?
What is response.audio.delta?
What is response.done?
Where will LangGraph fit?
Where will database memory fit?
What are the current limitations?
How would you debug no audio response?
```

If you can answer those, you will not look lost.

---

## 24. Next Implementation Phases

### Phase A - Better logging

Add structured logs:

```text
session_id
event_type
direction
byte_length
timestamp
latency markers
```

Why:

```text
In production, print statements are not enough.
```

### Phase B - LangGraph tools

Add:

```text
app/services/tools.py
app/services/agent.py
```

Start with simple tools:

```text
get_company_info
check_ticket_status
create_support_ticket
```

Connect tool handling in `openai_to_browser()`.

### Phase C - Database

Add:

```text
app/db/models.py
app/db/database.py
app/services/memory.py
```

Use SQLite first, PostgreSQL later.

### Phase D - Memory

At connect:

```text
Load last turns.
Build history context.
Inject into prompt.
```

At response.done:

```text
Save user transcript.
Save bot transcript.
```

### Phase E - Production hardening

Add:

```text
Auth on WebSocket.
Rate limits.
Idle timeout.
Ping/pong keepalive.
OpenAI reconnect/backoff.
Error classification.
Deployment with HTTPS/WSS.
```

---

## 25. Final Mental Model

This project is not "just a chatbot".

It is a realtime streaming system.

The backend does five jobs:

```text
1. Accept a live browser WebSocket.
2. Maintain a live OpenAI WebSocket.
3. Translate audio between browser format and OpenAI format.
4. Route events to the right destination.
5. Provide the future hooks for tools, memory, logging, auth, and production behavior.
```

If you remember one sentence, remember this:

> The backend is a realtime bridge: browser audio in, OpenAI audio/events out, with business logic inserted in the middle.

