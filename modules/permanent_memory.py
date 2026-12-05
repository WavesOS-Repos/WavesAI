#!/usr/bin/env python3
"""
WavesAI Permanent Memory — TOML-backed, human-editable, always-on
===================================================================

This is DIFFERENT from memory.db / agent_memory.py:

  agent_memory.db  — Episodic. Stores conversation history, auto-extracted
                     facts, tasks. Grows indefinitely. Searched by keyword
                     relevance at generation time. NOT always in the prompt.

  memory.toml      — Declarative. User-stated facts that are ALWAYS true:
                     name, app aliases, preferences. Small by design. Read
                     in FULL on every turn and injected unconditionally.
                     Human-editable — change a line, it takes effect
                     immediately on the next utterance. No restart needed.

Why TOML instead of JSON:
  - Comments: you can write WHY an alias exists right next to it
  - No trailing-comma traps that silently break the whole file
  - Python 3.11+ tomllib is in the standard library — zero new dependencies
  - Cleaner for the nested structure (user / aliases / preferences / facts)

File location: ~/.wavesai/memory.toml
  The file is created with a well-commented template on first run if it
  doesn't exist. Users never have to create it from scratch.

Open-source note: the template contains NO personal data. All values are
examples clearly labelled as such. When WavesAI is used by a new user on
a new machine, the file doesn't exist yet and is created fresh.

Automatic writes:
  When the user says "remember that my text editor is gedit" or
  "whenever I say discord, open vesktop", WavesAI calls
  TOOL_CALL:save_to_memory:{...} which calls PermanentMemory.set() here.
  The write is atomic (temp file + rename) so a crash mid-write can't
  corrupt the file.

Alias resolution:
  Called by the command dispatcher BEFORE running any EXECUTE_COMMAND.
  "open discord" -> dispatcher checks aliases["discord"] = "vesktop" ->
  runs vesktop instead. This is enforced at the Python level, not just
  "mentioned to the model" — the right app actually opens.
"""

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

# tomllib is stdlib from Python 3.11+; fall back to tomli (third-party)
# for older Python versions — same API, just installed separately.
try:
    import tomllib        # stdlib 3.11+
except ImportError:
    try:
        import tomli as tomllib   # pip install tomli
    except ImportError:
        tomllib = None            # handled gracefully below


_DEFAULT_TEMPLATE = """\
# WavesAI Permanent Memory
# =========================
# This file is read on EVERY turn and injected into the AI's context.
# Keep it concise — everything here costs tokens in every prompt.
#
# Edit any value and it takes effect immediately on the next utterance.
# The AI can also update this file when you ask it to remember something.
# Remove a line to make the AI forget it permanently.
#
# Format: TOML (https://toml.io)
#   - Lines starting with # are comments (ignored by the AI)
#   - String values go in double quotes: key = "value"
#   - Lists use square brackets: key = ["a", "b", "c"]

[user]
# Your name. The AI will use this when addressing you.
# name = "Your Name"

# What the AI should call you (defaults to "sir" if not set)
# preferred_address = "sir"

# Your timezone (e.g. "Asia/Kolkata", "America/New_York")
# timezone = "UTC"

# Your location (used for weather and location-aware responses)
# location = "New Delhi, India"

[aliases]
# App aliases: when you say the KEY, the AI opens/runs the VALUE.
# Example: if you use Vesktop instead of Discord:
#   "discord" = "vesktop"
#
# Example: if your text editor is gedit:
#   "text editor" = "gedit"
#   "editor" = "gedit"
#
# Example: if you use a custom terminal:
#   "terminal" = "kitty"
#   "term" = "kitty"

[preferences]
# Free-form preferences the AI should always respect.
# Example:
#   theme = "dark"
#   terminal = "kitty"
#   shell = "zsh"
#   editor = "neovim"

[facts]
# Free-form facts about you that the AI should always know.
# This is a list — add as many items as you want.
# Example:
# items = [
#   "I am a software developer",
#   "I use Arch Linux with Hyprland",
#   "I prefer concise answers over long explanations",
# ]
items = []
"""


