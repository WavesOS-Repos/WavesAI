#!/usr/bin/env python3
"""
OVOS Voice Module for WavesAI
Uses actual OVOS Dinkum Listener code cloned from GitHub.
Full Mycroft-style wake word detection with VAD pre-filtering.
"""

import os
import sys
import json
import re
import threading
import time
import tempfile
import subprocess
from pathlib import Path
from typing import Optional, Callable
from collections import deque
import queue
from enum import Enum

# Add cloned OVOS repos to path
OVOS_PATH = str(Path.home() / ".wavesai/ovos")
sys.path.insert(0, str(Path.home() / ".wavesai/ovos/ovos-config"))
sys.path.insert(0, str(Path.home() / ".wavesai/ovos/ovos-dinkum-listener"))
sys.path.insert(0, str(Path.home() / ".wavesai/ovos/ovos-vad-plugin-silero"))
sys.path.insert(0, str(Path.home() / ".wavesai/ovos/ovos-ww-plugin-vosk"))
sys.path.insert(0, str(Path.home() / ".wavesai/ovos/ovos-microphone-plugin-sounddevice"))

# Set config path
os.environ['OVOS_CONFIG_PATH'] = str(Path.home() / ".wavesai/config")

# Audio dependencies
try:
    import numpy as np
except ImportError:
    np = None

try:
    import sounddevice as sd
except ImportError:
    sd = None

try:
    import vosk
    VOSK_AVAILABLE = True
except ImportError:
    VOSK_AVAILABLE = False

try:
    from faster_whisper import WhisperModel
    WHISPER_AVAILABLE = True
except ImportError:
    WHISPER_AVAILABLE = False


class ListeningState(str, Enum):
    """OVOS-style listening states"""
    DETECT_WAKEWORD = "wakeword"
    PRE_WAKE_VAD = "pre_wake_vad"
    BEFORE_COMMAND = "before_cmd"
    IN_COMMAND = "in_cmd"
    AFTER_COMMAND = "after_cmd"
    RECORDING = "recording"


class HotwordState(str, Enum):
    """Hotword detection states"""
    LISTEN = "wakeword"
    HOTWORD = "hotword"
    RECORDING = "recording"


# Import Silero VAD directly from cloned code
class SileroVAD:
    """Silero VAD for noise suppression - from cloned ovos-vad-plugin-silero"""
    
    def __init__(self, config=None, sample_rate=16000):
        self.config = config or {}
        self.sample_rate = sample_rate
        self.vad_threshold = self.config.get("threshold", 0.15)  # Lower for more sensitivity
        
        # Load ONNX model
        import onnxruntime
        model_path = Path(__file__).parent.parent / "ovos/ovos-vad-plugin-silero/ovos_vad_plugin_silero/silero_vad.onnx"
        if not model_path.exists():
            model_path = Path.home() / ".wavesai/ovos/ovos-vad-plugin-silero/ovos_vad_plugin_silero/silero_vad.onnx"
        
        self.session = onnxruntime.InferenceSession(str(model_path))
        self.session.intra_op_num_threads = 1
        self.session.inter_op_num_threads = 1
        self._h = np.zeros((2, 1, 64)).astype("float32")
        self._c = np.zeros((2, 1, 64)).astype("float32")
    
    def reset(self):
        self._h = np.zeros((2, 1, 64)).astype("float32")
        self._c = np.zeros((2, 1, 64)).astype("float32")
    
    def is_silence(self, chunk: bytes) -> bool:
        """Returns True if audio chunk is silence.

        The old approach tried int16 first and only re-interpreted as float32
        when max > 30000.  That check NEVER fires for normalized float32 audio
        (values in [-1, 1]) because IEEE-754 float32 bit-patterns read as int16
        max out around 16 500 — so the VAD always ran on garbage data and always
        returned 'silence'.  sounddevice always delivers float32 bytes, so we
        read that directly.
        """
        try:
            if len(chunk) % 4 == 0 and len(chunk) >= 4:
                # Normal path: float32 bytes from sounddevice dtype='float32'
                audio_array = np.frombuffer(chunk, dtype=np.float32)
            else:
                # Legacy fallback: int16 raw bytes (shouldn't happen with current code)
                audio_array = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0

            if len(audio_array) == 0:
                return True

            # Clip to [-1, 1] — resample_poly can occasionally overshoot slightly
            audio_array = np.clip(audio_array, -1.0, 1.0)
            
            audio_array = np.expand_dims(audio_array, 0)
            
            ort_inputs = {
                "input": audio_array.astype(np.float32),
                "h0": self._h,
                "c0": self._c,
            }
            ort_outs = self.session.run(None, ort_inputs)
            out, self._h, self._c = ort_outs
            out = out.squeeze(2)[:, 1]
            
            return out[0] < self.vad_threshold
        except Exception:
            return True


