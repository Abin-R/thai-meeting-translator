"""
Real-time Thai -> English meeting transcription & translation.

Option A (this file): the SIMPLE, RELIABLE prototype.
- Captures the microphone with sounddevice.
- Splits speech into natural sentences (waits for you to pause).
- Sends each sentence to the OpenAI API: transcribe Thai, then translate to English.
- Streams the English (and the Thai original) to a live web page.
- Appends every line to a timestamped transcript file under transcripts/.

Run:   python app.py
Open:  http://localhost:8000
"""

import asyncio
import io
import queue
import threading
import wave
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, FileResponse
from openai import OpenAI
import uvicorn

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
load_dotenv()                              # reads OPENAI_API_KEY from .env
client = OpenAI()                          # uses OPENAI_API_KEY from environment

SAMPLE_RATE = 16000
HOST = "127.0.0.1"
PORT = 8000

TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"  # faster speech-to-text (Thai)
TRANSLATE_MODEL = "gpt-4o-mini"              # translation Thai -> English

# --- speech segmentation (when is a "sentence" finished?) ---
BLOCK_SECONDS = 0.2                        # mic callback granularity
SILENCE_THRESHOLD = 0.01                   # RMS below this = silence
SILENCE_HOLD = 0.5                         # seconds of silence that ends a sentence
MIN_UTT_SECONDS = 0.6                      # ignore blips shorter than this
MAX_UTT_SECONDS = 25                       # force-cut very long monologues

TRANSCRIPT_DIR = Path(__file__).parent / "transcripts"

# ---------------------------------------------------------------------------
# Shared state
# ---------------------------------------------------------------------------
audio_queue = queue.Queue()                # raw mic blocks
utterance_queue = queue.Queue()            # finished sentences -> OpenAI worker
transcript_lines = []                      # everything said this meeting (history)
clients = set()                            # connected browser message queues
main_loop = None                           # asyncio loop (set at startup)
_stop = threading.Event()
transcript_path = None                     # this meeting's .txt file


# ---------------------------------------------------------------------------
# Broadcasting: worker threads -> browsers (thread-safe bridge)
# ---------------------------------------------------------------------------
def broadcast(msg):
    transcript_lines.append(msg) if msg.get("type") == "line" else None
    if main_loop is not None:
        main_loop.call_soon_threadsafe(_fanout, msg)


def _fanout(msg):
    for q in list(clients):
        q.put_nowait(msg)


# ---------------------------------------------------------------------------
# Audio helpers
# ---------------------------------------------------------------------------
def audio_callback(indata, frames, time_info, status):
    if status:
        print("audio status:", status)
    audio_queue.put(indata.copy())


def wav_bytes(audio_float32):
    """Pack a float32 mono buffer into an in-memory 16-bit WAV for the API."""
    pcm = (np.clip(np.squeeze(audio_float32), -1, 1) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Thread 1: capture mic, cut it into sentences on silence
# ---------------------------------------------------------------------------
def capture_loop():
    try:
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="float32",
            blocksize=int(SAMPLE_RATE * BLOCK_SECONDS), callback=audio_callback,
        )
    except Exception as e:
        broadcast({"type": "status", "text": f"MIC ERROR: {e}"})
        print("Microphone error:", e)
        return

    buffer, had_speech, silence_run = [], False, 0.0

    def secs():
        return sum(len(x) for x in buffer) / SAMPLE_RATE

    def flush():
        nonlocal buffer, had_speech, silence_run
        if secs() >= MIN_UTT_SECONDS:
            utterance_queue.put(np.concatenate(buffer, axis=0))
        buffer, had_speech, silence_run = [], False, 0.0

    with stream:
        broadcast({"type": "status", "text": "Listening… speak Thai"})
        while not _stop.is_set():
            try:
                data = audio_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            rms = float(np.sqrt(np.mean(np.square(data))))
            if rms > SILENCE_THRESHOLD:
                had_speech, silence_run = True, 0.0
                buffer.append(data)
            elif had_speech:
                buffer.append(data)
                silence_run += len(data) / SAMPLE_RATE

            if had_speech and (silence_run >= SILENCE_HOLD or secs() >= MAX_UTT_SECONDS):
                flush()


# ---------------------------------------------------------------------------
# Thread 2: send each sentence to OpenAI (transcribe Thai -> translate English)
# ---------------------------------------------------------------------------
def openai_loop():
    while not _stop.is_set():
        try:
            audio = utterance_queue.get(timeout=0.5)
        except queue.Empty:
            continue

        broadcast({"type": "status", "text": "Translating…"})
        try:
            thai = transcribe_thai(audio)
            # Only translate real Thai. This drops silence/noise hallucinations
            # like ".", "Hi.", "Sure." that otherwise make the model chatbot.
            if not has_thai(thai):
                broadcast({"type": "status", "text": "Listening… speak Thai"})
                continue
            english = translate_to_english(thai)
        except Exception as e:
            print("OpenAI error:", e)
            broadcast({"type": "status", "text": f"API error: {e}"})
            continue

        stamp = datetime.now().strftime("%H:%M:%S")
        broadcast({"type": "line", "time": stamp, "thai": thai, "english": english})
        save_line(stamp, thai, english)
        broadcast({"type": "status", "text": "Listening… speak Thai"})


def has_thai(text):
    """True if the text contains at least one Thai character."""
    return any("฀" <= c <= "๿" for c in text)


def transcribe_thai(audio):
    resp = client.audio.transcriptions.create(
        model=TRANSCRIBE_MODEL,
        file=("utterance.wav", wav_bytes(audio)),
        language="th",
    )
    return resp.text.strip()


def translate_to_english(thai):
    resp = client.chat.completions.create(
        model=TRANSLATE_MODEL,
        temperature=0,
        messages=[
            {"role": "system", "content": (
                "You are a translation engine, not an assistant. Translate the Thai "
                "text the user sends into clear, natural English. Output ONLY the "
                "English translation — never answer, explain, or ask questions. If "
                "the text is empty or not meaningful Thai, output nothing at all."
            )},
            {"role": "user", "content": thai},
        ],
    )
    return resp.choices[0].message.content.strip()


# ---------------------------------------------------------------------------
# Transcript file
# ---------------------------------------------------------------------------
def start_transcript():
    global transcript_path
    TRANSCRIPT_DIR.mkdir(exist_ok=True)
    name = datetime.now().strftime("meeting_%Y-%m-%d_%H-%M-%S.txt")
    transcript_path = TRANSCRIPT_DIR / name
    header = f"Meeting transcript — started {datetime.now():%Y-%m-%d %H:%M:%S}\n" + "=" * 60 + "\n"
    transcript_path.write_text(header, encoding="utf-8")
    print("Saving transcript to:", transcript_path)


def save_line(stamp, thai, english):
    if transcript_path is None:
        return
    with open(transcript_path, "a", encoding="utf-8") as f:
        f.write(f"[{stamp}] EN: {english}\n")
        f.write(f"[{stamp}] TH: {thai}\n\n")


# ---------------------------------------------------------------------------
# Web server
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_loop
    main_loop = asyncio.get_running_loop()
    start_transcript()
    threading.Thread(target=capture_loop, daemon=True).start()
    threading.Thread(target=openai_loop, daemon=True).start()
    yield
    _stop.set()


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
    """Wipe the on-screen history and start a fresh transcript file."""
    transcript_lines.clear()
    start_transcript()
    _fanout({"type": "clear"})
    return {"ok": True}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    q = asyncio.Queue()
    clients.add(q)
    try:
        for line in transcript_lines:            # send history to late joiners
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
