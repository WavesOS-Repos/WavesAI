#!/usr/bin/env python3
"""
Pacman Handler — correct interactive pacman execution for WavesAI

Root cause of the original hang:
  subprocess.Popen(..., stdin=subprocess.PIPE) meant sudo's password prompt
  was sent to the Python pipe, not the real terminal. The user typed their
  password into the terminal but it went nowhere — the pipe was waiting.
  The process hung forever.

Fix:
  stdin=None  — inherits the real terminal, sudo password prompt works.
  --noconfirm — we show our own Y/n prompt BEFORE running, so pacman
                itself doesn't need to ask. Appended at END of command.
  No preview subprocess — packages parsed directly from the command string
                          so there's no FileNotFoundError on non-Arch systems.
"""

import re
import subprocess
import time
from typing import Dict, List, Optional


class PacmanHandler:
    def __init__(self):
        self.verbose_patterns = [
            r':: Synchronizing package databases\.\.\.',
            r'.* is up to date',
            r':: Starting full system upgrade\.\.\.',
            r'resolving dependencies\.\.\.',
            r'looking for conflicting packages\.\.\.',
            r'\(\d+/\d+\) (checking|loading|upgrading|installing|removing).*',
            r':: Processing package changes\.\.\.',
            r':: Running post-transaction hooks\.\.\.',
            r'\(\d+/\d+\) (Reloading|Updating|Arming).*',
        ]

    def should_handle_command(self, command: str) -> bool:
        """Return True only for WRITE operations that need the interactive
        confirmation prompt (install, remove, upgrade, local install).
        Read-only operations (-Ss, -Si, -Q*, -F*, -V, -h) must NOT be routed
        here — they should run directly via execute_command with no sudo and
        no Y/n prompt."""
        # Only these write operations get the interactive handler
        write_ops = [
            'pacman -S ',   # install (space after -S to avoid matching -Ss -Si etc)
            'pacman -Sy',   # sync + install / upgrade
            'pacman -Su',   # upgrade
            'pacman -R',    # remove
            'pacman -U',    # install local package
            'pacman -D',    # set install reason (write operation)
        ]
        # Explicitly exclude read-only ops that contain -S but are not writes
        read_only = [
            'pacman -Ss',   # search
            'pacman -Si',   # info
            'pacman -Sw',   # download only
            'pacman -Sg',   # list groups
            'pacman -Sl',   # list repo packages
            'pacman -Sc',   # clean cache (handled separately — dangerous)
            'pacman -Scc',  # clean all cache
        ]
        for ro in read_only:
            if ro in command:
                return False
        return any(op in command for op in write_ops)

    def filter_verbose_output(self, output: str) -> str:
        """Keep only meaningful lines — errors, warnings, package names, sizes."""
        # These are verbose pacman progress lines that should always be filtered
        verbose_exact = {
            'resolving dependencies...',
            'looking for conflicting packages...',
        }
        keep_keywords = [
            'Packages (',
            'Total Installed Size:',
            'Net Upgrade Size:',
            'Total Download Size:',
            'warning:',
            'error:',
            'failed',
            'conflicts with',      # precise — not just 'conflict'
            'conflict:',           # precise — not just 'conflict'
            'replacing ',
            'exists on filesystem',
            'required by',
            'optional dependency',
            'dependency cycle',
        ]
        lines = output.split('\n')
        filtered = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            # Always drop known verbose exact lines first
            if stripped.lower() in verbose_exact:
                continue
            # Check verbose patterns
            is_verbose = any(re.match(p, stripped) for p in self.verbose_patterns)
            if not is_verbose:
                filtered.append(line)
            elif any(kw in line for kw in keep_keywords):
                filtered.append(line)
        return '\n'.join(filtered).strip()

    def _parse_packages_from_command(self, command: str) -> List[str]:
        """Extract package names directly from the command string.
        No subprocess call — works without pacman installed (e.g. in tests)."""
        # Remove sudo, pacman, flags, --noconfirm
        parts = command.replace('sudo', '').strip().split()
        packages = []
        skip_next = False
        for part in parts:
            if skip_next:
                skip_next = False
                continue
            if part == 'pacman':
                continue
            if part.startswith('-'):
                # Flag that takes a value (e.g. --config /etc/pacman.conf)
                if part in ('--config', '--root', '--dbpath', '--cachedir',
                            '--logfile', '--gpgdir', '--hookdir'):
                    skip_next = True
                continue
            if part == '--noconfirm' or part == '--noprogressbar':
                continue
            packages.append(part)
        return packages

    def _determine_action(self, command: str) -> str:
        """Determine the pacman operation from the command string."""
        if any(op in command for op in ('-Syu', '-Su', '-Sy')):
            return 'upgrade'
        if '-S ' in command or command.strip().endswith(' -S'):
            return 'install'
        if '-R' in command:
            return 'remove'
        if '-U' in command:
            return 'install_local'
        return 'unknown'

    def _add_noconfirm(self, command: str) -> str:
        """Append --noconfirm at the END of the command if not already present.
        Never inject mid-string — that puts it between the flag and package names
        which makes pacman treat --noconfirm as a package name."""
        if '--noconfirm' not in command:
            command = command.rstrip() + ' --noconfirm'
        return command

    def execute_pacman_command(self, command: str, stall_timeout: int = 120) -> Dict:
        """Execute a pacman command with correct TTY handling.

        Flow:
          1. Parse command to show a friendly confirmation prompt (no subprocess).
          2. User confirms Y/n interactively.
          3. Run real command with stdin=None (real TTY for sudo password)
             and --noconfirm appended at the end (so pacman doesn't re-ask).
          4. Capture and return output for conversational narration.
        """
        command = ' '.join(command.split())  # normalize whitespace
        if not command.startswith('sudo') and 'pacman' in command:
            command = 'sudo ' + command

        action = self._determine_action(command)
        packages = self._parse_packages_from_command(command)

        # ── Step 1: Show confirmation prompt ──────────────────────────────
        action_word = {
            'install': 'installation',
            'remove': 'removal',
            'upgrade': 'full system upgrade',
            'install_local': 'local package installation',
        }.get(action, 'operation')

        print()
        if packages and action != 'upgrade':
            pkg_display = ', '.join(packages[:6])
            if len(packages) > 6:
                pkg_display += f' and {len(packages) - 6} more'
            print(f"\033[1;35m[WavesAI]\033[0m Proceed with {action_word}?")
            print(f"  Packages: {pkg_display}")
        else:
            print(f"\033[1;35m[WavesAI]\033[0m Proceed with {action_word}?")

        try:
            choice = input("  Proceed? [Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return {"success": False, "output": "", "error": "Cancelled."}

        if choice not in ('', 'y', 'yes'):
            return {"success": False, "output": "Operation cancelled by user.", "error": ""}

        # ── Step 2: Build final command ────────────────────────────────────
        final_cmd = self._add_noconfirm(command)
        print(f"\n\033[1;32m[Pacman]\033[0m {final_cmd}\n")

        # ── Step 3: Run with real TTY for sudo ────────────────────────────
        try:
            process = subprocess.Popen(
                final_cmd,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=None,       # ← real TTY: sudo password prompt works
                text=True,
                bufsize=1,
            )

            output_buffer = ""
            last_output_time = time.time()

            while True:
                line = process.stdout.readline()

                if not line:
                    if process.poll() is not None:
                        break
                    # Stall detection
                    if time.time() - last_output_time > stall_timeout:
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                        return {
                            "success": False,
                            "output": output_buffer,
                            "error": f"Command stalled for {stall_timeout}s with no output.",
                            "error_analysis": {
                                "summary": "Command stalled",
                                "original_error": output_buffer[-300:] or "No output",
                                "solution": "Check your internet connection or try manually.",
                                "category": "stall_timeout",
                            }
                        }
                    time.sleep(0.05)
                    continue

                last_output_time = time.time()
                print(line, end='', flush=True)  # live output
                output_buffer += line

            process.wait()

            filtered = self.filter_verbose_output(output_buffer)

            if process.returncode == 0:
                return {
                    "success": True,
                    "output": filtered or "Operation completed successfully.",
                    "error": "",
                }
            else:
                error_text = (filtered or output_buffer.strip())[-1000:]
                return {
                    "success": False,
                    "output": filtered,
                    "error": error_text,
                    "error_analysis": {
                        "summary": "Pacman operation failed",
                        "original_error": error_text,
                        "solution": "Review the output above for details.",
                        "category": "pacman_error",
                    }
                }

        except Exception as e:
            return {
                "success": False,
                "output": "",
                "error": str(e),
            }
