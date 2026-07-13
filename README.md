# Meeting Translator — Thai → English (live)

Listens to a meeting through the microphone, transcribes Thai and translates it to
English using **local Whisper (faster-whisper)** — runs entirely on this machine, no
internet and no API key needed, no per-meeting cost. Shows live English captions in a
browser, and saves a timestamped transcript to `transcripts/`.

**The app picks its model automatically based on the hardware** (top of `app.py`):

| Machine | Model used | Speed per sentence | Keeps up with live speech? |
|---|---|---|---|
| NVIDIA GPU (e.g. GTX 1660 Ti) | `large-v3` (`MODEL_SIZE_GPU`) | ~0.3–0.5s | ✅ yes — best accuracy AND real-time |
| CPU only | `small` (`MODEL_SIZE_CPU`) | ~1.5s | ✅ yes, but lower accuracy |

Why not `large-v3` on CPU? Measured on an i5-1155G7 it takes **5.7s to translate 4s
of speech** — slower than people talk, so it falls further behind every sentence.
`medium` (~3.9s) only just keeps pace. Hence `small` as the CPU fallback. **An NVIDIA
GPU removes the trade-off entirely**, which is why the GPU laptop is the right home
for this.

Models download once to the local cache and are reused offline afterwards.

---

## Folder structure

```
meeting_translator/
├── app.py              # backend: mic capture + local Whisper + web server + transcript saving
├── requirements.txt    # Python dependencies
├── static/
│   └── index.html      # live caption web page
├── transcripts/        # saved meeting transcripts (.txt) appear here
└── README.md
```

---

## 1. Setup on Ubuntu / Linux (do this first)

```bash
# 1) System audio library that sounddevice needs
sudo apt-get update
sudo apt-get install -y libportaudio2 portaudio19-dev

# 2) Get into the project
cd "meeting_translator"

# 3) Create and activate a virtual environment
python3 -m venv venv
source venv/bin/activate

# 4) Install Python dependencies
pip install -r requirements.txt
```

No API key or `.env` is needed — everything runs locally. The first run downloads the
Whisper model once (a few hundred MB); after that it works fully offline.

## 2. Run

```bash
source venv/bin/activate          # if not already active
python app.py
```

Then open **http://localhost:8000** in a browser. Speak Thai, pause at the end of a
sentence, and the English caption appears a second or two later. Click **Download
transcript** any time. The transcript is also saved automatically to
`transcripts/meeting_YYYY-MM-DD_HH-MM-SS.txt` as the meeting goes (nothing is lost if
the app crashes).

Stop with **Ctrl+C**.

---

## 3. Troubleshooting — PortAudio / microphone errors

| Error | Fix |
|-------|-----|
| `OSError: PortAudio library not found` | `sudo apt-get install -y libportaudio2 portaudio19-dev` |
| `MIC ERROR: ... Invalid input device` / no audio | List devices: `python -c "import sounddevice as sd; print(sd.query_devices())"`. Set the right one at the top of `app.py` with `sd.default.device = <index>`. |
| Captions never appear, status stays "Listening" | Mic too quiet or wrong device. Lower `SILENCE_THRESHOLD` in `app.py` (e.g. `0.006`), or pick the correct input device as above. |
| Status shows text on silence / background noise | Raise `SILENCE_THRESHOLD` (e.g. `0.02`). |
| Captions appear slowly | CPU is busy — set `MODEL_SIZE = "small"` at the top of `app.py` for faster (slightly less accurate) results. |
| Permission denied for microphone | Ensure your user can access audio; on a fresh machine log out/in after install. Test with `arecord -d 3 test.wav && aplay test.wav`. |

Quick mic test outside the app:
```bash
arecord -l                       # list capture hardware
arecord -d 3 -f cd test.wav      # record 3 seconds
aplay test.wav                   # play it back
```

---

## 4. Windows (the laptop with the NVIDIA GPU)

This is the recommended machine — an NVIDIA GPU makes `large-v3` run in real time.

**Setup (once):**

