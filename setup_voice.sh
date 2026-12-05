#!/bin/bash
# WavesAI Voice Mode Setup
# ========================
# IMPORTANT: WavesAI does NOT use OpenVoiceOS packages.
# The "OVOS" name is inherited from early development — the actual
# voice pipeline is entirely custom using these libraries:
#   sounddevice   → microphone capture
#   onnxruntime   → runs Silero VAD (silence detection)
#   faster-whisper → wake word detection + speech-to-text
#   piper-tts     → text-to-speech
#   ffmpeg        → audio routing to PulseAudio/PipeWire
#
# Do NOT install ovos-dinkum-listener, ovos-tts-plugin-piper, etc.
# None of them are imported anywhere in the code.

set -e

WAVESAI_DIR="$HOME/.wavesai"
MODELS_DIR="$WAVESAI_DIR/models"
MODELS_TTS="$MODELS_DIR/tts"
MODELS_VAD="$MODELS_DIR/vad"

echo ""
echo "╔══════════════════════════════════════════╗"
echo "║     WavesAI Voice Mode Setup             ║"
echo "╚══════════════════════════════════════════╝"
echo ""

# ── Step 1: Create directories ────────────────────────────────────────────
echo "[1/4] Creating directories..."
mkdir -p "$MODELS_TTS" "$MODELS_VAD" "$WAVESAI_DIR/config/logs"
echo "  ✅ Directories ready"

# ── Step 2: Download Silero VAD model ─────────────────────────────────────
# ovos_voice.py loads this ONNX file directly via onnxruntime.
# No git clone needed — just the model file.
echo ""
echo "[2/4] Downloading Silero VAD model..."
SILERO_ONNX="$MODELS_VAD/silero_vad.onnx"
if [ -f "$SILERO_ONNX" ]; then
    echo "  ✅ Already downloaded: $SILERO_ONNX"
else
    wget -q --show-progress \
        "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx" \
        -O "$SILERO_ONNX"
    echo "  ✅ Silero VAD model: $SILERO_ONNX"
fi

# ── Step 3: Download Piper TTS voice model ────────────────────────────────
# piper-tts pip package installs the engine. The voice model is separate.
echo ""
echo "[3/4] Downloading Piper TTS voice (bryce-medium)..."
BRYCE_ONNX="$MODELS_TTS/bryce.onnx"
BRYCE_JSON="$MODELS_TTS/bryce.onnx.json"
if [ -f "$BRYCE_ONNX" ] && [ -f "$BRYCE_JSON" ]; then
    echo "  ✅ Already downloaded: $BRYCE_ONNX"
else
    wget -q --show-progress \
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/bryce/medium/en_US-bryce-medium.onnx" \
        -O "$BRYCE_ONNX"
    wget -q --show-progress \
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/bryce/medium/en_US-bryce-medium.onnx.json" \
        -O "$BRYCE_JSON"
    echo "  ✅ Piper voice: $BRYCE_ONNX"
fi

# ── Step 4: Verify all dependencies ──────────────────────────────────────
echo ""
echo "[4/4] Verifying dependencies..."

check_py() {
    python3 -c "import $1" 2>/dev/null \
        && echo "  ✅ $2 (pip)" \
        || echo "  ❌ $2 — pip install $2"
}
check_bin() {
    command -v $1 >/dev/null 2>&1 \
        && echo "  ✅ $1 (system)" \
        || echo "  ❌ $1 — sudo pacman -S $2"
}
check_file() {
    [ -f "$2" ] \
        && echo "  ✅ $1" \
        || echo "  ❌ $1 missing: $2"
}

check_py "faster_whisper"  "faster-whisper"
check_py "onnxruntime"     "onnxruntime"
check_py "sounddevice"     "sounddevice"
check_py "soundfile"       "soundfile"
check_py "numpy"           "numpy"
check_py "scipy"           "scipy"
check_py "piper"           "piper-tts"
check_bin "ffmpeg"         "ffmpeg"
check_bin "pacat"          "libpulse"
check_file "Silero VAD model"   "$SILERO_ONNX"
check_file "Piper voice model"  "$BRYCE_ONNX"

# Check sounddevice can actually open audio
python3 -c "import sounddevice; sounddevice.query_devices()" 2>/dev/null \
    && echo "  ✅ Audio I/O (portaudio working)" \
    || echo "  ❌ Audio I/O failed — sudo pacman -S portaudio"

echo ""
echo "╔══════════════════════════════════════════╗"
echo "║     Setup Complete                       ║"
echo "╚══════════════════════════════════════════╝"
echo ""
echo "Run in voice mode:"
echo "  source ~/.wavesai/venv/bin/activate"
echo "  python3 ~/.wavesai/wavesai.py --ovos"
echo ""
echo "Say 'Waves' to activate the wake word."
echo ""