"""
Real-time Thai -> English meeting transcription & translation.

LOCAL edition: runs entirely on this machine with faster-whisper.
- No internet, no OpenAI API key, no per-meeting cost.
- Captures the microphone with sounddevice.
- Splits speech into natural sentences (waits for you to pause).
- Each sentence gets ONE Whisper pass that translates the Thai audio to English.
- Streams the English to a live web page.
- Appends every line to a timestamped transcript file under transcripts/.

Uses the NVIDIA GPU automatically when one is present (big speed-up), and
falls back to the CPU otherwise.

Run:   python app.py
Open:  http://localhost:8000
"""

import asyncio
import os
import queue
import re
import sys
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path


def _enable_cuda_dlls():
    """Windows: let CTranslate2 find the pip-installed cuBLAS/cuDNN DLLs.

    On Windows these ship inside the `nvidia-*` pip packages but are not on
    PATH, so CUDA silently fails to load. Must run BEFORE faster_whisper
    is imported. Harmless no-op on Linux/macOS.
    """
    if sys.platform != "win32":
        return
    try:
        import site
        roots = list(site.getsitepackages()) + [site.getusersitepackages()]
        for root in roots:
            nvidia = os.path.join(root, "nvidia")
            if not os.path.isdir(nvidia):
                continue
            for dirpath, _dirs, _files in os.walk(nvidia):
                if os.path.basename(dirpath) == "bin":
                    try:
                        os.add_dll_directory(dirpath)
                    except OSError:
                        pass
    except Exception as e:                     # never block startup over this
        print("CUDA DLL setup skipped:", e)


_enable_cuda_dlls()

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, FileResponse
import uvicorn

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
SAMPLE_RATE = 16000
HOST = "127.0.0.1"
PORT = 8000

# Which Whisper model to use. The right choice depends entirely on the hardware,
# so we pick automatically at startup (see load_model below).
#
# On an NVIDIA GPU, "large-v3" is both the most accurate AND fast enough to keep
# up with live speech (~0.3-0.5s per sentence).
#
# On CPU it is far too slow to keep up — measured on an i5-1155G7, large-v3 needs
# ~5.7s to translate 4s of speech, so it falls further behind every sentence.
# "small" (~1.5s) comfortably keeps pace, so that is the CPU fallback.
MODEL_SIZE_GPU = "large-v3"     # used when an NVIDIA GPU is available
MODEL_SIZE_CPU = "small"        # used on CPU-only machines ("medium" = slower but better)

CPU_THREADS = 4                 # measured: 8 threads was SLOWER than 4 (hyperthread contention)

# --- speech segmentation (when is a "sentence" finished?) ---
BLOCK_SECONDS = 0.2                        # mic callback granularity
SILENCE_THRESHOLD = 0.01                   # RMS below this = silence
SILENCE_HOLD = 0.9                         # seconds of silence that ends a sentence
                                           # (higher = fewer mid-sentence cut-offs)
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


# Whisper invents these on silence/noise — drop them outright (lowercased).
HALLUCINATION_BLOCKLIST = {
    "thank you", "thank you.", "thanks for watching", "thanks for watching!",
    "thank you for watching", "thank you for watching.", "please subscribe",
    "please subscribe to my channel.", "subscribe", "bye", "bye.", "you",
    "okay", "ok", ".", "..", "...", "บ๊ายบาย", "ขอบคุณค่ะ", "ขอบคุณครับ",
}


def collapse_repeats(text):
    """Remove looped words/sentences that Whisper sometimes emits."""
    text = re.sub(r"\b(\w+)( \1\b)+", r"\1", text, flags=re.IGNORECASE)
    parts = re.split(r"(?<=[.!?])\s+", text)
    out = []
    for p in parts:
        key = p.strip().lower()
        if key and (not out or out[-1].strip().lower() != key):
            out.append(p.strip())
    return " ".join(out).strip()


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
# Thread 2: run each sentence through local Whisper
# ---------------------------------------------------------------------------
_model = None                              # loaded once at startup


