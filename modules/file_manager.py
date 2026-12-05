#!/usr/bin/env python3
"""
WavesAI File Manager — Multi-Step File Agent
=============================================

The key design: every file operation that takes a user-described filename
goes through a RESOLUTION pipeline before acting:

  Step 1 — Exact match: does the path exist as given?
  Step 2 — Stem match: list the directory, find files whose name without
            extension matches the user's term (handles "batman" → "batman.txt",
            "my_notes_2024" → "my notes 2024.txt", "config" → "config.yaml")
  Step 3 — Fuzzy name match: tokenise and score all filenames against the
            user's term (handles abbreviations, partial names, underscores vs
            spaces, numbers mixed in)
  Step 4 — Content match: for small text files still unresolved, read the
            first few lines and check if content matches what the user described
  Step 5 — Confirm: always tell the user the exact filename found and ask
            before performing any destructive or modifying action

This is why "delete batman file" correctly finds "batman.txt" instead of
emitting `rm batman` and failing silently.
"""

import datetime
import mimetypes
import os
import re
import subprocess
from pathlib import Path
from typing import Optional, List, Dict, Tuple

MAX_READ_CHARS = 12000   # ~3000 tokens
MAX_PREVIEW_CHARS = 400  # chars read for content-based identification


# ── Path utilities ─────────────────────────────────────────────────────────

def _safe_path(path_str: str) -> Optional[Path]:
    try:
        p = Path(os.path.expandvars(os.path.expanduser(path_str))).resolve()
        return p
    except Exception:
        return None


def _is_binary(path: Path) -> bool:
    try:
        with open(path, 'rb') as f:
            return b'\x00' in f.read(8192)
    except Exception:
        return False


def _human_size(size: int) -> str:
    if size > 1024 * 1024:
        return f"{size/1024/1024:.1f}MB"
    if size > 1024:
        return f"{size/1024:.1f}KB"
    return f"{size}B"


def _read_file_content(path: Path, max_chars: int = MAX_READ_CHARS) -> str:
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            content = f.read(max_chars + 1)
        truncated = len(content) > max_chars
        if truncated:
            content = content[:max_chars]
        size = path.stat().st_size
        lines = content.count('\n') + 1
        header = f"[File: {path} | {size:,} bytes | {lines} lines"
        if truncated:
            header += f" | TRUNCATED to first {max_chars:,} chars"
        header += "]\n\n"
        return header + content
    except PermissionError:
        return f"ERROR: Permission denied reading '{path}'"
    except Exception as e:
        return f"ERROR: Could not read '{path}': {e}"


# ── Filename scoring / fuzzy matching ──────────────────────────────────────

def _tokenise(name: str) -> List[str]:
    """Split a filename into meaningful tokens, stripping extension,
    underscores, hyphens, numbers as separators."""
    stem = Path(name).stem
    # Split on non-alphanumeric boundaries
    tokens = re.findall(r'[a-zA-Z]+|\d+', stem.lower())
    return [t for t in tokens if len(t) >= 2]


def _score_filename(query_tokens: List[str], filename: str) -> float:
    """Score a filename against the user's query tokens.
    Returns 0.0–1.0 where 1.0 is a perfect match.

    Scoring tiers:
      1.0  — exact stem match (batman == batman)
      0.9  — stem starts with query (bat == batman)
      0.8  — query starts with stem (batman == bat)  
      0.7+ — high token overlap
      0.4+ — some token overlap
      0.0  — no overlap
    """
    if not query_tokens:
        return 0.0

    stem = Path(filename).stem.lower()
    query_str = ' '.join(query_tokens)

    # Tier 1: exact stem match
    if stem == query_str or stem == query_str.replace(' ', '_') or stem == query_str.replace(' ', '-'):
        return 1.0

    # Tier 2: stem contains query as substring
    if query_str in stem or query_str.replace(' ', '') in stem.replace('_', '').replace('-', ''):
        return 0.9

    # Tier 3: token overlap
    file_tokens = _tokenise(filename)
    if not file_tokens:
        return 0.0

    query_set = set(query_tokens)
    file_set = set(file_tokens)

    # Any query token is a prefix of a file token or vice versa
    prefix_matches = sum(
        1 for qt in query_set
        for ft in file_set
        if ft.startswith(qt) or qt.startswith(ft)
    )

    if prefix_matches == 0:
        return 0.0

    overlap_ratio = prefix_matches / max(len(query_set), len(file_set))

    if overlap_ratio >= 0.8:
        return 0.7 + overlap_ratio * 0.1
    if overlap_ratio >= 0.4:
        return 0.4 + overlap_ratio * 0.2
    return overlap_ratio * 0.4


