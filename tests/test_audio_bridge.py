"""
Simulates the browser sending audio to our FastAPI server.
This is NOT a pytest test — run it directly while the server is running.

What it does:
  1. Connects to /ws/voice/{session_id} as if it were a browser
  2. Reads a WAV file and streams it in 200ms chunks (mimics a real microphone)
  3. Sends a "commit" message after audio ends (bypasses VAD — see note below)
  4. Listens for events back: audio chunks, transcripts, response_done

WHY we need the commit message:
  server_vad auto-detects silence in a LIVE mic stream and triggers the response.
  But a WAV file ends abruptly with no silence — VAD never fires.
  So we manually send {"type": "commit"} which tells the server to call
  bridge.commit_audio() → input_audio_buffer.commit + response.create on OpenAI.
  In production with a real mic this is not needed.

Prepare the test audio file (run once from project root):
  ffmpeg -i your_recording.wav -ar 24000 -ac 1 tests/test_audio.wav
  Requirements: 24kHz, mono, 16-bit PCM WAV
"""

import asyncio
import json
import wave
import websockets


async def run_manual_test():
    async with websockets.connect("ws://localhost:8000/ws/voice/audio-test-001") as ws:
        print("✅ Connected to server")

        with wave.open("tests/test_audio.wav", "rb") as wf:
            # Validate the file format matches what OpenAI expects
            assert wf.getframerate() == 24000, f"Need 24kHz, got {wf.getframerate()}"
            assert wf.getnchannels() == 1, "Need mono audio"

            chunk = 4800  # 4800 samples = 200ms at 24kHz (24000 samples/sec * 0.2sec)
            while frames := wf.readframes(chunk):
                # wave.readframes() returns raw PCM bytes (no WAV header) — exactly what OpenAI wants
                await ws.send(frames)
                await asyncio.sleep(0.2)  # pace the chunks to simulate real-time mic input

        # VAD won't auto-trigger on a file (stream ends with no silence).
        # Manually tell the server to commit the buffer and generate a response.
        print("📤 Audio sent — committing buffer...")
        await ws.send(json.dumps({"type": "commit"}))

        print("👂 Listening for response events...")

        # Listen for up to 60 events (2s timeout each = 120s max wait)
        for _ in range(60):
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=2.0)

                if isinstance(msg, bytes):
                    # Raw PCM16 audio chunk from the bot's voice response
                    print(f"  🔊 Audio chunk: {len(msg)} bytes")
                else:
                    # JSON control event (transcript, done, error, VAD signals)
                    e = json.loads(msg)
                    print(f"  📨 Event: {e.get('type')}  {e.get('text', '')}")
                    if e.get("type") == "response_done":
                        print("✅ Done!")
                        break

            except asyncio.TimeoutError:
                print("⏱️ Timeout — no more events")
                break


if __name__ == "__main__":
    asyncio.run(run_manual_test())