class PermanentMemory:
    """Read, write, and query ~/.wavesai/memory.toml.

    Instance is tiny — just a path and a cached dict. Nothing in VRAM.
    Cache is invalidated on every write and never grows beyond the file size."""

    def __init__(self, path: str = None):
        self.path = Path(path or Path.home() / ".wavesai" / "memory.toml")
        self._cache: Optional[Dict] = None
        self._cache_mtime: float = 0.0
        self._ensure_file_exists()

    # ── File management ───────────────────────────────────────────────

    def _ensure_file_exists(self):
        """Create the file with a well-commented template if missing."""
        if not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(_DEFAULT_TEMPLATE, encoding="utf-8")

    def _load(self) -> Dict:
        """Load and cache the TOML file. Re-reads only when mtime changes
        so repeated calls within a single turn don't hit disk repeatedly."""
        try:
            mtime = self.path.stat().st_mtime
        except Exception:
            return {}

        if self._cache is not None and mtime == self._cache_mtime:
            return self._cache

        if tomllib is None:
            print("[PermanentMemory] Warning: tomllib/tomli not available. "
                  "Install Python 3.11+ or run: pip install tomli", file=sys.stderr)
            return {}

        try:
            with open(self.path, "rb") as f:
                data = tomllib.load(f)
            self._cache = data
            self._cache_mtime = mtime
            return data
        except Exception as e:
            print(f"[PermanentMemory] Warning: could not parse memory.toml: {e}",
                  file=sys.stderr)
            return self._cache or {}

    def _write(self, data: Dict):
        """Atomic write: serialise data -> temp file -> rename.
        A crash mid-write can never corrupt the existing file."""
        toml_str = _serialise(data)
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=self.path.parent, suffix=".tmp", prefix="memory_"
        )
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                f.write(toml_str)
            os.replace(tmp_path, self.path)
            self._cache = None   # invalidate cache so next read gets fresh data
        except Exception:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
            raise

    # ── Public read API ────────────────────────────────────────────────

    @property
    def user(self) -> Dict[str, str]:
        return self._load().get("user", {})

    @property
    def aliases(self) -> Dict[str, str]:
        return self._load().get("aliases", {})

    @property
    def preferences(self) -> Dict[str, str]:
        return self._load().get("preferences", {})

    @property
    def facts(self) -> List[str]:
        return self._load().get("facts", {}).get("items", [])

    def get(self, section: str, key: str = None) -> Any:
        """Get a value by section and optional key."""
        data = self._load()
        sec = data.get(section, {})
        if key is None:
            return sec
        return sec.get(key)

    def resolve_alias(self, term: str) -> Optional[str]:
        """Check whether 'term' matches an alias (case-insensitive).
        Returns the resolved value (e.g. 'vesktop') or None."""
        aliases = self.aliases
        lower = term.lower().strip()
        for k, v in aliases.items():
            if k.lower() == lower:
                return v
        for k, v in aliases.items():
            if k.lower() in lower:
                return v
        return None

    def resolve_command_aliases(self, command: str) -> str:
        """Substitute any known aliases into a shell command string.
        Called by the dispatcher before every EXECUTE_COMMAND so that
        the resolution happens at the Python level, not just in the prompt.

        Example:
          aliases = {"discord": "vesktop"}
          "discord --start-minimized" -> "vesktop --start-minimized"
        """
        aliases = self.aliases
        for alias_key, real_value in aliases.items():
            pattern = re.compile(r'\b' + re.escape(alias_key) + r'\b', re.IGNORECASE)
            command = pattern.sub(real_value, command)
        return command

    # ── Public write API ───────────────────────────────────────────────

    def set(self, section: str, key: str, value: Any) -> str:
        """Set a value and persist immediately. Returns a confirmation string."""
        data = self._load()
        for s in ("user", "aliases", "preferences", "facts"):
            data.setdefault(s, {})
        if section == "facts":
            items = data["facts"].setdefault("items", [])
            if isinstance(value, str) and value not in items:
                items.append(value)
            elif isinstance(value, list):
                for v in value:
                    if v not in items:
                        items.append(v)
        else:
            data.setdefault(section, {})[key] = value
        self._write(data)
        return f"Saved to permanent memory: [{section}] {key} = {value!r}"

    def remove(self, section: str, key: str) -> str:
        """Remove a key from a section."""
        data = self._load()
        sec = data.get(section, {})
        if key in sec:
            del sec[key]
            self._write(data)
            return f"Removed from permanent memory: [{section}] {key}"
        return f"Key '{key}' not found in [{section}]."

    def append_fact(self, fact: str) -> str:
        """Add a free-form fact to the facts list."""
        return self.set("facts", "items", fact)

    # ── Prompt injection ───────────────────────────────────────────────

    def build_prompt_block(self) -> str:
        """Build the PERMANENT_MEMORY block injected into every prompt.
        Returns an empty string if nothing has been configured yet."""
        data = self._load()
        parts = []

        user = data.get("user", {})
        if user:
            lines = [f"  {k}: {v}" for k, v in user.items() if v]
            if lines:
                parts.append("User profile:\n" + "\n".join(lines))

        aliases = data.get("aliases", {})
        if aliases:
            lines = [f'  When the user says "{k}" they mean "{v}"'
                     for k, v in aliases.items()]
            parts.append("App aliases (ALWAYS use the right-hand value when executing):\n"
                         + "\n".join(lines))

        prefs = data.get("preferences", {})
        if prefs:
            lines = [f"  {k}: {v}" for k, v in prefs.items() if v]
            if lines:
                parts.append("User preferences:\n" + "\n".join(lines))

        facts = data.get("facts", {}).get("items", [])
        if facts:
            parts.append("Facts about the user:\n"
                         + "\n".join(f"  - {f}" for f in facts))

        if not parts:
            return ""

        return (
            "\n\nPERMANENT_MEMORY (always read from disk, always authoritative):\n"
            + "\n\n".join(parts)
        )

    def summary(self) -> str:
        """Human-readable summary of what's currently stored."""
        data = self._load()
        lines = [f"Memory file: {self.path}", ""]

        user = data.get("user", {})
        if user:
            lines.append("[user]")
            for k, v in user.items():
                lines.append(f"  {k} = {v!r}")
            lines.append("")

        aliases = data.get("aliases", {})
        if aliases:
            lines.append("[aliases]")
            for k, v in aliases.items():
                lines.append(f'  "{k}" -> "{v}"')
            lines.append("")

        prefs = data.get("preferences", {})
        if prefs:
            lines.append("[preferences]")
            for k, v in prefs.items():
                lines.append(f"  {k} = {v!r}")
            lines.append("")

        facts = data.get("facts", {}).get("items", [])
        if facts:
            lines.append("[facts]")
            for f in facts:
                lines.append(f"  - {f}")

        if len(lines) <= 2:
            return f"Memory file: {self.path}\n(empty — nothing saved yet)"

        return "\n".join(lines)


