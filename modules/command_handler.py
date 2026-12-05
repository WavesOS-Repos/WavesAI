#!/usr/bin/env python3
"""
WavesAI Command Handler Module
Handles command parsing, execution, and quick responses
"""

import os
import subprocess
from typing import Optional, Dict
from .pacman_handler import PacmanHandler
from .process_detector import ProcessDetector
from .error_analyzer import get_error_analyzer


class CommandHandler:
    """Handles command parsing and execution"""
    
    # Defined once, used by both is_quick_query() and smart_execute() so the
    # keyword lists can't drift apart between the cheap check and the real one.
    _TIME_KEYWORDS = [
        'what time', 'what is the time', 'tell me the time', 'current time',
        "what's the time", 'time is it', 'show time'
    ]
    _STATS_PHRASES = ['stats', 'quick status', 'system']

    def __init__(self):
        self.pacman_handler = PacmanHandler()
        self.process_detector = ProcessDetector()
        self.timeout = 30  # seconds — was missing, caused every execute_command to crash

    def is_quick_query(self, user_input: str) -> bool:
        """Cheap pre-check (pure string matching, no psutil/system calls) so
        callers can decide whether it's even worth fetching system context at
        all before calling smart_execute(). get_system_context() blocks for a
        full second (psutil.cpu_percent(interval=1)) — paying that cost on
        every single utterance just to check "is this a time query" would add
        up to 2s of dead latency per turn (once here, once again inside
        generate_response's own system-status fetch) for the ~95%+ of
        requests that aren't time/stats queries at all."""
        lower_input = user_input.lower().strip()
        if any(keyword in lower_input for keyword in self._TIME_KEYWORDS):
            return True
        if lower_input in self._STATS_PHRASES:
            return True
        return False

    def smart_execute(self, user_input: str, system_context: Dict) -> Optional[str]:
        """Handle only quick, non-command replies.

        All actionable requests should be handled by the LLM (using the RAG knowledge base)
        which must respond with EXECUTE_COMMAND:[command]. This method should not keyword-route
        large command lists.
        """

        lower_input = user_input.lower().strip()

        # Time queries
        if any(keyword in lower_input for keyword in self._TIME_KEYWORDS):
            return f"The current time is {system_context['current_time']}, sir."

        # Quick system stats
        if lower_input in self._STATS_PHRASES:
            return f"System Status: CPU {system_context['cpu_usage']}, RAM {system_context['ram_usage']}, {system_context['gpu_info']}"

        return None  # Let the LLM decide and propose commands
    
    def _handle_open_command(self, lower_input: str) -> str:
        """Handle open application command"""
        app_command = lower_input.replace('open ', '').strip()
        
        # Handle "open X in Y" pattern (e.g., "open nvim in kitty")
        if ' in ' in app_command:
            parts = app_command.split(' in ')
            inner_app = parts[0].strip()
            terminal = parts[1].strip()
            
            # Check if terminal exists
            check = subprocess.run(f"which {terminal}", shell=True, capture_output=True, text=True)
            if check.returncode == 0:
                subprocess.Popen(f"{terminal} -e {inner_app}", shell=True, 
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return f"Opening {inner_app} in {terminal}, sir."
            else:
                return f"Terminal '{terminal}' is not installed."
        
        # Simple app opening - extract just the app name
        app = app_command.split()[0]
        check = subprocess.run(f"which {app}", shell=True, capture_output=True, text=True)
        if check.returncode == 0:
            subprocess.Popen(app, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"Opening {app}, sir."
        else:
            return f"Application '{app}' is not installed, sir. Would you like me to install it?"
    
    def _handle_close_command(self, lower_input: str) -> str:
        """Handle close/kill application command with smart process detection"""
        app = lower_input.replace('close ', '').replace('kill ', '').replace(' app', '').strip()
        
        # Use smart process detector
        result = self.process_detector.kill_process_smart(app)
        
        if result['success']:
            return result['message']
        else:
            # Show what processes were found (if any) to help user
            if result['matches']:
                process_info = []
                for match in result['matches'][:3]:  # Show first 3 matches
                    process_info.append(f"{match['name']} (PID: {match['pid']})")
                
                return f"Found {len(result['matches'])} processes for '{app}' but couldn't kill them: {', '.join(process_info)}. Try with sudo or check permissions."
            else:
                return result['message']
    
    def _handle_launch_command(self, lower_input: str) -> str:
        """Handle launch/run application command"""
        app = lower_input.replace('launch ', '').replace('run ', '').strip()
        check = subprocess.run(f"which {app}", shell=True, capture_output=True, text=True)
        if check.returncode == 0:
            subprocess.Popen(app, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"Launching {app}, sir."
        else:
            return f"'{app}' is not found. Shall I search for it?"
    
    def is_safe_command(self, command: str) -> bool:
        """Check if command is safe to auto-execute"""
        safe_commands = [
            'touch', 'mkdir', 'ls', 'cat', 'echo', 'pwd', 'date',
            'cp', 'mv', 'which', 'find', 'grep', 'nano', 'vim',
            'gedit', 'code', 'firefox', 'chromium', 'kitty'
        ]
        
        dangerous_patterns = ['rm -rf', 'sudo', 'dd', 'mkfs', 'chmod 777', 'chown']
        
        # Check if starts with safe command
        cmd_start = command.split()[0] if command.split() else ""
        
        # Check for dangerous patterns
        for pattern in dangerous_patterns:
            if pattern in command:
                return False
        
        # Check if it's a safe command or app launch
        return any(command.startswith(safe) for safe in safe_commands) or '&' in command
    
    def execute_command(self, command: str, sudo: bool = False, timeout: int = 30) -> Dict:
        """Execute shell command with safety checks"""
        dangerous_commands = ['rm -rf /', 'mkfs', 'dd if=', ':(){:|:&};:', 'chmod -R 777 /', '> /dev/sda']
        
        for dangerous in dangerous_commands:
            if dangerous in command:
                return {"success": False, "error": "Dangerous command blocked for safety"}
        
        try:
            # ── Pacman write operations → PacmanHandler ─────────────────
            # should_handle_command() returns True ONLY for write ops
            # (-S, -Syu, -R, -U). Read-only ops (-Ss, -Si, -Q*, -F*)
            # return False and fall through to the normal path below.
            if 'pacman' in command and self.pacman_handler.should_handle_command(command):
                return self.pacman_handler.execute_pacman_command(command)

            # ── Background processes (trailing &) ────────────────────────
            is_background = command.strip().endswith('&')
            if is_background:
                command_to_run = command.strip().rstrip('&').strip()
                process = subprocess.Popen(
                    command_to_run, shell=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL, start_new_session=True
                )
                return {
                    "success": True,
                    "output": "Process started in background",
                    "pid": process.pid,
                    "error": ""
                }

            # ── Normal command execution ──────────────────────────────────
            result = subprocess.run(
                command, shell=True, capture_output=True,
                text=True, timeout=self.timeout,
                stdin=subprocess.DEVNULL
            )
            output = result.stdout.strip()
            stderr = result.stderr.strip()
            combined = (output + ("\n" + stderr if stderr else "")).strip()

            if result.returncode == 0:
                return {
                    "success": True,
                    "output": combined,
                    "error": ""
                }
            else:
                # returncode != 0 but some commands use this for valid
                # "not found" answers (e.g. pacman -Q exits 1 when pkg
                # not installed — that's informational, not a failure).
                # Callers decide whether to treat this as an error.
                error_analyzer = get_error_analyzer()
                error_analysis = error_analyzer.analyze_error(combined or stderr, command)
                return {
                    "success": False,
                    "output": combined,
                    "error": stderr or combined,
                    "returncode": result.returncode,
                    "error_analysis": error_analysis
                }

        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "output": "",
                "error": f"Command timed out after {self.timeout}s",
                "error_analysis": {
                    "summary": "Command timed out",
                    "original_error": f"Timeout after {self.timeout}s",
                    "solution": "Try increasing timeout or breaking into smaller steps.",
                    "category": "timeout"
                }
            }

        except Exception as e:
            error_analyzer = get_error_analyzer()
            error_analysis = error_analyzer.analyze_error(str(e), command)
            return {
                "success": False,
                "error": str(e),
                "error_analysis": error_analysis
            }