class VoskWakeWordDetector:
    """Vosk-based wake word detection - from cloned ovos-ww-plugin-vosk"""
    
    def __init__(self, wake_word: str = "waves", config=None):
        self.wake_word = wake_word.lower().replace("_", " ").replace("-", " ")
        self.config = config or {}
        
        # Phonetic alternatives for better recognition
        # Vosk often mishears 'waves' as 'leaves', 'eaves', 'waive', etc.
        phonetic_alternatives = {
            'waves': ['waves', 'wave', 'waive', 'waives', 'eaves', 'leaves', 'weaves', 'raves', 'caves', 'saves'],
            'hey mycroft': ['hey mycroft', 'hey micraft', 'hey microft'],
            'jarvis': ['jarvis', 'jarvas', 'jarvus'],
        }
        
        # Get samples from config or use phonetic alternatives
        default_samples = phonetic_alternatives.get(self.wake_word, [self.wake_word])
        self.samples = self.config.get("samples", default_samples)
        
        self.threshold = self.config.get("threshold", 0.3)  # Lower threshold for more sensitivity
        self.time_between_checks = self.config.get("time_between_checks", 0.1)  # Check more frequently
        self.debug = self.config.get("debug", False)
        
        self.model = None
        self.recognizer = None
        self.sample_rate = 16000
        self._counter = 0
        self._audio_buffer = b''
    
    def load_model(self, model_path: str = None):
        """Load Vosk model"""
        if model_path is None:
            # Find existing model
            model_paths = [
                Path.home() / ".wavesai/models/vosk-en",
                Path.home() / ".wavesai/models/vosk-model-small-en-us-0.15",
            ]
            for mp in model_paths:
                if mp.exists():
                    model_path = str(mp)
                    break
        
        if model_path and Path(model_path).exists():
            print(f"\033[1;32m[OVOS]\033[0m Loading Vosk model from: {model_path}")
            try:
                # Suppress Vosk internal logs (C++ LOG(...) spam)
                # -1 = minimal logging
                vosk.SetLogLevel(-1)
            except Exception:
                pass
            self.model = vosk.Model(model_path)
            self.recognizer = vosk.KaldiRecognizer(self.model, self.sample_rate)
            return True
        return False
    
    def update(self, chunk: bytes):
        """Feed audio chunk directly to recognizer - expects int16 PCM bytes"""
        if not self.recognizer:
            return
        
        # Feed audio to recognizer
        self.recognizer.AcceptWaveform(chunk)
    
    def found_wake_word(self) -> bool:
        """Check if wake word detected in recent audio"""
        if not self.recognizer:
            return False
        
        self._counter += 0.05
        
        if self._counter < self.time_between_checks:
            return False
        
        self._counter = 0
        
        try:
            # Get partial result (what's being heard right now)
            result = json.loads(self.recognizer.PartialResult())
            partial = result.get('partial', '').lower().strip()
            
            if self.debug and partial:
                print(f"\n[Vosk] Heard: '{partial}'")
            
            if not partial:
                return False
            
            # Check for wake word with phonetic alternatives
            for sample in self.samples:
                sample_lower = sample.lower().strip()
                # Exact match or substring
                if sample_lower == partial or sample_lower in partial:
                    if self.debug:
                        print(f"[Vosk] EXACT MATCH: '{sample_lower}' in '{partial}'")
                    self.recognizer.Reset()
                    return True
            
            # Fuzzy match - ONLY for words with similar length and phonetics
            # Must be at least 5 chars to avoid false positives
            words = [w for w in partial.split() if len(w) >= 5]
            for word in words:
                for sample in self.samples:
                    sample_lower = sample.lower().strip()
                    # Only fuzzy match if lengths are similar (within 1 char)
                    if abs(len(word) - len(sample_lower)) <= 1:
                        score = self._levenshtein_ratio(sample_lower, word)
                        # Require high threshold (0.80) to avoid false matches
                        if score >= 0.80:
                            if self.debug:
                                print(f"[Vosk] FUZZY MATCH: '{sample_lower}' ~ '{word}' (score: {score:.2f})")
                            self.recognizer.Reset()
                            return True
            
            return False
            
        except Exception as e:
            if self.debug:
                print(f"[Vosk] Error: {e}")
            return False
    
    def _fuzzy_match(self, pattern: str, text: str) -> float:
        """Fuzzy match using Levenshtein distance ratio - DEPRECATED, use direct comparison"""
        return self._levenshtein_ratio(pattern, text)
    
    def _levenshtein_ratio(self, s1: str, s2: str) -> float:
        """Calculate Levenshtein distance ratio between two strings"""
        if not s1 or not s2:
            return 0.0
        
        # Simple implementation
        if s1 == s2:
            return 1.0
        
        len1, len2 = len(s1), len(s2)
        
        # Quick check for very different lengths
        if abs(len1 - len2) > max(len1, len2) * 0.5:
            return 0.0
        
        # Simple edit distance
        matrix = [[0] * (len2 + 1) for _ in range(len1 + 1)]
        
        for i in range(len1 + 1):
            matrix[i][0] = i
        for j in range(len2 + 1):
            matrix[0][j] = j
        
        for i in range(1, len1 + 1):
            for j in range(1, len2 + 1):
                if s1[i-1] == s2[j-1]:
                    matrix[i][j] = matrix[i-1][j-1]
                else:
                    matrix[i][j] = min(
                        matrix[i-1][j] + 1,      # deletion
                        matrix[i][j-1] + 1,      # insertion
                        matrix[i-1][j-1] + 1     # substitution
                    )
        
        distance = matrix[len1][len2]
        max_len = max(len1, len2)
        return 1.0 - (distance / max_len)
    
    def transcribe(self, audio_bytes: bytes) -> str:
        """Transcribe audio to text with improved accuracy - expects int16 PCM bytes"""
        if not self.recognizer:
            return ""
        
        try:
            self.recognizer.Reset()
            
            # Audio preprocessing for better recognition
            audio_array = np.frombuffer(audio_bytes, dtype=np.int16)
            
            # 1. Normalize audio level
            max_val = np.max(np.abs(audio_array))
            if max_val > 0:
                audio_array = (audio_array.astype(np.float32) * (30000.0 / max_val)).astype(np.int16)
            
            # 2. Remove DC offset
            audio_array = audio_array - np.mean(audio_array)
            audio_array = audio_array.astype(np.int16)
            
            # 3. Simple noise gate (reduce low-level noise)
            noise_threshold = 500  # Adjust based on testing
            audio_array = np.where(np.abs(audio_array) < noise_threshold, 0, audio_array).astype(np.int16)
            
            # Feed processed audio to recognizer
            processed_bytes = audio_array.tobytes()
            chunk_size = 4000
            for i in range(0, len(processed_bytes), chunk_size):
                self.recognizer.AcceptWaveform(processed_bytes[i:i+chunk_size])
            
            # Get final result
            result = json.loads(self.recognizer.FinalResult())
            text = result.get('text', '').strip()
            
            # Post-processing for better readability
            if text:
                # Capitalize first letter
                text = text[0].upper() + text[1:] if len(text) > 1 else text.upper()
                # Add period if missing punctuation at end
                if text[-1] not in '.!?':
                    text += '.'
            
            return text
        except Exception as e:
            if self.debug:
                print(f"[Vosk] Transcription error: {e}")
            return ""


