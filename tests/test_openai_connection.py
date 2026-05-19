import asyncio
import json
import websockets
from app.core.config import settings

# connection setup for the OpenAI Realtime API
URL = f"wss://api.openai.com/v1/realtime?model={settings.model}"


async def run_manual_test():
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "OpenAI-Beta": "realtime=v1",
    }

    # opens persistent bi-directional channel
    async with websockets.connect(URL, additional_headers=headers) as ws:
        print("Connected!!!")
        # ── 1. session.created arrives automatically on connect ──

        event = json.loads(await ws.recv())
        print(f"Event: {event['type']}")  # Session.created

        # ── 2. Configure a session ──
        # you must send a session.update before any message
        # Think of it as "setting up the phone call" before you can talk

        await ws.send(json.dumps({
            "type": "session.update",
            "session": {
                "modalities": ["text"],
                "instructions": "Be very concise",
                "temperature": 0.7,
            }
        }))

        event = json.loads(await ws.recv())
        print(f"Event: {event['type']}")  # session.updated arrives after session.update

        # ── 3. Send a user message ──
        await ws.send(json.dumps({
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{
                    "type": "input_text",
                    "text": "what is the capital of india?"
                }]
            }
        }))

        # ── 4. Ask OPENAI to generate response ──
        # without this , openai waits. You control when the bot responds.
        await ws.send(json.dumps({
            "type": "response.create"
        }))

        # ── 5. Collect streaming event until response.done ──
        full_text = ""
        while True:
            event = json.loads(await ws.recv())
            etype = event['type']

            if etype == "response.text.delta": # partial tokens streaming like chat gpt
                full_text += event.get("delta", "")

            elif etype == "response.done": # response completed , exit loop
                print(f"\n Full response: {full_text}")
                break

            elif etype == "error":
                print(f"Error: {event}")
                break


if __name__ == "__main__":
    asyncio.run(run_manual_test())