1. Install Python 3 from [python.org](https://www.python.org/downloads/) —
   **tick "Add Python to PATH"** during the install.
2. Make sure the NVIDIA driver is reasonably recent
   ([nvidia.com/drivers](https://www.nvidia.com/Download/index.aspx)) — CUDA 12
   needs driver 525 or newer.
3. Copy this whole folder to the laptop.
4. Double-click **`install_windows.bat`**.

No PortAudio install is needed — on Windows `sounddevice` bundles it.

**Every meeting after that:** double-click **`Start Meeting Translator.bat`**.
It starts the app and opens the captions page by itself. Closing the black
window stops it.

The first start downloads the `large-v3` model (~3 GB, needs internet, once
only). Every meeting after that runs fully offline.

**Check the GPU is actually being used:** the black window prints one of these
on startup —

```
Model loaded: large-v3 on CUDA     <-- GPU. Fast (~0.3-0.5s per sentence).
Model loaded: small on CPU         <-- GPU NOT in use. Re-run install_windows.bat.
```

If the mic isn't found, list devices with
`venv\Scripts\python.exe -c "import sounddevice as sd; print(sd.query_devices())"`
and set `sd.default.device` at the top of `app.py`.

---

## 5. Preparing for a mini PC in the meeting room (later)

1. **Install once**: follow the Ubuntu setup on the mini PC. A modern mini PC
   (Intel N100 / i3 or better, 8 GB RAM) is plenty — the heavy work runs in
   OpenAI's cloud, not locally.
2. **Auto-start on boot** so nobody needs a terminal. Create a systemd service
   `/etc/systemd/system/meeting-translator.service`:
   ```ini
   [Unit]
   Description=Meeting Translator
   After=network-online.target sound.target

   [Service]
   User=YOUR_USER
   WorkingDirectory=/home/YOUR_USER/meeting_translator
   ExecStart=/home/YOUR_USER/meeting_translator/venv/bin/python app.py
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
   Then:
   ```bash
   sudo systemctl enable --now meeting-translator
   ```
3. **Display**: plug the mini PC into the room's TV/monitor and open a browser to
   `http://localhost:8000` in full-screen (kiosk) mode. To auto-open in kiosk:
   `chromium-browser --kiosk http://localhost:8000`.
4. **Show on other devices** in the room: change `HOST = "127.0.0.1"` to
   `HOST = "0.0.0.0"` in `app.py`, then anyone on the same Wi-Fi can open
   `http://<mini-pc-ip>:8000`.
5. **Network**: the app needs internet (it calls the OpenAI API). Wired Ethernet is
   more reliable than Wi-Fi for a meeting room.

---

## 6. Microphone hardware suggestions

Audio quality is the single biggest factor in accuracy — a good mic matters more than
a faster PC here.

- **Best for a meeting table**: a USB **conference speakerphone / boundary mic** with
  360° pickup and echo cancellation, e.g. Jabra Speak series, Anker PowerConf, or
  eMeet. These are designed for exactly this and plug in as a USB audio device.
- **Small room / one speaker**: any decent **USB cardioid microphone** placed near the
  speakers.
- **Larger room**: a USB mic array with beamforming, or multiple mics via a small USB
  audio interface.
- **Avoid** the mini PC's built-in mic (if any) and cheap laptop mics — distance and
  room echo hurt accuracy a lot.

Tip: put the mic in the middle of the table, away from projector/AC fan noise.

---

## Two versions in this folder

| File | Approach | Feel | When to use |
|------|----------|------|-------------|
| `app.py` | **Option A** — one sentence at a time after you pause | ~1–3 s per sentence, clean | Default. Simple, reliable, cheap. |
| `app_realtime.py` | **Option B** — OpenAI Realtime API, streams audio continuously | Live word-by-word Thai; English appears fast on each pause | When per-sentence delay feels too slow |

### Run Option A (recommended first)
```bash
source venv/bin/activate
python app.py
```

### Run Option B (Realtime)
```bash
source venv/bin/activate
python app_realtime.py
```
Both serve the same page at **http://localhost:8000** (run only one at a time).

**How Option B works:** audio streams continuously to OpenAI over a WebSocket, so Thai
transcription comes back *as you speak* (shown live in a yellow line). OpenAI's
server-side voice detection marks the end of each sentence; that finished Thai is then
translated to English with `gpt-4o-mini` and shown as a green line. Because the
transcription is already done by the time you pause, the English appears faster than in
Option A.

**Notes on Option B:**
- It captures audio at 24 kHz (what the Realtime API expects) — no change needed by you.
- Realtime API event names occasionally change. `app_realtime.py` has `DEBUG = True`,
  which prints any unrecognised event type to the console. If live text doesn't appear,
  check the console and adjust the two event-name checks in `receiver()`.
- Realtime usage is billed per minute of audio streamed, so it can cost more than
  Option A for long meetings — worth watching for an all-day meeting room.

Recommendation: **ship Option A first**; switch to Option B only if you need truly live
captions.
# thai-meeting-translator