class WhisperWakeWordDetector:
    """Whisper-based wake word detector using the same model as command recording.

    Maintains a 2.5-second rolling buffer of float32 audio.  A background
    thread runs Whisper inference every 600 ms so the audio callback is never
    blocked.  Has the same update()/found_wake_word() interface as
    VoskWakeWordDetector so it can be a drop-in replacement.
    """

    def __init__(self, wake_word: str = "waves", model=None, sample_rate: int = 16000):
        self.wake_word = wake_word.lower()
        self.model = model          # faster_whisper WhisperModel
        self.sample_rate = sample_rate

        # Phonetic alternatives Whisper might produce for the wake word
        _alts = {
            'waves':  ['waves', 'wave', 'waives', 'waive', 'eaves', 'leaves',
                       'weaves', 'raves', 'caves', 'saves', 'wave\'s'],
            'jarvis': ['jarvis', 'jarvas', 'jarvus'],
            'hey':    ['hey', 'hay', 'a'],
        }
        self.alternatives = _alts.get(self.wake_word, [self.wake_word])

        # ── Rolling audio buffer ───────────────────────────────────────────
        self._buf_secs  = 2.5
        self._buf_size  = int(sample_rate * self._buf_secs)
        self._buf       = np.zeros(self._buf_size, dtype=np.float32)
        self._write_pos = 0
        self._total     = 0          # total samples written so far
        self._buf_lock  = threading.Lock()
        # ──────────────────────────────────────────────────────────────────

        # ── Background inference state ─────────────────────────────────────
        self._is_checking       = False
        self._check_result      = False     # set True by background thread
        self._last_check_time   = 0.0
        self._check_interval    = 0.6       # seconds between Whisper calls
        self._min_audio_secs    = 0.8       # need at least this much audio
        self._infer_lock        = threading.Lock()  # prevent concurrent inference
        # ──────────────────────────────────────────────────────────────────

    # ── Public API (matches VoskWakeWordDetector) ──────────────────────────

    def update(self, chunk: bytes):
        """Feed an int16 PCM chunk (as bytes) to the rolling buffer."""
        if self.model is None or not isinstance(chunk, (bytes, bytearray)):
            return
        try:
            audio = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
        except Exception:
            return
        self._push(audio)

    def found_wake_word(self) -> bool:
        """Non-blocking.  Returns True the moment the background thread finds
        the wake word.  Starts a new background inference every 600 ms."""
        if self.model is None:
            return False

        # Return the result from the last completed background inference
        if self._check_result:
            self._check_result = False
            return True

        # Launch a new inference if it's time and we have enough audio
        now = time.monotonic()
        enough_audio = self._total >= int(self.sample_rate * self._min_audio_secs)
        time_ok      = (now - self._last_check_time) >= self._check_interval

        if enough_audio and time_ok and not self._is_checking:
            self._last_check_time = now
            self._is_checking     = True
            t = threading.Thread(target=self._run_inference, daemon=True,
                                 name="whisper-ww")
            t.start()

        return False

    # ── Internal helpers ───────────────────────────────────────────────────

    def _push(self, audio: np.ndarray):
        """Write samples into the circular buffer."""
        n = len(audio)
        with self._buf_lock:
            if n >= self._buf_size:
                self._buf[:] = audio[-self._buf_size:]
                self._write_pos = 0
            else:
                end = self._write_pos + n
                if end <= self._buf_size:
                    self._buf[self._write_pos:end] = audio
                else:
                    split = self._buf_size - self._write_pos
                    self._buf[self._write_pos:] = audio[:split]
                    self._buf[:end - self._buf_size] = audio[split:]
                self._write_pos = end % self._buf_size
            self._total += n

    def _run_inference(self):
        """Background thread: run Whisper on the current buffer snapshot."""
        try:
            with self._buf_lock:
                # Unroll circular buffer into chronological order
                audio = np.roll(self._buf.copy(), -self._write_pos)

            # Only acquire infer_lock — don't block the audio callback
            if not self._infer_lock.acquire(blocking=False):
                return   # command transcription is running; try again next cycle

            try:
                segments, _ = self.model.transcribe(
                    audio,
                    language='en',
                    beam_size=1,        # fastest, good enough for a single word
                    best_of=1,
                    temperature=0.0,
                    condition_on_previous_text=False,
                    vad_filter=True,    # skip silent regions → fewer false positives
                    vad_parameters={"min_silence_duration_ms": 200},
                )
                text = ' '.join(s.text.lower().strip() for s in segments)
                if text and any(alt in text for alt in self.alternatives):
                    self._check_result = True
            finally:
                self._infer_lock.release()

        except Exception:
            pass
        finally:
            self._is_checking = False


