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
    
    def __init__(self):
        self.pacman_handler = PacmanHandler()
        self.process_detector = ProcessDetector()
    
    def smart_execute(self, user_input: str, system_context: Dict) -> Optional[str]:
        """Handle only quick, non-command replies.

        All actionable requests should be handled by the LLM (using the RAG knowledge base)
        which must respond with EXECUTE_COMMAND:[command]. This method should not keyword-route
        large command lists.
        """

        lower_input = user_input.lower().strip()

        # Time queries
        time_keywords = [
            'what time', 'what is the time', 'tell me the time', 'current time',
            "what's the time", 'time is it', 'show time'
        ]
        if any(keyword in lower_input for keyword in time_keywords):
            return f"The current time is {system_context['current_time']}, sir."

        # Quick system stats
        if lower_input in ['stats', 'quick status', 'system']:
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
            # Check if this is a background process (ends with &)
            is_background = command.strip().endswith('&')

            # If the command is a simple GUI app launch without '&', run it in background
            # so the user can continue chatting.
            cmd_stripped = command.strip()
            cmd_start = cmd_stripped.split()[0] if cmd_stripped.split() else ""
            gui_background_apps = {
                'firefox', 'chromium', 'gedit', 'code', 'libreoffice', 'waybar'
            }
            has_shell_operators = any(op in cmd_stripped for op in ['|', ';', '&&', '||', '>', '<'])
            if not is_background and cmd_start in gui_background_apps and not has_shell_operators:
                is_background = True
            
            if is_background:
                # Remove the & since we'll handle backgrounding properly
                command = command.strip().rstrip('&').strip()
                
                # Use setsid for complete detachment (most reliable method)
                full_command = f"setsid {command} >/dev/null 2>&1 </dev/null &"
                process = subprocess.Popen(
                    full_command,
                    shell=True,
                    start_new_session=True
                )
                
                return {
                    "success": True,
                    "output": f"Process started in background",
                    "error": ""
                }
            
            # For foreground commands
            if sudo and not command.startswith('sudo'):
                command = f"sudo {command}"
            
            # Check if this is an interactive command that needs user input
            interactive_commands = [
                'sudo pacman -Syu', 'sudo pacman -S', 'pacman -Syu', 'pacman -S',
                'sudo apt update', 'sudo apt upgrade', 'sudo apt install',
                'nano', 'vim', 'vi', 'emacs', 'htop', 'top', 'less', 'more',
                'sudo systemctl', 'systemctl', 'ssh', 'scp', 'rsync',
                'git commit', 'git rebase', 'git merge'
            ]
            
            is_interactive = any(cmd in command for cmd in interactive_commands)
            
            if is_interactive:
                # Check if this is a pacman command that needs special handling
                if self.pacman_handler.should_handle_command(command):
                    print(f"\n\033[1;32m[Smart Pacman]\033[0m Processing package management command...")
                    return self.pacman_handler.execute_pacman_command(command)
                else:
                    # Run other interactive commands with stall detection
                    print(f"\n\033[1;32m[Interactive]\033[0m Running command in terminal...")
                    print("\033[1;33m[Note]\033[0m You can interact with this command normally (enter passwords, make selections, etc.)")
                    
                    import select as _select
                    import time as _time
                    
                    proc = subprocess.Popen(
                        command, shell=True,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        stdin=subprocess.PIPE, text=True, bufsize=1,
                        universal_newlines=True
                    )
                    output_buf = ""
                    last_output = _time.time()
                    stall_timeout = 60
                    
                    while True:
                        readable, _, _ = _select.select([proc.stdout], [], [], 1.0)
                        if readable:
                            ln = proc.stdout.readline()
                            if not ln and proc.poll() is not None:
                                break
                            if ln:
                                print(ln, end='')  # Show output live
                                output_buf += ln
                                last_output = _time.time()
                        else:
                            if proc.poll() is not None:
                                break
                            if _time.time() - last_output >= stall_timeout:
                                print(f"\n\033[1;31m[WavesAI]\033[0m ➜ Command stalled for {stall_timeout}s with no output. Terminating...")
                                proc.terminate()
                                try:
                                    proc.wait(timeout=5)
                                except subprocess.TimeoutExpired:
                                    proc.kill()
                                    proc.wait()
                                return {
                                    "success": False,
                                    "output": output_buf,
                                    "error": f"Command stalled for {stall_timeout}s with no output",
                                    "error_analysis": {
                                        "summary": f"Command stalled — no output for {stall_timeout} seconds",
                                        "original_error": output_buf[-500:] if output_buf else "No output received",
                                        "solution": "The command may be waiting for input or blocked. Try running it manually.",
                                        "category": "stall_timeout"
                                    }
                                }
                    
                    proc.wait()
                    if proc.returncode == 0:
                        return {
                            "success": True,
                            "output": output_buf if output_buf else "Command completed successfully",
                            "error": ""
                        }
                    else:
                        return {
                            "success": False,
                            "output": output_buf,
                            "error": f"Command exited with code {proc.returncode}"
                        }
            else:
                # Non-interactive commands - capture output
                result = subprocess.run(
                    command,
                    shell=True,
                    capture_output=True,
                    text=True,
                    timeout=timeout
                )
                
                if result.returncode == 0:
                    return {
                        "success": True,
                        "output": result.stdout,
                        "error": ""
                    }
                else:
                    # Analyze error and provide intelligent solution
                    error_analyzer = get_error_analyzer()
                    error_analysis = error_analyzer.analyze_error(result.stderr, command)
                    
                    return {
                        "success": False,
                        "output": result.stdout,
                        "error": result.stderr,
                        "error_analysis": error_analysis
                    }
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "error": "Command timed out (may need user input)",
                "error_analysis": {
                    "summary": "Command timeout",
                    "solution": "The command took too long. It may require user input or be stuck.",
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