def _content_matches(path: Path, query_tokens: List[str]) -> float:
    """Read the first few lines of a text file and check if the content
    is relevant to the query. Returns a relevance score 0.0–1.0."""
    if _is_binary(path):
        return 0.0
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            preview = f.read(MAX_PREVIEW_CHARS).lower()
        matches = sum(1 for t in query_tokens if t in preview)
        return min(1.0, matches / max(1, len(query_tokens)))
    except Exception:
        return 0.0


# ── Core resolution pipeline ───────────────────────────────────────────────

class FileResolution:
    """Result of the file resolution pipeline."""
    __slots__ = ('path', 'confidence', 'method', 'alternatives')

    def __init__(self, path: Path, confidence: float, method: str,
                 alternatives: List[Path] = None):
        self.path = path
        self.confidence = confidence
        self.method = method
        self.alternatives = alternatives or []


def resolve_file(user_desc: str, search_dirs: List[Path] = None,
                 hint_dir: Path = None) -> Tuple[Optional[FileResolution], str]:
    """
    Multi-step file resolution pipeline.

    Returns (FileResolution, explanation_string) or (None, error_string).

    Steps:
      1. Exact path match
      2. Stem-match in hint_dir or search_dirs
      3. Fuzzy name scoring across all files in search_dirs
      4. Content-based identification for small text files
    """
    if not user_desc.strip():
        return None, "ERROR: No filename or description provided."

    # Determine search directories
    if search_dirs is None:
        search_dirs = [
            Path.home() / "Desktop",
            Path.home() / "Documents",
            Path.home() / "Downloads",
            Path.home(),
        ]
    if hint_dir and hint_dir not in search_dirs:
        search_dirs = [hint_dir] + search_dirs

    # ── Step 1: Exact path match ───────────────────────────────────────
    candidate = _safe_path(user_desc)
    if candidate and candidate.exists() and candidate.is_file():
        return FileResolution(candidate, 1.0, "exact"), ""

    # ── Prepare for fuzzy search ───────────────────────────────────────
    # Extract the meaningful part of the description
    # e.g. "batman file" → "batman", "notes from yesterday" → "notes"
    desc_clean = re.sub(r'\b(file|document|doc|text|note|folder|directory)\b',
                        '', user_desc, flags=re.I).strip()
    if not desc_clean:
        desc_clean = user_desc

    query_tokens = _tokenise(desc_clean)
    if not query_tokens:
        query_tokens = [desc_clean.lower()[:20]]

    # ── Step 2 & 3: Scan directories, score all files ─────────────────
    scored: List[Tuple[float, Path, str]] = []  # (score, path, method)

    for search_dir in search_dirs:
        if not search_dir.exists() or not search_dir.is_dir():
            continue
        try:
            for entry in search_dir.iterdir():
                if not entry.is_file():
                    continue
                if entry.name.startswith('.'):
                    continue

                name_score = _score_filename(query_tokens, entry.name)
                if name_score > 0:
                    scored.append((name_score, entry, "name"))
        except PermissionError:
            continue

    # Sort by score descending
    scored.sort(key=lambda x: x[0], reverse=True)

    # ── Step 4: Content-based identification for low-confidence matches ─
    # If top name score is poor, try reading first few lines of candidates
    CONTENT_THRESHOLD = 0.35  # below this, also check content
    if not scored or scored[0][0] < CONTENT_THRESHOLD:
        # Try content matching on text files in search dirs
        content_scored: List[Tuple[float, Path, str]] = []
        for search_dir in search_dirs:
            if not search_dir.exists():
                continue
            try:
                for entry in search_dir.iterdir():
                    if not entry.is_file():
                        continue
                    if entry.name.startswith('.'):
                        continue
                    if entry.stat().st_size > 50000:  # skip large files for speed
                        continue
                    cscore = _content_matches(entry, query_tokens)
                    if cscore > 0.3:
                        # Combine name + content score
                        name_score = _score_filename(query_tokens, entry.name)
                        combined = max(name_score, cscore * 0.8)
                        content_scored.append((combined, entry, "content"))
            except PermissionError:
                continue
        if content_scored:
            content_scored.sort(key=lambda x: x[0], reverse=True)
            scored = content_scored + scored
            scored.sort(key=lambda x: x[0], reverse=True)

    if not scored:
        dirs_searched = ', '.join(str(d) for d in search_dirs if d.exists())
        return None, (f"NO_MATCH: Could not find any file matching '{user_desc}' "
                      f"in: {dirs_searched}")

    top_score, top_path, top_method = scored[0]
    alternatives = [p for _, p, _ in scored[1:5]]

    return FileResolution(top_path, top_score, top_method, alternatives), ""