def load_model():
    """Load the best model this machine can actually keep up with.

    Tries the NVIDIA GPU first (large-v3, real-time). If there is no GPU — or the
    CUDA libraries are missing — falls back to a CPU-sized model rather than
    crashing, so the app always starts.

    Returns (model, description) for logging.
    """
    attempts = [
        ("cuda", "float16", MODEL_SIZE_GPU),
        ("cpu", "int8", MODEL_SIZE_CPU),
    ]
    last_error = None
    for device, compute_type, size in attempts:
        try:
            print(f"Trying {size} on {device} ({compute_type})…")
            model = WhisperModel(
                size, device=device, compute_type=compute_type, cpu_threads=CPU_THREADS
            )
            return model, f"{size} on {device.upper()}"
        except Exception as e:
            last_error = e
            if device == "cuda":
                print("No usable NVIDIA GPU — falling back to CPU.")
                print(f"   (reason: {e})")
    raise RuntimeError(f"Could not load any Whisper model: {last_error}")


def whisper_loop():
    global _model
    broadcast({"type": "status", "text": "Loading Whisper…"})
    print("(First run downloads the model from Hugging Face — no progress bar,")
    print(" it is NOT frozen. Later runs load from cache.)")
    _model, desc = load_model()
    print(f"Model loaded: {desc}. Listening for Thai speech…\n")
    if desc.endswith("CPU"):
        print("NOTE: running on CPU. For real-time large-v3, use a machine with an NVIDIA GPU.")
    broadcast({"type": "status", "text": "Listening… speak Thai"})

    while not _stop.is_set():
        try:
            audio = utterance_queue.get(timeout=0.5)
        except queue.Empty:
            continue

        broadcast({"type": "status", "text": "Translating…"})
        try:
            audio = np.squeeze(audio)
            # English-only: one Whisper pass translates the Thai audio straight
            # to English. (No separate Thai pass — that's what made it ~2x slower.)
            english = run_whisper(audio, task="translate")
        except Exception as e:
            print("Whisper error:", e)
            broadcast({"type": "status", "text": f"Whisper error: {e}"})
            continue

        # Empty means it was silence/noise (blocklist filtered it) — skip it.
        if not english:
            broadcast({"type": "status", "text": "Listening… speak Thai"})
            continue

        stamp = datetime.now().strftime("%H:%M:%S")
        broadcast({"type": "line", "time": stamp, "thai": "", "english": english})
        save_line(stamp, "", english)
        broadcast({"type": "status", "text": "Listening… speak Thai"})


def run_whisper(audio, *, task):
    """One Whisper pass over Thai audio.

    task="transcribe" -> Thai text; task="translate" -> English text.
    Shares the hallucination filtering used by the older local prototype.
    """
    segments, _ = _model.transcribe(
        audio,
        language="th",
        task=task,
        beam_size=1,                         # greedy: much faster on CPU, tiny quality cost
        vad_filter=False,                    # our RMS mic-gate already removed silence;
                                             # a second VAD here was eating quiet words
        condition_on_previous_text=False,
        no_speech_threshold=0.6,
        compression_ratio_threshold=2.4,
        repetition_penalty=1.3,
        no_repeat_ngram_size=3,
        temperature=0,
    )
    out = []
    for s in segments:
        t = s.text.strip()
        # Keep every real segment now — only drop known silence/noise hallucinations.
        if not t or t.lower() in HALLUCINATION_BLOCKLIST:
            continue
        out.append(t)
    return collapse_repeats(" ".join(out).strip())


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
        if thai:                             # only in Thai+English mode
            f.write(f"[{stamp}] TH: {thai}\n")
        f.write("\n")


# ---------------------------------------------------------------------------
# Web server
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_loop
    main_loop = asyncio.get_running_loop()
    start_transcript()
    threading.Thread(target=capture_loop, daemon=True).start()
    threading.Thread(target=whisper_loop, daemon=True).start()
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
