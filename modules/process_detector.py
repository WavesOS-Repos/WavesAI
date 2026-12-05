#!/usr/bin/env python3
"""
Smart Process Detector - Intelligent process name matching
Handles common app name variations and aliases

SAFETY FIXES (found via direct testing against a real running process list):

1. Self/ancestor exclusion. The previous version matched against full
   command lines with no exclusions at all. Calling
   find_process_by_name("definitely_not_a_real_process_xyz123") — a string
   that should match NOTHING — actually matched the python3/sh/timeout
   processes running the search itself, because the search term was passed
   as a literal command-line argument to those processes and the matcher
   checked it as a raw substring of the full command line. kill_process_smart
   would then have tried to kill the very process performing the search.
   Fixed by always excluding the caller's own PID and its parent process
   chain before any matching happens — a hard floor, not a fuzzy heuristic.

2. _fuzzy_match's `if clean_text in target: return True` direction was
   backwards and dangerous: it checked whether a (typically short) process
   name was a SUBSTRING of the (often much longer) search term, which makes
   short process names trivially match almost any sufficiently long string
   by coincidence. Removed that direction entirely; kept only
   `target in clean_text` (search term found inside the process name),
   which is the safe direction.

3. Command-line fallback matching now requires a word-boundary match
   (\\bterm\\b) instead of a raw substring, so a short search term can't
   match by appearing as a fragment inside an unrelated argument.

4. kill_process_smart no longer auto-kills every match when there are
   multiple of them unless they're genuinely the same application (same
   process name) — heterogeneous matches now return a clarification instead
   of silently killing several unrelated processes.
"""

import os
import re
import subprocess
from typing import List, Dict, Optional

try:
    import psutil
except ImportError:
    psutil = None


