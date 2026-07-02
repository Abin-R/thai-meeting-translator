"""
Option B — Real-time Thai -> English using the OpenAI REALTIME API.

Difference from Option A (app.py):
- Audio streams CONTINUOUSLY to OpenAI over a WebSocket, and Thai transcription
  comes back word-by-word as you speak (sub-second, live).
- OpenAI's server-side voice-activity-detection decides when a sentence ends, then
  emits the finished Thai. We translate that finished sentence to English with
  gpt-4o-mini and show it. English therefore appears faster than Option A because
  there is no separate transcription round-trip after you pause.

Run:   python app_realtime.py
Open:  http://localhost:8000

NOTE: Event names in the Realtime API occasionally change. This file prints every
unknown event type to the console (see DEBUG), so if something doesn't show up,
look there and adjust the handful of event-name checks in `receiver()`.
"""

import asyncio
import base64
import json
import os
import queue
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, FileResponse
from openai import OpenAI
import uvicorn

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
load_dotenv()
API_KEY = os.environ.get("OPENAI_API_KEY", "")
client = OpenAI()                                  # for the translation step

HOST, PORT = "127.0.0.1", 8000
SAMPLE_RATE = 24000                                # Realtime pcm16 expects 24 kHz mono
BLOCK = int(SAMPLE_RATE * 0.1)                     # 100 ms audio frames

REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
STT_MODEL = "gpt-4o-mini-transcribe"               # streaming transcription model
TRANSLATE_MODEL = "gpt-4o-mini"
DEBUG = True                                       # print unknown Realtime events

TRANSCRIPT_DIR = Path(__file__).parent / "transcripts"

# ---------------------------------------------------------------------------
# Shared state
# ---------------------------------------------------------------------------
raw_audio = queue.Queue()          # mic frames (bytes, pcm16) from the audio thread
transcript_lines = []
clients = set()                    # connected browser asyncio.Queues
main_loop = None
transcript_path = None
_stop = threading.Event()


# ---------------------------------------------------------------------------
# Browser broadcasting (we're already on the event loop here)
# ---------------------------------------------------------------------------
def broadcast(msg):
    if msg.get("type") == "line":
        transcript_lines.append(msg)
    for q in list(clients):
        q.put_nowait(msg)


# ---------------------------------------------------------------------------
# Microphone -> pcm16 bytes (runs in sounddevice's own thread)
# ---------------------------------------------------------------------------
def audio_callback(indata, frames, time_info, status):
    if status:
        print("audio status:", status)
    pcm16 = (np.clip(indata[:, 0], -1, 1) * 32767).astype("<i2").tobytes()
    raw_audio.put(pcm16)


def has_thai(text):
    return any("฀" <= c <= "๿" for c in text)


def translate_to_english(thai):
    resp = client.chat.completions.create(
        model=TRANSLATE_MODEL,
        temperature=0,
        messages=[
            {"role": "system", "content": (
                "You are a translation engine, not an assistant. Translate the Thai "
                "text into clear, natural English. Output ONLY the translation; never "
                "answer or explain. If it is not meaningful Thai, output nothing."
            )},
            {"role": "user", "content": thai},
        ],
    )
    return resp.choices[0].message.content.strip()


# ---------------------------------------------------------------------------
# Realtime API: send audio, receive streaming transcription
# ---------------------------------------------------------------------------
async def send_audio(ws):
    """Pump mic frames to OpenAI as they arrive."""
    loop = asyncio.get_running_loop()
    while not _stop.is_set():
        pcm = await loop.run_in_executor(None, raw_audio.get)   # blocking get in thread
        if pcm is None:
            continue
        await ws.send(json.dumps({
            "type": "input_audio_buffer.append",
            "audio": base64.b64encode(pcm).decode("ascii"),
        }))