# ── Minimal TOML serialiser ───────────────────────────────────────────

def _serialise(data: Dict) -> str:
    lines = [
        "# WavesAI Permanent Memory",
        "# Last updated by WavesAI. You can edit this file directly.",
        "# Remove a line to make the AI forget it. Comments are ignored.",
        "",
    ]

    section_order = ["user", "aliases", "preferences", "facts"]
    section_comments = {
        "user":        "# Your profile — name, address, timezone, location",
        "aliases":     '# App aliases: "what you say" = "what actually runs"',
        "preferences": "# Your preferences — theme, terminal, editor, etc.",
        "facts":       "# Free-form facts — items is a list of strings",
    }

    for section in section_order:
        if section not in data:
            continue
        sec = data[section]
        comment = section_comments.get(section, "")
        if comment:
            lines.append(comment)
        lines.append(f"[{section}]")

        if section == "facts":
            items = sec.get("items", [])
            lines.append("items = [")
            for item in items:
                lines.append(f"  {_toml_str(item)},")
            lines.append("]")
        else:
            for k, v in sec.items():
                lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
        lines.append("")

    for section, sec in data.items():
        if section not in section_order:
            lines.append(f"[{section}]")
            if isinstance(sec, dict):
                for k, v in sec.items():
                    lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
            lines.append("")

    return "\n".join(lines)


def _toml_key(k: str) -> str:
    if re.fullmatch(r'[A-Za-z0-9_-]+', k):
        return k
    return f'"{k}"'


def _toml_str(s: str) -> str:
    s = s.replace('\\', '\\\\').replace('"', '\\"')
    return f'"{s}"'


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(v)
    if isinstance(v, list):
        items = ", ".join(_toml_str(i) if isinstance(i, str) else _toml_value(i) for i in v)
        return f"[{items}]"
    return _toml_str(str(v))