class DinkumVoiceLoop:
    """
    OVOS Dinkum Voice Loop - simplified version from cloned code.
    Implements the Mycroft-style state machine for wake word detection.
    """
    
    def __init__(self, wake_word: str = "waves", config: dict = None):
        self.config = config or {}
        self.wake_word = wake_word
        
        # Timing parameters (from OVOS defaults)
        self.speech_seconds = self.config.get("speech_begin", 0.3)  # Time to confirm speech started
        self.silence_seconds = self.config.get("silence_end", 1.5)  # Longer silence to end recording
        self.timeout_seconds = self.config.get("recording_timeout", 20.0)  # More time for commands
        self.timeout_with_silence = self.config.get("recording_timeout_with_silence", 8.0)
        
        # State
        self.state = ListeningState.DETECT_WAKEWORD
        self.vad_pre_wake_enabled = self.config.get("vad_pre_wake_enabled", True)
        
        # Audio buffers
        self.hotword_chunks = deque(maxlen=30)  # ~1.5s of audio
        self.stt_chunks = deque(maxlen=10)
        self.stt_audio_bytes = b''
        
        # Timers
        self.speech_seconds_left = self.speech_seconds
        self.silence_seconds_left = self.silence_seconds
        self.timeout_seconds_left = self.timeout_seconds
        self.timeout_with_silence_left = self.timeout_with_silence
        
        # Components
        self.vad = None
        self.ww_detector = None
        
        # Callbacks
        self.wake_callback = None
        self.text_callback = None
        self.chunk_callback = None
        self.interrupt_callback = None  # Called when wake word detected during speech
        
        # Running state
        self._is_running = False
        self._is_speaking = False
    
    def initialize(self, device_index: int = None, sample_rate: int = 16000):
        """Initialize VAD and wake word detector"""
        print("\033[1;36m[OVOS]\033[0m Initializing Dinkum Voice Loop...")
        
        # Initialize VAD
        self.vad = SileroVAD(config={"threshold": 0.2}, sample_rate=sample_rate)
        print("\033[1;32m[OVOS]\033[0m Silero VAD initialized")

        # ── Load Whisper first — used for BOTH wake word and command STT ──────
        if WHISPER_AVAILABLE:
            try:
                print("\033[1;36m[OVOS]\033[0m Loading Whisper model...")
                self._whisper_model = WhisperModel("small", device="cuda",
                                                   compute_type="float16")
                print("\033[1;32m[OVOS]\033[0m Whisper model loaded (GPU)")
            except Exception as e:
                print(f"\033[1;33m[OVOS]\033[0m Whisper GPU failed, trying CPU: {e}")
                try:
                    self._whisper_model = WhisperModel("small", device="cpu",
                                                       compute_type="int8")
                    print("\033[1;32m[OVOS]\033[0m Whisper model loaded (CPU)")
                except Exception as e2:
                    print(f"\033[1;31m[OVOS]\033[0m Whisper unavailable: {e2}")
                    self._whisper_model = None
        else:
            self._whisper_model = None

        # ── Wake word detector ────────────────────────────────────────────────
        # Prefer WhisperWakeWordDetector (same model as command recording —
        # much more robust than Vosk for a single spoken word).  Fall back to
        # VoskWakeWordDetector when Whisper is not available.
        if self._whisper_model is not None:
            self.ww_detector = WhisperWakeWordDetector(
                wake_word=self.wake_word,
                model=self._whisper_model,
                sample_rate=sample_rate,
            )
            print(f"\033[1;32m[OVOS]\033[0m Wake word detector: Whisper "
                  f"(same model as commands) for '{self.wake_word}'")
        else:
            self.ww_detector = VoskWakeWordDetector(
                wake_word=self.wake_word,
                config={"threshold": 0.5, "time_between_checks": 0.2, "debug": False}
            )
            if self.ww_detector.load_model():
                print(f"\033[1;32m[OVOS]\033[0m Wake word detector: Vosk "
                      f"(Whisper unavailable) for '{self.wake_word}'")

        return True
    
    def start(self):
        """Start the voice loop"""
        self._is_running = True
        # Start directly in DETECT_WAKEWORD - VAD pre-wake was blocking detection
        self.state = ListeningState.DETECT_WAKEWORD
        print(f"\033[1;36m[OVOS]\033[0m Voice loop started - listening for '{self.wake_word}'")
    
    def stop(self):
        """Stop the voice loop"""
        self._is_running = False
    
    def process_chunk(self, chunk: bytes) -> Optional[str]:
        """
        Process an audio chunk through the state machine.
        Returns transcribed text if command is complete, None otherwise.
        ALWAYS listens for wake word - enables instant interrupt at any time.
        """
        if not self._is_running:
            return None
        
        # ALWAYS check for wake word interrupt FIRST, regardless of anything else
        # This ensures interrupt works even during TTS playback
        if self._is_speaking:
            # During speaking, ONLY check for wake word interrupt
            return self._check_wake_interrupt(chunk)
        
        # Also check for wake word during command recording (allows re-interrupt)
        wake_detected = False
        if self.state in [ListeningState.BEFORE_COMMAND, ListeningState.IN_COMMAND]:
            # Quick wake word check during command states
            try:
                audio_float = np.frombuffer(chunk, dtype=np.float32)
                # Clip to [-1, 1] before int16 cast — PipeWire gain can push
                # values above 1.0, causing int16 overflow and garbled audio.
                audio_clipped = np.clip(audio_float, -1.0, 1.0)
                audio_int16 = (audio_clipped * 32767).astype(np.int16)
                audio_bytes = audio_int16.tobytes()
            except Exception:
                audio_bytes = chunk
            
            self.ww_detector.update(audio_bytes)
            if self.ww_detector.found_wake_word():
                wake_detected = True
        
        if wake_detected:
            print(f"\n\n\033[1;33m[🛑 INTERRUPT: Wake word detected! Starting fresh...]\\033[0m")
            self.stt_audio_bytes = b''
            self.stt_chunks.clear()
            self._reset_speech_timer()
            self.state = ListeningState.BEFORE_COMMAND
            print("\033[1;36m[🎤 Listening for new command...]\033[0m")
            return None
        
        # State machine from OVOS Dinkum
        if self.state == ListeningState.PRE_WAKE_VAD:
            return self._pre_wake_vad(chunk)
        
        elif self.state == ListeningState.DETECT_WAKEWORD:
            return self._detect_wakeword(chunk)
        
        elif self.state == ListeningState.BEFORE_COMMAND:
            return self._before_cmd(chunk)
        
        elif self.state == ListeningState.IN_COMMAND:
            return self._in_cmd(chunk)
        
        elif self.state == ListeningState.AFTER_COMMAND:
            return self._after_cmd(chunk)
        
        return None
    
    def _check_wake_interrupt(self, chunk: bytes) -> Optional[str]:
        """Check for wake word during AI speech/processing - enables interrupt"""
        # Convert float32 bytes to int16 PCM; clip first to avoid int16 overflow
        # when PipeWire input gain is set above 100% (values > 1.0).
        try:
            audio_float  = np.frombuffer(chunk, dtype=np.float32)
            audio_clipped = np.clip(audio_float, -1.0, 1.0)
            audio_int16  = (audio_clipped * 32767).astype(np.int16)
            audio_bytes  = audio_int16.tobytes()
        except Exception:
            audio_bytes = chunk

        # Update wake word detector
        self.ww_detector.update(audio_bytes)
        
        # Check for wake word
        if self.ww_detector.found_wake_word():
            print(f"\n\n\033[1;33m[🛑 INTERRUPT: Wake word '{self.wake_word}' detected! Stopping TTS...]\033[0m")
            
            # AGGRESSIVE INTERRUPT - stop everything
            # 1. Stop TTS immediately
            try:
                sd.stop()
            except:
                pass
            
            # 2. Trigger interrupt callback (stops LLM, etc.)
            if self.interrupt_callback:
                try:
                    self.interrupt_callback()
                except:
                    pass
            
            # 3. Clear all audio buffers
            self.stt_audio_bytes = b''
            self.stt_chunks.clear()
            
            # 4. Reset state to listen for new command
            self._is_speaking = False
            self.state = ListeningState.BEFORE_COMMAND
            self._reset_speech_timer()
            
            print("\033[1;36m[🎤 Listening for new command...]\033[0m")
            print("\033[1;33m[🎤 Speak now!]\033[0m", flush=True)
        
        
        return None
    
    def _pre_wake_vad(self, chunk: bytes) -> Optional[str]:
        """Pre-wake VAD - only check for wake word if speech detected"""
        self.hotword_chunks.append(chunk)
        
        is_silence = self.vad.is_silence(chunk)
        is_speech = not is_silence
        
        if is_speech:
            # Speech detected - switch to wake word detection
            self.state = ListeningState.DETECT_WAKEWORD
            if self.chunk_callback:
                self.chunk_callback(is_speech=True, energy=0.5)
        
        return None
    
    def _detect_wakeword(self, chunk: bytes) -> Optional[str]:
        """Detect wake word in audio chunk"""
        self.hotword_chunks.append(chunk)
        
        # Convert float32 bytes to int16 PCM; clip first to prevent int16 overflow
        # when PipeWire software gain pushes values above 1.0.
        try:
            audio_float   = np.frombuffer(chunk, dtype=np.float32)
            audio_clipped = np.clip(audio_float, -1.0, 1.0)
            audio_int16   = (audio_clipped * 32767).astype(np.int16)
            audio_bytes   = audio_int16.tobytes()
        except Exception:
            audio_bytes = chunk

        # Update wake word detector with int16 PCM
        self.ww_detector.update(audio_bytes)
        
        # Check for wake word
        if self.ww_detector.found_wake_word():
            print(f"\n\033[1;32m[🎤 Wake Word: '{self.wake_word}' detected!]\033[0m")
            self.state = ListeningState.BEFORE_COMMAND
            self._reset_speech_timer()
            self.stt_audio_bytes = b''
            
            if self.wake_callback:
                self.wake_callback()
            
            return None
        
        # Check VAD for timeout back to pre-wake
        is_silence = self.vad.is_silence(chunk)
        if is_silence and self.vad_pre_wake_enabled:
            # Could add timeout logic here
            pass
        
        return None
    
    def _before_cmd(self, chunk: bytes) -> Optional[str]:
        """Waiting for speech before command"""
        self.stt_audio_bytes += chunk
        self.stt_chunks.append(chunk)
        
        is_silence = self.vad.is_silence(chunk)
        is_speech = not is_silence
        
        self.timeout_seconds_left -= 0.05
        
        if is_speech:
            self.speech_seconds_left -= 0.05
            print(f"\r[Speech detected: {self.speech_seconds_left:.1f}s left]", end='', flush=True)
            if self.speech_seconds_left <= 0:
                # Speech confirmed - start recording command
                self.state = ListeningState.IN_COMMAND
                print("\n\033[1;33m[🎤 Recording command... speak now!]\033[0m", flush=True)
        else:
            # Reset speech timer on silence
            self.speech_seconds_left = self.speech_seconds
        
        # Check timeout
        if self.timeout_seconds_left <= 0:
            print(f"\n\033[1;33m[Timeout after {self.timeout_seconds:.1f}s - no speech detected]\033[0m")
            self._reset_to_wakeword()
        
        return None
    
    def _in_cmd(self, chunk: bytes) -> Optional[str]:
        """Recording command - detect end of speech"""
        self.stt_audio_bytes += chunk
        self.stt_chunks.append(chunk)
        
        is_silence = self.vad.is_silence(chunk)
        is_speech = not is_silence
        
        if is_speech:
            self.silence_seconds_left = self.silence_seconds
            print(".", end='', flush=True)
        else:
            self.silence_seconds_left -= 0.05
            if self.silence_seconds_left <= 0:
                # Silence detected - end recording
                print(" \033[1;32m[Done]\033[0m")
                self.state = ListeningState.AFTER_COMMAND
                return self._process_command()
        
        return None
    
    def _after_cmd(self, chunk: bytes) -> Optional[str]:
        """After command - reset to wake word detection"""
        self._reset_to_wakeword()
        return None
    
    def _process_command(self) -> Optional[str]:
        """Process recorded command with STT - uses Whisper for better accuracy"""
        if not self.stt_audio_bytes:
            self._reset_to_wakeword()
            return None
        
        # Convert float32 bytes to int16 PCM
        try:
            audio_float = np.frombuffer(self.stt_audio_bytes, dtype=np.float32)
            audio_int16 = (audio_float * 32767).astype(np.int16)
        except Exception:
            self._reset_to_wakeword()
            return None
        
        text = ""
        
        # Try Whisper first (much more accurate for commands)
        if WHISPER_AVAILABLE and hasattr(self, '_whisper_model') and self._whisper_model:
            try:
                # Save audio to temp WAV file for Whisper
                import wave
                with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tmp:
                    tmp_path = tmp.name
                
                with wave.open(tmp_path, 'wb') as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(16000)
                    wf.writeframes(audio_int16.tobytes())
                
                # Transcribe with Whisper
                segments, info = self._whisper_model.transcribe(tmp_path, language='en', beam_size=5)
                text = " ".join([s.text for s in segments]).strip()
                
                # Clean up temp file
                try:
                    os.unlink(tmp_path)
                except:
                    pass
                
                if text:
                    print(f"\n\033[1;36m[You]\033[0m {text}")
                    self._reset_to_wakeword()
                    return text
            except Exception as e:
                print(f"\033[1;33m[Whisper STT Error]\033[0m {e}")
        
        # Fallback to Vosk if Whisper fails
        audio_bytes = audio_int16.tobytes()
        text = self.ww_detector.transcribe(audio_bytes)
        
        if text:
            print(f"\n\033[1;36m[You]\033[0m {text}")
        
        self._reset_to_wakeword()
        return text
    
    def _reset_speech_timer(self):
        """Reset speech detection timer"""
        self.speech_seconds_left = self.speech_seconds
        self.silence_seconds_left = self.silence_seconds
        self.timeout_seconds_left = self.timeout_seconds
        self.timeout_with_silence_left = self.timeout_with_silence
    
    def _reset_to_wakeword(self):
        """Reset state to wake word detection"""
        self.stt_audio_bytes = b''
        self.stt_chunks.clear()
        self.hotword_chunks.clear()
        self._reset_speech_timer()

        # Always go straight to DETECT_WAKEWORD.
        # PRE_WAKE_VAD is meant as a CPU-saving gating layer, but it depends on
        # VAD correctly detecting speech.  If VAD has any issue (dtype mismatch,
        # model error, etc.) the state gets permanently stuck here and the wake
        # word is never detected again.  Skipping PRE_WAKE_VAD costs a tiny bit
        # of CPU but is far safer for reliability.
        self.state = ListeningState.DETECT_WAKEWORD

        print("\n\033[1;36m[OVOS]\033[0m Waiting for wake word...\n")
    
    def set_speaking(self, is_speaking: bool):
        """Set speaking state for echo prevention"""
        self._is_speaking = is_speaking


