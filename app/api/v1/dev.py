"""
DEV / MILESTONE endpoints — not for production use.

Routes:
  /dev/echo                  — simple echo, sanity-checks WebSocket works at all
  /dev/chat/{session_id}     — text bridge milestone (Browser <-> FastAPI <-> OpenAI)
                               Proved the double-bridge concept before adding audio.
"""

import json
import asyncio
import websockets as ws_lib
from app.core.config import settings
from fastapi import APIRouter, WebSocket, WebSocketDisconnect


router = APIRouter(prefix="/dev", tags=["dev"])

OPENAI_URL = f"wss://api.openai.com/v1/realtime?model={settings.model}"
OPENAI_HEADERS = {
    "Authorization": f"Bearer {settings.openai_api_key}",
    "OpenAI-Beta": "realtime=v1",
}


# ── Echo endpoint ─────────────────────────────────────────────────────────────
@router.websocket("/echo")
async def websocket_echo(websocket: WebSocket):
    """Bare echo — verifies WebSocket works before any OpenAI involvement."""
    await websocket.accept()
    print("Echo client connected")
    try:
        while True:
            message = await websocket.receive_text()
            print(f"Echo received: {message}")
            await websocket.send_text(json.dumps({"echo": message}))
    except WebSocketDisconnect:
        print("Echo client disconnected")


# ── Text bridge milestone ─────────────────────────────────────────────────────
@router.websocket("/chat/{session_id}")
async def text_bridge(websocket: WebSocket, session_id: str):
    """
    Milestone: Browser <-> FastAPI <-> OpenAI (text only, no audio).
    Proved the double-bridge concept works before switching to RealtimeBridge + audio.
    """
    await websocket.accept()
    print(f"[{session_id}] Browser connected")

    openai_ws = await ws_lib.connect(OPENAI_URL, additional_headers=OPENAI_HEADERS)
    await openai_ws.recv()  # consume session.created (arrives automatically on connect)

    await openai_ws.send(json.dumps({
        "type": "session.update",
        "session": {
            "modalities": ["text"],
            "instructions": "You are a helpful customer support agent. Be concise.",
            "temperature": 0.7,
        }
    }))

    # ── Loop 1: Browser → OpenAI ──────────────────────────────────────────────
    async def browser_to_openai():
        try:
            while True:
                raw = await websocket.receive_text()
                msg = json.loads(raw)
                user_text = msg.get("text", "")

                if not user_text:
                    continue

                print(f"[{session_id}] User: {user_text}")

                await openai_ws.send(json.dumps({
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": user_text}]
                    }
                }))
                await openai_ws.send(json.dumps({"type": "response.create"}))

        except WebSocketDisconnect:
            print(f"[{session_id}] Browser disconnected")

    # ── Loop 2: OpenAI → Browser ──────────────────────────────────────────────
    async def openai_to_browser():
        try:
            async for raw in openai_ws:
                event = json.loads(raw)
                etype = event.get("type", "")

                if etype == "response.text.delta":
                    await websocket.send_text(json.dumps({
                        "type": "text_delta",
                        "text": event.get("delta", "")
                    }))
                elif etype == "response.done":
                    await websocket.send_text(json.dumps({"type": "response_done"}))
                elif etype == "error":
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": event.get("error", {}).get("message", "Unknown error")
                    }))
        except Exception as e:
            print(f"[{session_id}] OpenAI error: {e}")

    # ── Run both loops concurrently ───────────────────────────────────────────
    try:
        await asyncio.gather(
            browser_to_openai(),
            openai_to_browser(),
            return_exceptions=True  # if one dies, don't crash the other
        )
    finally:
        await openai_ws.close()  # always close — leaked connections cost money
        print(f"[{session_id}] Connection closed")