class ProcessDetector:
    def __init__(self):
        # Common app name mappings
        self.app_aliases = {
            # Code Editors
            'windsurf': ['windsurf', 'windsurf-bin', 'windsurf.exe', 'com.codeium.windsurf'],
            'cursor': ['cursor', 'cursor-bin', 'cursor.exe', 'com.todesktop.230313mzl4w4u92'],
            'vscode': ['code', 'code-oss', 'visual-studio-code', 'com.visualstudio.code'],
            'sublime': ['sublime_text', 'subl', 'sublime-text'],
            'atom': ['atom', 'atom-beta'],

            # Browsers
            'chrome': ['chrome', 'chromium', 'google-chrome', 'chromium-browser', 'chrome-browser'],
            'firefox': ['firefox', 'firefox-esr', 'firefox-bin', 'mozilla-firefox'],
            'edge': ['microsoft-edge', 'msedge', 'edge'],
            'brave': ['brave', 'brave-browser', 'brave-bin'],
            'opera': ['opera', 'opera-stable', 'opera-beta'],

            # Communication
            'discord': ['discord', 'Discord', 'com.discordapp.Discord'],
            'slack': ['slack', 'Slack', 'com.slack.Slack'],
            'teams': ['teams', 'microsoft-teams', 'com.microsoft.Teams'],
            'zoom': ['zoom', 'ZoomLauncher', 'com.zoom.xos'],
            'telegram': ['telegram', 'telegram-desktop', 'Telegram'],
            'whatsapp': ['whatsapp', 'whatsapp-desktop', 'WhatsApp'],

            # Media
            'vlc': ['vlc', 'vlc-bin', 'org.videolan.VLC'],
            'spotify': ['spotify', 'Spotify', 'com.spotify.Client'],
            'obs': ['obs', 'obs-studio', 'com.obsproject.Studio'],
            'gimp': ['gimp', 'gimp-2.10', 'org.gimp.GIMP'],
            'blender': ['blender', 'blender-bin', 'org.blender.Blender'],

            # Development
            'docker': ['docker', 'dockerd', 'docker-desktop', 'com.docker.docker'],
            'postman': ['postman', 'Postman', 'com.getpostman.Postman'],
            'insomnia': ['insomnia', 'Insomnia', 'com.insomnia.app'],

            # System
            'terminal': ['gnome-terminal', 'konsole', 'xterm', 'kitty', 'alacritty', 'terminator'],
            'filemanager': ['nautilus', 'dolphin', 'thunar', 'pcmanfm', 'nemo'],
            'calculator': ['gnome-calculator', 'kcalc', 'galculator', 'qalculate'],

            # Games
            'steam': ['steam', 'steam-runtime', 'com.valvesoftware.Steam'],
            'minecraft': ['minecraft', 'minecraft-launcher', 'com.mojang.minecraftlauncher'],

            # Office
            'libreoffice': ['libreoffice', 'soffice.bin', 'org.libreoffice.LibreOffice'],
            'writer': ['libreoffice --writer', 'soffice.bin --writer'],
            'calc': ['libreoffice --calc', 'soffice.bin --calc'],
            'impress': ['libreoffice --impress', 'soffice.bin --impress'],

            # Note-taking
            'obsidian': ['obsidian', 'Obsidian', 'md.obsidian.Obsidian'],
            'notion': ['notion', 'Notion', 'notion-app'],
            'joplin': ['joplin', 'Joplin', '@joplinapp-desktop'],

            # Others
            'thunderbird': ['thunderbird', 'thunderbird-bin', 'org.mozilla.Thunderbird'],
            'keepass': ['keepassxc', 'keepass', 'org.keepassxc.KeePassXC'],
        }

    def _get_protected_pids(self) -> set:
        """PIDs that must NEVER be matched/killed: this process and every
        ancestor of it (the shell/wrapper that launched it, etc.). This is
        a hard safety floor, checked before any name/fuzzy matching — found
        necessary via direct testing, where a garbage search string matched
        the very process performing the search because the string appeared
        as a literal argument in that process's own command line."""
        protected = {os.getpid()}
        try:
            if psutil is not None:
                p = psutil.Process(os.getpid())
                while True:
                    parent = p.parent()
                    if parent is None:
                        break
                    protected.add(parent.pid)
                    p = parent
            else:
                pid = os.getpid()
                for _ in range(20):
                    try:
                        with open(f'/proc/{pid}/stat') as f:
                            fields = f.read().split()
                        ppid = int(fields[3])
                    except Exception:
                        break
                    if ppid <= 1 or ppid in protected:
                        break
                    protected.add(ppid)
                    pid = ppid
        except Exception:
            pass
        return protected

    def get_all_processes(self) -> List[Dict]:
        """Get all running processes with detailed info"""
        try:
            result = subprocess.run(['ps', 'aux'], capture_output=True, text=True)
            processes = []

            for line in result.stdout.split('\n')[1:]:
                if line.strip():
                    parts = line.split(None, 10)
                    if len(parts) >= 11:
                        processes.append({
                            'user': parts[0],
                            'pid': parts[1],
                            'cpu': parts[2],
                            'mem': parts[3],
                            'command': parts[10],
                            'name': parts[10].split()[0] if parts[10] else ''
                        })

            return processes
        except Exception:
            return []

    def find_process_by_name(self, app_name: str) -> List[Dict]:
        """Find processes matching the app name using smart detection.

        Matching priority (safest first):
          1. Exact match on the process name itself
          2. Process name CONTAINS the search term as a substring
          3. Command line contains the search term as a whole word
             (regex word boundary — not a raw substring, which previously
             let short terms match fragments of unrelated arguments)
          4. Fuzzy match as a last resort (see _fuzzy_match for what
             changed there)

        The calling process and its ancestors are excluded unconditionally
        before any of the above runs."""
        app_name = app_name.lower().strip()
        if not app_name:
            return []

        protected_pids = self._get_protected_pids()
        processes = [p for p in self.get_all_processes()
                     if p.get('pid', '').isdigit() and int(p['pid']) not in protected_pids]

        possible_names = self.app_aliases.get(app_name, [app_name])
        word_boundary_patterns = [re.compile(r'\b' + re.escape(n.lower()) + r'\b') for n in possible_names]

        matches = []
        seen_pids = set()

        for process in processes:
            command_lower = process['command'].lower()
            process_name = process['name'].lower()

            for possible_name, pattern in zip(possible_names, word_boundary_patterns):
                possible_name = possible_name.lower()
                matched = False

                if possible_name == process_name:
                    matched = True
                elif possible_name in process_name:
                    matched = True
                elif pattern.search(command_lower):
                    matched = True
                elif self._fuzzy_match(possible_name, process_name):
                    matched = True

                if matched and process['pid'] not in seen_pids:
                    seen_pids.add(process['pid'])
                    matches.append(process)
                    break

        return matches

    def _fuzzy_match(self, target: str, text: str) -> bool:
        """Fuzzy matching for process names.

        SAFETY NOTE: this used to also check `clean_text in target` —
        whether the (often short) process name was a substring of the
        (often much longer) search term. That direction is backwards: a
        2-3 character process name will trivially be "contained in" almost
        any sufficiently long search string by pure coincidence. Removed —
        only `target in clean_text` (the search term appearing inside the
        process name) is checked, which is the direction that actually
        means something."""
        suffixes = ['-bin', '-desktop', '.exe', '-browser', '-app']
        prefixes = ['com.', 'org.', 'md.', '@']

        clean_text = text
        for suffix in suffixes:
            clean_text = clean_text.replace(suffix, '')
        for prefix in prefixes:
            clean_text = clean_text.replace(prefix, '')

        if len(target) < 3 or len(clean_text) < 3:
            return False

        if target in clean_text:
            return True

        # Similarity check, but only between strings of comparable length —
        # zip() silently truncates to the shorter string, which previously
        # let a short garbage string score artificially high similarity
        # against the start of an unrelated longer string.
        len_ratio = min(len(target), len(clean_text)) / max(len(target), len(clean_text))
        if len_ratio < 0.6:
            return False

        common_chars = sum(1 for a, b in zip(target, clean_text) if a == b)
        similarity = common_chars / max(len(target), len(clean_text))
        return similarity >= 0.75

    def kill_process_smart(self, app_name: str) -> Dict:
        """Smart process killing with detailed feedback.

        Multiple matches are only auto-killed if they're genuinely the same
        application (identical process name, e.g. several chrome renderer
        processes) — heterogeneous matches return a clarification instead
        of silently killing several possibly-unrelated processes."""
        matches = self.find_process_by_name(app_name)

        if not matches:
            alternative_matches = self._search_alternative_patterns(app_name)
            if alternative_matches:
                matches = alternative_matches
            else:
                return {
                    'success': False,
                    'message': f"No running processes found for '{app_name}'. Try 'ps aux | grep {app_name}' to see all processes.",
                    'matches': []
                }

        distinct_names = {m['name'] for m in matches}

        if len(matches) == 1:
            process = matches[0]
            return self._kill_single(process, app_name)

        if len(distinct_names) > 1:
            descriptions = [f"{m['name']} (PID: {m['pid']})" for m in matches[:6]]
            return {
                'success': False,
                'message': (f"Found {len(matches)} different processes matching '{app_name}': "
                             f"{', '.join(descriptions)}. Which one did you mean?"),
                'matches': matches
            }

        killed, failed = [], []
        for process in matches:
            result = self._kill_single(process, app_name)
            (killed if result['success'] else failed).append(process)

        if killed and not failed:
            return {
                'success': True,
                'message': f"Killed {len(killed)} {app_name} process(es): {', '.join(p['pid'] for p in killed)}",
                'matches': matches
            }
        elif killed and failed:
            return {
                'success': True,
                'message': f"Killed {len(killed)} {app_name} process(es), failed to kill {len(failed)}",
                'matches': matches
            }
        else:
            return {
                'success': False,
                'message': f"Failed to kill any {app_name} processes. Permission denied or processes not found.",
                'matches': matches
            }

    def _kill_single(self, process: Dict, app_name: str) -> Dict:
        try:
            subprocess.run(['kill', process['pid']], check=True)
            return {
                'success': True,
                'message': f"Killed {app_name} (PID: {process['pid']}, Command: {process['name']})",
                'matches': [process]
            }
        except subprocess.CalledProcessError:
            try:
                subprocess.run(['kill', '-9', process['pid']], check=True)
                return {
                    'success': True,
                    'message': f"Force killed {app_name} (PID: {process['pid']}, Command: {process['name']})",
                    'matches': [process]
                }
            except subprocess.CalledProcessError:
                return {
                    'success': False,
                    'message': f"Failed to kill {app_name} (PID: {process['pid']}). Permission denied or process not found.",
                    'matches': [process]
                }

    def _search_alternative_patterns(self, app_name: str) -> List[Dict]:
        """Search for processes using alternative patterns — same
        protections as find_process_by_name: exclude the caller and use a
        word-boundary match, not a raw substring of the whole command line."""
        protected_pids = self._get_protected_pids()
        processes = [p for p in self.get_all_processes()
                     if p.get('pid', '').isdigit() and int(p['pid']) not in protected_pids]
        matches = []

        pattern = re.compile(r'\b' + re.escape(app_name.lower()) + r'\b')
        for process in processes:
            if pattern.search(process['command'].lower()):
                matches.append(process)

        return matches

    def list_processes_for_app(self, app_name: str) -> List[Dict]:
        """List all processes related to an app"""
        return self.find_process_by_name(app_name)