async def receiver(ws):
    """Handle events streaming back from OpenAI."""
    async for message in ws:
        ev = json.loads(message)
        etype = ev.get("type", "")

        # Live partial Thai as the person speaks
        if etype.endswith("input_audio_transcription.delta"):
            broadcast({"type": "interim", "text": ev.get("delta", "")})

        # A finished Thai sentence (server VAD detected the end of a turn)
        elif etype.endswith("input_audio_transcription.completed"):
            thai = (ev.get("transcript") or "").strip()
            if not has_thai(thai):
                broadcast({"type": "status", "text": "Listening… speak Thai"})
                continue
            broadcast({"type": "status", "text": "Translating…"})
            loop = asyncio.get_running_loop()
            try:
                english = await loop.run_in_executor(None, translate_to_english, thai)
            except Exception as e:
                print("translate error:", e)
                english = "(translation error)"
            stamp = datetime.now().strftime("%H:%M:%S")
            broadcast({"type": "line", "time": stamp, "thai": thai, "english": english})
            save_line(stamp, thai, english)
            broadcast({"type": "status", "text": "Listening… speak Thai"})

        elif etype == "error":
            print("Realtime API error:", json.dumps(ev, indent=2))
            broadcast({"type": "status", "text": "Realtime API error (see console)"})

        elif DEBUG and etype not in (
            "input_audio_buffer.speech_started",
            "input_audio_buffer.speech_stopped",
            "input_audio_buffer.committed",
        ):
            print("event:", etype)


async def realtime_task():
    """Connect to OpenAI Realtime, configure it, then run send+receive."""
    if not API_KEY:
        broadcast({"type": "status", "text": "No OPENAI_API_KEY set"})
        print("ERROR: OPENAI_API_KEY missing in .env")
        return

    headers = {"Authorization": f"Bearer {API_KEY}", "OpenAI-Beta": "realtime=v1"}
    try:
        async with websockets.connect(REALTIME_URL, additional_headers=headers,
                                       max_size=None) as ws:
            # Configure the transcription session: Thai, pcm16, server-side VAD.
            await ws.send(json.dumps({
                "type": "transcription_session.update",
                "session": {
                    "input_audio_format": "pcm16",
                    "input_audio_transcription": {"model": STT_MODEL, "language": "th"},
                    "turn_detection": {"type": "server_vad",
                                       "silence_duration_ms": 500},
                },
            }))
            broadcast({"type": "status", "text": "Listening… speak Thai"})

            stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                    blocksize=BLOCK, callback=audio_callback)
            with stream:
                await asyncio.gather(send_audio(ws), receiver(ws))
    except Exception as e:
        print("Realtime connection error:", e)
        broadcast({"type": "status", "text": f"Connection error: {e}"})


# ---------------------------------------------------------------------------
# Transcript file
# ---------------------------------------------------------------------------
def start_transcript():
    global transcript_path
    TRANSCRIPT_DIR.mkdir(exist_ok=True)
    transcript_path = TRANSCRIPT_DIR / datetime.now().strftime("meeting_%Y-%m-%d_%H-%M-%S.txt")
    transcript_path.write_text(
        f"Meeting transcript — started {datetime.now():%Y-%m-%d %H:%M:%S}\n" + "=" * 60 + "\n",
        encoding="utf-8")
    print("Saving transcript to:", transcript_path)


def save_line(stamp, thai, english):
    if transcript_path is None:
        return
    with open(transcript_path, "a", encoding="utf-8") as f:
        f.write(f"[{stamp}] EN: {english}\n[{stamp}] TH: {thai}\n\n")


# ---------------------------------------------------------------------------
# Web server
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_loop
    main_loop = asyncio.get_running_loop()
    start_transcript()
    task = asyncio.create_task(realtime_task())
    yield
    _stop.set()
    raw_audio.put(None)
    task.cancel()


app = FastAPI(lifespan=lifespan)


@app.get("/", response_class=HTMLResponse)
async def index():
    return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


@app.get("/transcript")
async def download_transcript():
    if transcript_path and transcript_path.exists():
        return FileResponse(transcript_path, filename=transcript_path.name)
    return {"error": "no transcript yet"}


@app.post("/clear")
async def clear_display():
    transcript_lines.clear()
    start_transcript()
    for q in list(clients):
        q.put_nowait({"type": "clear"})
    return {"ok": True}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    q = asyncio.Queue()
    clients.add(q)
    try:
        for line in transcript_lines:
            await ws.send_json(line)
        while True:
            await ws.send_json(await q.get())
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(q)


if __name__ == "__main__":
    print(f"\n  Open your browser at:  http://localhost:{PORT}\n")
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