class OVOSVoiceManager:
    """
    OVOS Voice Manager for WavesAI.
    Uses the Dinkum Voice Loop for proper wake word detection.
    """
    
    def __init__(self, wavesai_core=None):
        self.wavesai_core = wavesai_core
        self.config_path = Path.home() / ".wavesai/config/mycroft.conf"
        self.voice_loop = None
        self.is_running = False
        self._command_queue = queue.Queue()
        self._command_worker = None
        self._active_command_thread = None
        self.stop_event = threading.Event()
        
        # TTS settings
        self.tts_model = Path.home() / ".wavesai/models/tts/bryce.onnx"
        
        # Conversation state
        self.conversation_state = {
            'is_speaking': False,
            'last_speech_end': 0,
        }
        
        # Load config
        self.config = self._load_config()
    
    def _load_config(self) -> dict:
        """Load OVOS configuration"""
        if self.config_path.exists():
            try:
                with open(self.config_path, 'r') as f:
                    return json.load(f)
            except Exception:
                pass
        
        # Default config
        return {
            "listener": {
                "wake_word": "waves",
                "vad_pre_wake_enabled": True,
                "speech_begin": 0.3,
                "silence_end": 0.7,
                "recording_timeout": 10.0,
                "recording_timeout_with_silence": 3.0
            }
        }
    
    def _find_best_mic(self) -> tuple:
        """Find best microphone - prefer Echo-Cancel Source for wake word interrupt.

        On PipeWire systems the 'pipewire' / 'pulse' virtual device is selected
        automatically, but PipeWire may route it to a monitor (speaker-capture)
        or a null source instead of the real microphone.  We fix this by querying
        pactl for non-monitor input sources and setting the correct one as the
        PipeWire/PulseAudio default *before* opening the stream, so the virtual
        device actually captures from the physical microphone.
        """
        if sd is None or np is None:
            print("\033[1;31m[OVOS Error]\033[0m sounddevice/numpy not available")
            return None, 16000

        print("\033[1;36m[🔍 OVOS Device Detection]\033[0m ", end='')

        # Suppress PortAudio warnings
        import warnings
        warnings.filterwarnings("ignore")

        devices = sd.query_devices()

        # First priority: Echo-Cancel Source (prevents TTS echo)
        for idx, dev in enumerate(devices):
            name_lower = dev['name'].lower()
            if dev['max_input_channels'] > 0 and 'echo-cancel' in name_lower and 'source' in name_lower:
                sr = int(dev['default_samplerate'])
                print(f"Using {dev['name']} (echo-cancel enabled, {sr}Hz)")
                return idx, sr

        # Second priority: Echo-Cancel Capture
        for idx, dev in enumerate(devices):
            name_lower = dev['name'].lower()
            if dev['max_input_channels'] > 0 and 'echo-cancel' in name_lower and 'capture' in name_lower:
                sr = int(dev['default_samplerate'])
                print(f"Using {dev['name']} (echo-cancel enabled, {sr}Hz)")
                return idx, sr

        # Third priority: pipewire or pulse virtual device.
        # Before connecting, make sure PipeWire routes this stream to a real mic,
        # not a monitor or null source (which is what causes the "recording is on
        # but wake word never fires" problem).
        self._ensure_pipewire_source()

        for idx, dev in enumerate(devices):
            name_lower = dev['name'].lower()
            if dev['max_input_channels'] > 0 and ('pipewire' in name_lower or 'pulse' in name_lower):
                native_sr = int(dev['default_samplerate'])
                # Request 16 000 Hz directly.  PipeWire/ALSA resamples internally
                # (high-quality, zero Python overhead).  This avoids the expensive
                # 160:441 polyphase FIR filter that caused ~100 ms group delay and
                # poor Vosk/Whisper recognition.
                target_sr = 16000
                print(f"Using {dev['name']} "
                      f"(native {native_sr} Hz → requesting {target_sr} Hz for Whisper/Vosk)")
                return idx, target_sr

        # Fallback to system default (None = let PortAudio decide)
        print("Using system default device")
        return None, 16000

    def _ensure_pipewire_source(self):
        """Make sure PipeWire's default capture source is a real microphone.

        Uses pactl to list all sources, filters out monitors and null sinks,
        then sets the best physical mic as the default source.  This is the
        programmatic equivalent of what the user was doing manually in
        pavucontrol's Recording tab.
        """
        try:
            # ------ 1. Check the current default source ------
            result = subprocess.run(
                ['pactl', 'get-default-source'],
                capture_output=True, text=True, timeout=3
            )
            current_source = result.stdout.strip()

            # If it already looks like a real mic (not a monitor / null), do nothing
            if (current_source
                    and '.monitor' not in current_source
                    and 'monitor' not in current_source.lower()
                    and 'null' not in current_source.lower()):
                print(f"\033[1;32m[OVOS]\033[0m PipeWire source already OK: {current_source}")
                return

            # ------ 2. Find all non-monitor input sources ------
            result = subprocess.run(
                ['pactl', 'list', 'sources', 'short'],
                capture_output=True, text=True, timeout=3
            )
            # Format: <id>\t<name>\t<module>\t<sample_spec>\t<state>
            physical_sources = []
            for line in result.stdout.strip().splitlines():
                parts = line.split('\t')
                if len(parts) < 2:
                    continue
                src_name = parts[1].strip()
                # Skip monitors (they capture speaker output, not the mic)
                if '.monitor' in src_name or 'monitor' in src_name.lower():
                    continue
                # Skip null sinks / virtual sources
                if 'null' in src_name.lower():
                    continue
                physical_sources.append(src_name)

            if not physical_sources:
                print("\033[1;33m[OVOS]\033[0m No physical mic source found via pactl; "
                      "using PipeWire default as-is")
                return

            # ------ 3. Prefer USB mics, then built-in, then first available ------
            chosen = physical_sources[0]
            for src in physical_sources:
                src_lower = src.lower()
                if 'usb' in src_lower:
                    chosen = src
                    break
                if 'analog' in src_lower or 'internal' in src_lower or 'builtin' in src_lower:
                    chosen = src  # keep looking for USB but note this one

            # ------ 4. Set it as PipeWire/PulseAudio default source ------
            subprocess.run(
                ['pactl', 'set-default-source', chosen],
                capture_output=True, timeout=3
            )
            print(f"\033[1;32m[OVOS]\033[0m PipeWire default source → {chosen}")

        except FileNotFoundError:
            # pactl not available (non-PipeWire/PulseAudio system) – harmless
            pass
        except Exception as e:
            print(f"\033[1;33m[OVOS]\033[0m Could not configure PipeWire source: {e}")
    
    def start(self) -> bool:
        """Start the OVOS voice pipeline"""
        if not VOSK_AVAILABLE:
            print("\033[1;31m[OVOS Error]\033[0m Vosk not installed")
            return False
        
        print("\033[1;36m[OVOS]\033[0m Initializing voice pipeline...")
        
        # Find microphone.
        # device_index=None is valid: it means "use system default".
        # Only abort if sounddevice itself is unavailable.
        device_index, sample_rate = self._find_best_mic()
        if sd is None:
            print("\033[1;31m[OVOS Error]\033[0m sounddevice not available")
            return False

        self.device_index = device_index   # was incorrectly hardcoded to 7
        self.sample_rate = sample_rate
        
        # Create voice loop
        listener_config = self.config.get("listener", {})
        self.voice_loop = DinkumVoiceLoop(
            wake_word=listener_config.get("wake_word", "waves"),
            config=listener_config
        )
        
        if not self.voice_loop.initialize(device_index, sample_rate):
            print("\033[1;31m[OVOS Error]\033[0m Failed to initialize voice loop")
            return False
        
        # Set up interrupt callback - stops TTS when wake word detected during speech
        self.voice_loop.interrupt_callback = self._interrupt_speech
        
        print("\033[1;32m[OVOS]\033[0m Voice pipeline ready!")
        print(f"\033[1;32m[OVOS]\033[0m Wake word: '{listener_config.get('wake_word', 'waves')}'")
        print("\033[1;32m[OVOS]\033[0m VAD: Silero (noise suppression)")
        print("\033[1;32m[OVOS]\033[0m Pre-wake VAD: Enabled")
        
        self.is_running = True
        return True
    
    def listen_for_wake_word(self, callback: Callable[[str], None]):
        """Run the voice loop and call callback with transcribed text"""
        if not self.voice_loop:
            return
        
        self.voice_loop.text_callback = callback
        self.voice_loop.start()
        
        print(f"\n\033[1;32m[OVOS Ready]\033[0m Say 'waves' to activate!\n")

        def _ensure_command_worker():
            if self._command_worker and self._command_worker.is_alive():
                return

            def _worker():
                while self.is_running:
                    try:
                        text = self._command_queue.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    try:
                        try:
                            qsz = self._command_queue.qsize()
                            active = bool(self._active_command_thread and self._active_command_thread.is_alive())
                            print(f"\033[1;36m[OVOS]\033[0m Dequeued command (q={qsz}, active={active}): {text[:60]}")
                        except Exception:
                            pass

                        # If a previous command is still being processed, request interrupt
                        try:
                            if self.wavesai_core and hasattr(self.wavesai_core, 'request_interrupt'):
                                self.wavesai_core.request_interrupt()
                        except Exception:
                            pass

                        # Run callback in a separate thread so this worker never blocks
                        def _run_callback(t: str):
                            try:
                                if callback:
                                    callback(t)
                            except Exception as e:
                                print(f"\033[1;31m[OVOS Command Error]\033[0m {e}")

                        # If a previous command thread is still alive, warn (it may be stuck)
                        try:
                            if self._active_command_thread and self._active_command_thread.is_alive():
                                print("\033[1;33m[OVOS]\033[0m Previous command still processing (possible hang)")
                        except Exception:
                            pass

                        self._active_command_thread = threading.Thread(
                            target=_run_callback,
                            args=(text,),
                            daemon=True
                        )
                        self._active_command_thread.start()

                        # Watchdog: if the callback is still running after 30s, report it
                        def _watchdog(th: threading.Thread, preview: str):
                            try:
                                th.join(timeout=30.0)
                                if th.is_alive():
                                    print(f"\033[1;31m[OVOS]\033[0m Command processing appears stuck (>30s): {preview}")
                            except Exception:
                                pass

                        try:
                            preview = (text[:80] + "...") if len(text) > 80 else text
                            threading.Thread(target=_watchdog, args=(self._active_command_thread, preview), daemon=True).start()
                        except Exception:
                            pass
                    except Exception as e:
                        print(f"\033[1;31m[OVOS Command Error]\033[0m {e}")
                    finally:
                        try:
                            self._command_queue.task_done()
                        except Exception:
                            pass

            self._command_worker = threading.Thread(target=_worker, daemon=True)
            self._command_worker.start()

        _ensure_command_worker()
        
        chunk_size = int(self.sample_rate * 0.05)  # 50ms chunks

        # Vosk requires 16kHz, resample if needed
        vosk_rate = 16000
        need_resample = self.sample_rate != vosk_rate

        # ── Pre-compute resampling parameters (OUTSIDE the callback) ──────────
        # scipy.signal.resample is FFT-based: it assumes each chunk is periodic,
        # creating ringing artifacts at every chunk boundary.  For streaming audio
        # this mangles the signal every 50 ms and Vosk can't recognise words.
        # resample_poly uses a polyphase FIR filter — designed for streaming, no
        # edge artifacts, and much faster (especially for integer ratios like 1:3).
        _resample_fn = None
        if need_resample:
            try:
                import math
                from scipy.signal import resample_poly as _rp
                _gcd = math.gcd(vosk_rate, self.sample_rate)
                _up   = vosk_rate       // _gcd   # e.g. 1  for 48 000 → 16 000
                _down = self.sample_rate // _gcd   # e.g. 3  for 48 000 → 16 000
                _resample_fn = lambda a: _rp(a, _up, _down)   # noqa: E731
                print(f"\033[1;32m[OVOS]\033[0m Resampler: resample_poly "
                      f"{self.sample_rate}→{vosk_rate} Hz  (up={_up}, down={_down})")
            except ImportError:
                print("\033[1;33m[OVOS]\033[0m scipy not found — "
                      "falling back to linear interpolation (lower quality)")
        # ─────────────────────────────────────────────────────────────────────

        # Mic-level debug counter (prints every ~5 s so you can confirm audio flows)
        _dbg = [0]

        def audio_callback(indata, frames, time_info, status):
            if status:
                # PortAudio signals buffer overflow / underflow — gaps in audio
                print(f"\033[1;33m[OVOS Audio]\033[0m PortAudio status: {status}", flush=True)
            try:
                audio_float = indata.flatten()

                # ── Optional: print mic level every 5 s ──────────────────────
                _dbg[0] += 1
                if _dbg[0] % 100 == 0:
                    level = float(np.max(np.abs(audio_float)))
                    bar   = '█' * int(level * 30)
                    print(f"\r[Mic] {bar:<30} {level:.4f}  ", end='', flush=True)
                # ─────────────────────────────────────────────────────────────

                # Resample to 16kHz for Vosk if needed
                if need_resample:
                    if _resample_fn is not None:
                        audio_16k = _resample_fn(audio_float)
                    else:
                        # Linear interpolation fallback (no anti-aliasing)
                        ratio   = vosk_rate / self.sample_rate
                        new_len = int(len(audio_float) * ratio)
                        indices = np.linspace(0, len(audio_float) - 1, new_len)
                        audio_16k = np.interp(indices, np.arange(len(audio_float)),
                                              audio_float)
                else:
                    audio_16k = audio_float

                # Convert to bytes for VAD/WW
                audio_bytes = audio_16k.tobytes()
                
                # Process through voice loop
                result = self.voice_loop.process_chunk(audio_bytes)

                if result:
                    try:
                        self._command_queue.put_nowait(result)
                        try:
                            qsz = self._command_queue.qsize()
                            active = bool(self._active_command_thread and self._active_command_thread.is_alive())
                            print(f"\033[1;36m[OVOS]\033[0m Queued command (q={qsz}, active={active})")
                        except Exception:
                            pass
                    except Exception:
                        pass
            except Exception as e:
                # Never let exceptions kill the audio callback silently
                print(f"\033[1;31m[OVOS Audio Callback Error]\033[0m {e}")
        
        try:
            # Suppress PortAudio stderr messages
            import ctypes
            try:
                libc = ctypes.CDLL('libc.so.6')
                old_stderr = libc.dup(2)
                devnull = libc.open(b'/dev/null', 0)
                libc.dup2(devnull, 2)
            except Exception:
                old_stderr = None
                devnull = None
            
            try:
                with sd.InputStream(
                    device=self.device_index,
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype='float32',
                    callback=audio_callback,
                    blocksize=chunk_size
                ):
                    while not self.stop_event.is_set():
                        time.sleep(0.1)
            finally:
                # Restore stderr
                if old_stderr is not None and devnull is not None:
                    libc.dup2(old_stderr, 2)
                    libc.close(old_stderr)
                    libc.close(devnull)
                    
        except Exception as e:
            print(f"\033[1;31m[OVOS Error]\033[0m Audio error: {e}")
    
    def speak(self, text: str):
        """Speak text using Piper TTS - runs in separate thread to not block audio callback"""
        if not text:
            return
        
        # Run in separate thread so audio callback can continue for wake word detection
        def _speak_thread():
            # Set speaking state for echo prevention
            if self.voice_loop:
                self.voice_loop.set_speaking(True)
            
            self.conversation_state['is_speaking'] = True
            self._interrupt_requested = False  # Reset interrupt flag
            
            # Clean text
            clean_text = re.sub(r'\*{1,2}([^*]+)\*{1,2}', r'\1', text)
            clean_text = re.sub(r'```[^`]*```', '', clean_text)
            clean_text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', clean_text)
            clean_text = clean_text.strip()
            
            if not clean_text:
                self.conversation_state['is_speaking'] = False
                if self.voice_loop:
                    self.voice_loop.set_speaking(False)
                return
            
            try:
                # Use piper command
                with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tmp:
                    out = tmp.name
                
                piper_cmd = str(Path.home() / ".wavesai/venv/bin/piper")
                cmd = [piper_cmd, "--model", str(self.tts_model), "--output_file", out]
                proc = subprocess.run(cmd, input=clean_text, text=True, capture_output=True)
                
                if proc.returncode == 0 and os.path.exists(out):
                    import soundfile as sf
                    audio_data, sr = sf.read(out)
                    
                    # Ensure mono
                    if audio_data.ndim > 1:
                        audio_data = audio_data.mean(axis=1)
                    
                    # Play audio - PipeWire echo-cancel handles TTS echo
                    sd.play(audio_data, samplerate=sr)
                    
                    # Wait for playback with interrupt checks
                    while sd.get_stream().active:
                        if self._interrupt_requested:
                            sd.stop()
                            print("\033[1;33m[TTS Interrupted]\033[0m")
                            break
                        time.sleep(0.01)
                    
                    try:
                        os.unlink(out)
                    except:
                        pass
                else:
                    print(f"\033[1;35m[WavesAI]\033[0m {clean_text}")
            
            except Exception as e:
                print(f"\033[1;31m[TTS Error]\033[0m {e}")
                print(f"\033[1;35m[WavesAI]\033[0m {clean_text}")
            
            finally:
                self.conversation_state['is_speaking'] = False
                self.conversation_state['last_speech_end'] = time.time()
                if self.voice_loop:
                    self.voice_loop.set_speaking(False)
        
        # Start speak thread
        thread = threading.Thread(target=_speak_thread, daemon=True)
        thread.start()
    
    def _interrupt_speech(self):
        """Called when wake word detected - interrupts ALL processes"""
        self._interrupt_requested = True
        
        # 1. Stop TTS audio immediately
        try:
            sd.stop()
        except:
            pass
        
        # 2. Interrupt LLM processing
        if self.wavesai_core:
            try:
                # Clear conversation state
                self.wavesai_core.conversation_state['is_processing'] = False
                self.wavesai_core.conversation_state['is_speaking'] = False
                # Request interrupt
                self.wavesai_core.request_interrupt()
            except:
                pass
        
        
        # 3. Clear any pending responses
        try:
            if hasattr(self.wavesai_core, 'response_queue'):
                while not self.wavesai_core.response_queue.empty():
                    try:
                        self.wavesai_core.response_queue.get_nowait()
                    except:
                        break
        except:
            pass
    
    def stop(self):
        """Stop the voice pipeline"""
        self.stop_event.set()
        self.is_running = False
        if self.voice_loop:
            self.voice_loop.stop()


# Check availability
OVOS_AVAILABLE = VOSK_AVAILABLE and sd is not None and np is not None


# Standalone test
if __name__ == "__main__":
    print("Testing OVOS Dinkum Voice Loop...")
    print("=" * 60)
    
    manager = OVOSVoiceManager()
    
    def on_utterance(text):
        print(f"Processing: {text}")
        manager.speak(f"You said: {text}")
    
    if manager.start():
        try:
            manager.listen_for_wake_word(on_utterance)
        except KeyboardInterrupt:
            print("\nStopping...")
            manager.stop()