# ── FileManager ────────────────────────────────────────────────────────────

class FileManager:
    """Tool implementations for file operations."""

    def _resolve_with_hint(self, path_str: str) -> Tuple[Optional[Path], str, List[Path]]:
        """Parse path_str for a directory hint and resolve the file.
        Returns (resolved_path_or_None, error_or_empty, alternatives)."""
        # If an explicit path is given with a directory, use it as hint
        p = _safe_path(path_str)
        hint_dir = None
        if p and p.parent != p and p.parent.exists():
            hint_dir = p.parent

        resolution, error = resolve_file(path_str, hint_dir=hint_dir)
        if error:
            return None, error, []
        return resolution.path, "", resolution.alternatives

    def read_file(self, args: dict) -> str:
        path_str = args.get('path', '').strip()
        if not path_str:
            return "ERROR: 'path' argument required"

        # Try exact path first
        exact = _safe_path(path_str)
        if exact and exact.exists() and exact.is_file():
            path = exact
        else:
            # Multi-step resolution
            resolution, error = resolve_file(path_str)
            if error:
                return error
            if resolution.confidence < 0.6:
                alts = ', '.join(f"'{a.name}'" for a in resolution.alternatives[:3])
                alt_str = f" Alternatives: {alts}" if alts else ""
                return (f"CONFIRM_READ: Best match is '{resolution.path.name}' "
                        f"(confidence: {resolution.confidence:.0%}, found by {resolution.method}).{alt_str} "
                        f"Is this the file you meant?")
            path = resolution.path

        if not path.is_file():
            return f"ERROR: '{path}' is a directory. Use list_directory instead."
        if _is_binary(path):
            mime, _ = mimetypes.guess_type(str(path))
            return f"ERROR: '{path.name}' is binary ({mime or 'unknown type'}) — cannot read as text."

        start_line = args.get('start_line')
        end_line = args.get('end_line')

        if start_line or end_line:
            try:
                with open(path, 'r', encoding='utf-8', errors='replace') as f:
                    lines = f.readlines()
                s = max(0, (int(start_line) - 1) if start_line else 0)
                e = int(end_line) if end_line else len(lines)
                content = ''.join(lines[s:e])
                if len(content) > MAX_READ_CHARS:
                    content = content[:MAX_READ_CHARS] + '\n...[truncated]'
                return f"[File: {path} | Lines {s+1}-{min(e, len(lines))} of {len(lines)}]\n\n{content}"
            except Exception as e:
                return f"ERROR: Could not read lines: {e}"

        return _read_file_content(path)

    def write_file(self, args: dict) -> str:
        path_str = args.get('path', '').strip()
        content = args.get('content', '')
        mode = args.get('mode', 'write').lower()
        confirmed = args.get('confirmed', False)

        if not path_str:
            return "ERROR: 'path' argument required"
        if mode not in ('write', 'append'):
            mode = 'write'

        path = _safe_path(path_str)
        if not path:
            return f"ERROR: Invalid path '{path_str}'"

        # If path doesn't exist, check for fuzzy match to avoid creating wrong file
        if not path.exists():
            resolution, _ = resolve_file(path_str)
            if resolution and resolution.confidence >= 0.7 and not confirmed:
                return (f"CONFIRM_WRITE: Did you mean to write to '{resolution.path.name}' "
                        f"at {resolution.path}? "
                        f"Call again with confirmed=true to write there, "
                        f"or provide the full path to create a new file.")

        if path.exists() and mode == 'write' and not confirmed:
            size = path.stat().st_size
            return (f"CONFIRM_WRITE: '{path.name}' already exists ({_human_size(size)}). "
                    f"Writing will OVERWRITE it. Call again with confirmed=true to proceed.")

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, 'a' if mode == 'append' else 'w', encoding='utf-8') as f:
                f.write(content)
            size = path.stat().st_size
            action = 'Appended to' if mode == 'append' else 'Written'
            return f"SUCCESS: {action} '{path.name}' ({_human_size(size)})"
        except PermissionError:
            return f"ERROR: Permission denied writing to '{path}'"
        except Exception as e:
            return f"ERROR: Could not write to '{path}': {e}"

    def list_directory(self, args: dict) -> str:
        path_str = args.get('path', '~').strip() or '~'
        show_hidden = args.get('show_hidden', False)

        path = _safe_path(path_str)
        if not path:
            return f"ERROR: Invalid path '{path_str}'"
        if not path.exists():
            return f"ERROR: Directory not found: '{path}'"
        if not path.is_dir():
            return f"ERROR: '{path}' is a file. Use read_file instead."

        try:
            entries = sorted(path.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
            if not show_hidden:
                entries = [e for e in entries if not e.name.startswith('.')]

            lines = [f"[Directory: {path} | {len(entries)} items]\n"]
            for e in entries:
                if e.is_dir():
                    lines.append(f"  📁 {e.name}/")
                else:
                    try:
                        lines.append(f"  📄 {e.name} ({_human_size(e.stat().st_size)})")
                    except Exception:
                        lines.append(f"  📄 {e.name}")
            return '\n'.join(lines)
        except PermissionError:
            return f"ERROR: Permission denied listing '{path}'"
        except Exception as e:
            return f"ERROR: Could not list '{path}': {e}"

    def search_files(self, args: dict) -> str:
        path_str = args.get('path', '~').strip() or '~'
        pattern = args.get('pattern', '').strip()
        search_content = args.get('search_content', False)

        if not pattern:
            return "ERROR: 'pattern' argument required"

        path = _safe_path(path_str)
        if not path or not path.exists():
            return f"ERROR: Directory not found: '{path_str}'"

        try:
            if search_content:
                r = subprocess.run(
                    ['grep', '-r', '-l', '-i',
                     '--include=*.txt', '--include=*.md', '--include=*.py',
                     '--include=*.sh', '--include=*.conf', '--include=*.yaml',
                     '--include=*.json', '--include=*.toml',
                     pattern, str(path)],
                    capture_output=True, text=True, timeout=15
                )
                if r.stdout.strip():
                    results = r.stdout.strip().split('\n')[:20]
                    return f"Files containing '{pattern}' under {path}:\n" + '\n'.join(f"  {r}" for r in results)
                return f"No files containing '{pattern}' found under '{path}'"
            else:
                r = subprocess.run(
                    ['find', str(path), '-iname', f'*{pattern}*',
                     '-not', '-path', '*/.*', '-maxdepth', '8'],
                    capture_output=True, text=True, timeout=15
                )
                if r.stdout.strip():
                    matches = r.stdout.strip().split('\n')[:20]
                    return f"Files matching '{pattern}' under {path}:\n" + '\n'.join(f"  {m}" for m in matches)
                return f"No files matching '{pattern}' found under '{path}'"
        except subprocess.TimeoutExpired:
            return "ERROR: Search timed out"
        except Exception as e:
            return f"ERROR: Search failed: {e}"

    def find_file(self, args: dict) -> str:
        """Multi-step file resolution — find a file from a description.
        Returns file details and a FOUND: prefix the model can relay to the user."""
        desc = args.get('description', args.get('name', '')).strip()
        search_dir = args.get('directory', '').strip()

        if not desc:
            return "ERROR: 'description' argument required"

        hint = _safe_path(search_dir) if search_dir else None
        resolution, error = resolve_file(desc, hint_dir=hint)

        if error:
            return error

        p = resolution.path
        try:
            size = _human_size(p.stat().st_size)
        except Exception:
            size = "unknown size"

        alts = ""
        if resolution.alternatives:
            alt_names = ', '.join(f"'{a.name}'" for a in resolution.alternatives[:3])
            alts = f" Other possible matches: {alt_names}."

        confidence_desc = (
            "exact match" if resolution.confidence >= 1.0
            else "high confidence" if resolution.confidence >= 0.8
            else "possible match" if resolution.confidence >= 0.5
            else "low confidence match"
        )

        return (f"FOUND: '{p.name}' ({size}) at {p} [{confidence_desc}].{alts}")

    def delete_file(self, args: dict) -> str:
        """Delete a file with fuzzy matching.

        Returns a CONFIRM_DELETE: string with the EXACT file found.
        The confirmation is handled by WavesAI's pending_confirmation system
        in Python — not by asking the model to re-call this tool.

        Accepted args (handles all model calling conventions):
          {"description": "batman", "directory": "~/Desktop"}         ← preferred
          {"path": "~/Desktop/batman.txt"}                            ← exact path
          {"path": "~/Desktop", "description": "batman"}             ← dir + desc
          {"path": "~/Desktop", "pattern": "french revolution"}       ← dir + pattern
          {"file_type": "md"}                                         ← optional filter
        """
        path_str  = (args.get('path') or '').strip()
        desc      = (args.get('description') or args.get('pattern') or args.get('name') or '').strip()
        dir_str   = (args.get('directory') or '').strip()
        file_type = (args.get('file_type') or '').strip().lstrip('.')  # "md", "txt", etc.
        confirmed = args.get('confirmed', False)

        # ── Resolve directory and search term ─────────────────────────────
        path_as_dir = _safe_path(path_str) if path_str else None

        if path_as_dir and path_as_dir.is_file():
            # Exact file given — confirm and delete
            if not confirmed:
                size  = _human_size(path_as_dir.stat().st_size)
                mime, _ = mimetypes.guess_type(str(path_as_dir))
                return (f"CONFIRM_DELETE: Found '{path_as_dir.name}' "
                        f"({size}, {mime or path_as_dir.suffix or 'file'}) "
                        f"at {path_as_dir.parent}. Shall I delete it?")
            try:
                path_as_dir.unlink()
                return f"DELETED: '{path_as_dir.name}' has been permanently deleted."
            except PermissionError:
                return f"ERROR: Permission denied deleting '{path_as_dir}'"
            except Exception as e:
                return f"ERROR: Could not delete '{path_as_dir}': {e}"

        if path_as_dir and path_as_dir.is_dir():
            hint_dir    = path_as_dir
            search_term = desc or ""
        else:
            hint_dir    = _safe_path(dir_str) if dir_str else (
                path_as_dir.parent if path_as_dir and path_as_dir.parent != path_as_dir and path_as_dir.parent.exists() else None
            )
            search_term = desc or path_str

        if not search_term:
            return "ERROR: Provide a filename or description to delete."

        # ── Multi-step resolution ──────────────────────────────────────────
        search_dirs = [hint_dir] if hint_dir else None
        resolution, error = resolve_file(search_term, hint_dir=hint_dir, search_dirs=search_dirs)
        if error:
            return error

        found = resolution.path

        # Apply file_type filter if specified
        if file_type:
            ext = found.suffix.lstrip('.').lower()
            if ext != file_type.lower():
                # Try to find a file of the correct type
                parent = found.parent
                try:
                    candidates = [
                        f for f in parent.iterdir()
                        if f.is_file() and f.suffix.lstrip('.').lower() == file_type.lower()
                        and _score_filename(_tokenise(search_term), f.name) > 0.3
                    ]
                    if candidates:
                        found = sorted(candidates,
                                       key=lambda f: _score_filename(_tokenise(search_term), f.name),
                                       reverse=True)[0]
                    else:
                        return (f"ERROR: Found '{found.name}' but it's a .{ext} file, "
                                f"not .{file_type} as requested. "
                                f"Use list_directory to see what's available.")
                except Exception:
                    pass

        # ── Build confirmation message with full details ───────────────────
        size = _human_size(found.stat().st_size)
        mime, _ = mimetypes.guess_type(str(found))
        file_type_str = mime or (found.suffix or 'unknown type')
        confidence_note = ""
        if resolution.confidence < 1.0:
            confidence_note = f" — matched by {resolution.method} ({resolution.confidence:.0%} confidence)"
        alts_note = ""
        if resolution.alternatives:
            alt_names = ', '.join(f"'{a.name}'" for a in resolution.alternatives[:3])
            alts_note = f"\nOther files found: {alt_names}"

        if not confirmed:
            return (f"CONFIRM_DELETE: I found '{found.name}' ({size}, {file_type_str}) "
                    f"in {found.parent}{confidence_note}.{alts_note}\n"
                    f"Full path: {found}\n"
                    f"Shall I permanently delete this file?")

        try:
            found.unlink()
            return f"DELETED: '{found.name}' has been permanently deleted from {found.parent}."
        except PermissionError:
            return f"ERROR: Permission denied deleting '{found}'"
        except Exception as e:
            return f"ERROR: Could not delete '{found}': {e}"


    def file_info(self, args: dict) -> str:
        path_str = args.get('path', '').strip()
        if not path_str:
            return "ERROR: 'path' argument required"

        exact = _safe_path(path_str)
        if exact and exact.exists():
            path = exact
        else:
            resolution, error = resolve_file(path_str)
            if error:
                return error
            path = resolution.path

        try:
            stat = path.stat()
            modified = datetime.datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M')
            created = datetime.datetime.fromtimestamp(stat.st_ctime).strftime('%Y-%m-%d %H:%M')

            if path.is_file():
                size = stat.st_size
                size_str = (f"{size/1024/1024:.2f} MB" if size > 1024*1024
                            else f"{size/1024:.1f} KB" if size > 1024
                            else f"{size} bytes")
                mime, _ = mimetypes.guess_type(str(path))
                is_bin = _is_binary(path)
                return (f"File: {path}\n"
                        f"  Size: {size_str}\n"
                        f"  Type: {mime or ('binary' if is_bin else 'text')}\n"
                        f"  Modified: {modified}\n"
                        f"  Created: {created}")
            else:
                try:
                    items = len(list(path.iterdir()))
                except Exception:
                    items = '?'
                return (f"Directory: {path}\n"
                        f"  Items: {items}\n"
                        f"  Modified: {modified}\n"
                        f"  Created: {created}")
        except Exception as e:
            return f"ERROR: Could not get info for '{path}': {e}"