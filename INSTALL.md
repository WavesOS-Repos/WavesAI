# WavesAI Installation Guide
===========================

## Directory Structure

After setup, your `~/.wavesai/` folder should look like this:

```
~/.wavesai/
├── wavesai.py              ← Main entry point
├── ovos_voice.py           ← Voice pipeline
├── system_prompt.txt       ← AI behaviour instructions
├── memory.toml             ← YOUR permanent memory (edit this)
├── requirements.txt        ← Python dependencies
│
├── config/
│   ├── config.yaml         ← All configuration (edit this)
│   ├── memory.db           ← Legacy SQLite (auto-created)
│   ├── agent_memory.db     ← Conversation history (auto-created)
│   └── reminders.db        ← Reminders (auto-created)
│
├── models/
│   └── *.gguf              ← LLM model file (download below)
│
├── modules/                ← Python modules (do not edit)
│   ├── __init__.py
│   ├── agent_memory.py
│   ├── command_handler.py
│   ├── error_analyzer.py
│   ├── file_manager.py
│   ├── location_weather.py
│   ├── pacman_handler.py
│   ├── permanent_memory.py
│   ├── process_detector.py
│   ├── rag.py
│   ├── reminder_calendar.py
│   ├── search_engine.py
│   ├── system_monitor.py
│   ├── tool_registry.py
│   └── user_location.py
│
└── knowledge/              ← RAG knowledge base (auto-indexed)
    ├── capabilities/
    │   ├── overview.md
    │   ├── packages_and_knowledge.md
    │   └── system_control.md
    ├── commands/
    │   ├── action_protocol.md
    │   ├── common_commands.md
    │   ├── development_tools.md
    │   ├── file_operations.md
    │   └── ... (14 total)
    ├── policy/
    │   ├── honesty.md
    │   └── safety.md
    └── style/
        ├── persona.md
        └── voice_formatting.md
```

---

## Step 1 — System packages

```bash
sudo pacman -S python python-pip git ffmpeg portaudio cuda cudnn
```

---

## Step 2 — Copy files

```bash
cp -r wavesai_restore/ ~/.wavesai/
```

---

## Step 3 — Python virtual environment

```bash
python3 -m venv ~/.wavesai/venv
source ~/.wavesai/venv/bin/activate
```

---

## Step 4 — Install Python dependencies

```bash
cd ~/.wavesai

# Install base requirements
pip install -r requirements.txt

# Install llama-cpp-python WITH CUDA support (for NVIDIA GPU)
CMAKE_ARGS="-DGGML_CUDA=on" pip install llama-cpp-python

# Verify GPU support
python3 -c "from llama_cpp import llama_supports_gpu_offload; print('GPU:', llama_supports_gpu_offload())"
```

**CPU only (no NVIDIA GPU):**
```bash
pip install llama-cpp-python
```

---

## Step 5 — Download LLM model

### Recommended: Qwen3-4B-Instruct-2507 Q4_K_M (~2.5GB)
Best for 4-8GB VRAM. Toggleable thinking mode. Excellent tool use.

```bash
# Using huggingface-cli (recommended)
huggingface-cli download bartowski/Qwen_Qwen3-4B-Instruct-2507-GGUF \
  --include "Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf" \
  --local-dir ~/.wavesai/models/

# OR using wget directly
wget "https://huggingface.co/bartowski/Qwen_Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf" \
  -O ~/.wavesai/models/Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
  --progress=bar
```

### Alternative: Q5_K_M (~2.9GB) — better quality, slightly more VRAM
```bash
wget "https://huggingface.co/bartowski/Qwen_Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen_Qwen3-4B-Instruct-2507-Q5_K_M.gguf" \
  -O ~/.wavesai/models/Qwen_Qwen3-4B-Instruct-2507-Q5_K_M.gguf \
  --progress=bar
```

### Alternative: Q8_0 (~4.3GB) — highest quality, needs 6GB+ VRAM
```bash
wget "https://huggingface.co/bartowski/Qwen_Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen_Qwen3-4B-Instruct-2507-Q8_0.gguf" \
  -O ~/.wavesai/models/Qwen_Qwen3-4B-Instruct-2507-Q8_0.gguf \
  --progress=bar
```

---

## Step 6 — Configure

```bash
# Edit config.yaml — set your model path and username
nano ~/.wavesai/config/config.yaml

# Replace ${HOME} with your actual home path, or export HOME before running:
# The only line you MUST edit:
#   path: ${HOME}/.wavesai/models/Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf
```

---

## Step 7 — Set up memory (optional but recommended)

```bash
nano ~/.wavesai/memory.toml
# Uncomment and fill in your name, location, timezone
# Add app aliases (discord → vesktop, etc.)
```

---

## Step 8 — Voice support (optional)

```bash
# Install OVOS voice packages
pip install ovos-dinkum-listener ovos-tts-plugin-piper \
            ovos-ww-plugin-vosk ovos-vad-plugin-silero

# Download Piper TTS voice (bryce-medium, ~60MB)
mkdir -p ~/.local/share/piper
wget "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/bryce/medium/en_US-bryce-medium.onnx" \
  -O ~/.local/share/piper/en_US-bryce-medium.onnx --progress=bar
wget "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/bryce/medium/en_US-bryce-medium.onnx.json" \
  -O ~/.local/share/piper/en_US-bryce-medium.onnx.json --progress=bar
```

---

## Step 9 — Run

```bash
# Activate venv first
source ~/.wavesai/venv/bin/activate

# Text mode
python3 ~/.wavesai/wavesai.py

# Voice mode (say "Waves" to activate)
python3 ~/.wavesai/wavesai.py --ovos
```

### Optional: Shell alias for convenience

Add to your `~/.bashrc` or `~/.zshrc`:
```bash
alias waves='source ~/.wavesai/venv/bin/activate && python3 ~/.wavesai/wavesai.py'
alias waves-voice='source ~/.wavesai/venv/bin/activate && python3 ~/.wavesai/wavesai.py --ovos'
```

---

## VRAM Requirements by Model

| Quantization | File Size | VRAM Used | Quality |
|---|---|---|---|
| Q4_K_M | 2.5 GB | ~3.0 GB | Good ✅ Recommended |
| Q5_K_M | 2.9 GB | ~3.5 GB | Better |
| Q6_K | 3.3 GB | ~3.8 GB | Very good |
| Q8_0 | 4.3 GB | ~4.8 GB | Near-lossless |

All include KV cache. RTX 3050 8GB handles Q8_0 easily.

---

## Troubleshooting

**"Model not loaded" or silent blank responses**
```bash
python3 -c "from llama_cpp import Llama; print('llama-cpp OK')"
python3 -c "from llama_cpp import llama_supports_gpu_offload; print('GPU:', llama_supports_gpu_offload())"
```

**"No module named 'modules.file_manager'"**
```bash
ls ~/.wavesai/modules/  # all .py files should be here
```

**Password hang on pacman install**
Make sure you have the latest `pacman_handler.py` — old versions used `stdin=PIPE`.

**PipeWire not available for voice**
```bash
systemctl --user status pipewire
systemctl --user start pipewire pipewire-pulse
```

**Prompt too large warning**
Increase `context_length` in `config.yaml` (try 16384).
