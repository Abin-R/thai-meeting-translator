#!/bin/bash
# One-time setup for the Meeting Translator on a new machine (macOS or Linux).
# Run this once after cloning/downloading the repo:  ./install.sh
# It installs the audio library, creates the Python environment, asks for your
# OpenAI key, and puts a double-click launcher on the Desktop.
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
OS="$(uname -s)"
echo "Setting up Meeting Translator in: $DIR"
echo

# 1) System audio library (PortAudio) that sounddevice needs, + Python 3.
if [ "$OS" = "Darwin" ]; then
    if ! command -v brew >/dev/null 2>&1; then
        echo "Homebrew is required. Install it from https://brew.sh, then re-run ./install.sh"
        exit 1
    fi
    brew list portaudio >/dev/null 2>&1 || brew install portaudio
    command -v python3 >/dev/null 2>&1 || brew install python
    PYBIN="$(command -v python3)"
else
    sudo apt-get update
    sudo apt-get install -y libportaudio2 portaudio19-dev python3-venv
    PYBIN="$(command -v python3)"
fi

# 2) Virtual environment + Python dependencies.
echo
echo "Creating Python environment..."
"$PYBIN" -m venv venv
./venv/bin/pip install --upgrade pip >/dev/null
./venv/bin/pip install -r requirements.txt

# 3) OpenAI API key.
if [ ! -f .env ]; then
    echo
    read -rp "Paste your OpenAI API key (starts with sk-): " KEY
    printf 'OPENAI_API_KEY=%s\n' "$KEY" > .env
    echo "Saved key to .env"
else
    echo ".env already exists — leaving your existing key in place."
fi

# 4) Double-click launcher.
chmod +x launch.sh
if [ "$OS" = "Darwin" ]; then
    LAUNCHER="$HOME/Desktop/Meeting Translator.command"
    printf '#!/bin/bash\nbash "%s/launch.sh"\n' "$DIR" > "$LAUNCHER"
    chmod +x "$LAUNCHER"
    echo
    echo "Created Desktop launcher: $LAUNCHER"
    echo "The FIRST time you run it, macOS will ask to allow microphone access — click OK."
else
    APPS="$HOME/.local/share/applications"; mkdir -p "$APPS"
    DESK="$APPS/meeting-translator.desktop"
    cat > "$DESK" <<EOF
[Desktop Entry]
Type=Application
Name=Rolling Pinn — Meeting Translator
Comment=Live Thai to English meeting captions
Exec=bash "$DIR/launch.sh"
Icon=audio-input-microphone
Terminal=true
Categories=Utility;
EOF
    chmod +x "$DESK"
    cp "$DESK" "$HOME/Desktop/meeting-translator.desktop" 2>/dev/null || true
    command -v update-desktop-database >/dev/null && update-desktop-database "$APPS" || true
    command -v gio >/dev/null && gio set "$HOME/Desktop/meeting-translator.desktop" metadata::trusted true 2>/dev/null || true
    echo "Created app-menu + Desktop launcher."
fi

echo
echo "Done! Double-click the launcher to start. A browser opens at http://localhost:8000"
