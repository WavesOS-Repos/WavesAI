#!/usr/bin/env python3
"""
WavesAI Tool Registry
======================
Single source of truth for "what can WavesAI actually do" — and now also
the schema definitions used to VALIDATE real tool calls, not just describe
them in prose.

Two action mechanisms exist side by side, on purpose:

  EXECUTE_COMMAND:<shell command>   — universal escape hatch for arbitrary
                                       shell commands. Proven, simple,
                                       unchanged from earlier in this build.
  WRITE_TO_FILE:<path>\\n<content>   — file creation. Also unchanged.
  TOOL_CALL:<tool_name>:<json args> — NEW. Structured calls to specific,
                                       validated, dedicated tools (process
                                       control with fuzzy name matching,
                                       package management, weather, search,
                                       news, system stats, IP, services).
                                       wavesai.py's call_tool() validates
                                       the tool name and required args
                                       against the schemas below before
                                       dispatching to a real Python handler.

Why not force every action through TOOL_CALL? Because EXECUTE_COMMAND
already reliably covers the long tail (every command in knowledge/commands/)
and forcing a JSON wrapper around "run df -h" adds formatting risk for a 3B
model with no real benefit. TOOL_CALL exists specifically for the handful of
operations that benefit from custom logic the model shouldn't have to get
right unaided — fuzzy process-name matching, confirmation-aware package
ops, structured weather/search/news fetching, formatted system stats.

Why not GBNF grammar-constrained generation to force valid TOOL_CALL JSON?
That would need to be tested against the actual model on the actual GPU to
trust, which isn't possible from here — a subtly wrong grammar can silently
break generation entirely. This uses the same text-protocol mechanism
already proven reliable for EXECUTE_COMMAND/WRITE_TO_FILE across this whole
build, reinforced by concrete examples in the system prompt and knowledge
base — the same lever already shown to work, not an unverified one.

Why not keyword-triggered search/weather/news like before? Because that
meant code decided for the model, before the model ever ran, whether to
search — the opposite of agentic behavior. The model now decides via
TOOL_CALL, the same way it already decides when to use EXECUTE_COMMAND.
"""

from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional


@dataclass
class ToolParam:
    name: str
    type: str            # "string" | "number" | "boolean"
    required: bool = True
    description: str = ""


@dataclass
class Tool:
    name: str
    category: str
    description: str
    example_request: str
    example_action: str
    safety: str = "safe"          # "safe" | "confirm" (dangerous, needs code)
    notes: str = ""
    params: List[ToolParam] = field(default_factory=list)   # empty = no args
    is_tool_call: bool = False    # True = dispatched via TOOL_CALL:


TOOLS: List[Tool] = [
    # ── System information ──────────────────────────────────────────────
    Tool(
        name="system_stats",
        category="System",
        description="Basic CPU/RAM/disk/GPU stats are already in CURRENT SYSTEM STATUS above — "
                     "answer simple checks directly, no tool call needed.",
        example_request="how's my system doing / what's my CPU temp",
        example_action="Answer directly from context above.",
        is_tool_call=False,
    ),
    Tool(
        name="get_system_stats",
        category="System",
        description="Fetch a fresh, more detailed system report (CPU, RAM, disk, GPU, top "
                     "processes, alerts) — use when the basic status above isn't detailed enough.",
        example_request="give me a full system report / what's eating my CPU",
        example_action='TOOL_CALL:get_system_stats:{}',
        is_tool_call=True,
        params=[],
    ),
    Tool(
        name="get_ip_address",
        category="System",
        description="The machine's public or local IP address.",
        example_request="what's my ip / what's my local ip",
        example_action='TOOL_CALL:get_ip_address:{"kind": "public"}',
        is_tool_call=True,
        params=[ToolParam("kind", "string", False, "'public' or 'local', defaults to public")],
    ),
    Tool(
        name="manage_service",
        category="System",
        description="Start, stop, restart, or check the status of a systemd service.",
        example_request="restart the network service / is bluetooth running",
        example_action='TOOL_CALL:manage_service:{"service": "NetworkManager", "action": "restart"}',
        is_tool_call=True,
        params=[
            ToolParam("service", "string", True, "Systemd unit name"),
            ToolParam("action", "string", True, "One of: start, stop, restart, status"),
        ],
    ),
    Tool(
        name="check_disk_usage",
        category="System",
        description="Disk space usage, overall or for a specific path.",
        example_request="how much disk space do I have / check the size of my home folder",
        example_action='TOOL_CALL:check_disk_usage:{"path": null}',
        is_tool_call=True,
        params=[ToolParam("path", "string", False, "Path to check, or omit/null for overall usage")],
    ),
    # ── Process control ─────────────────────────────────────────────────
    Tool(
        name="kill_process",
        category="Process",
        description="Find and terminate a running app by name, with fuzzy matching across common "
                     "aliases (e.g. 'chrome' matches chromium/google-chrome; 'discord' matches "
                     "the real discord binary name automatically).",
        example_request="close discord / kill chrome / stop spotify",
        example_action='TOOL_CALL:kill_process:{"name": "discord"}',
        is_tool_call=True,
        params=[ToolParam("name", "string", True, "App name as the user said it")],
    ),
    Tool(
        name="find_process",
        category="Process",
        description="Check whether an app is currently running, without killing it.",
        example_request="is spotify running / check if discord is open",
        example_action='TOOL_CALL:find_process:{"name": "spotify"}',
        is_tool_call=True,
        params=[ToolParam("name", "string", True, "App name to search for")],
    ),
    # ── File management ───────────────────────────────────────────────────
    Tool(
        name="read_file",
        category="Files",
        description="Read the contents of any text file — notes, configs, scripts, logs, "
                     "markdown, code. Supports line ranges for large files. Binary files "
                     "are detected and rejected cleanly.",
        example_request="read my notes.txt / show me the contents of config.yaml / "
                        "what does my bashrc say / summarise this log file",
        example_action='TOOL_CALL:read_file:{"path": "~/notes.txt"}',
        is_tool_call=True,
        params=[
            ToolParam("path", "string", True, "File path, supports ~ and env vars"),
            ToolParam("start_line", "number", False, "First line to read (1-indexed)"),
            ToolParam("end_line", "number", False, "Last line to read"),
        ],
    ),
    Tool(
        name="write_file",
        category="Files",
        description="Write or append content to a file. Creates parent directories "
                     "automatically. Use mode='append' to add to an existing file.",
        example_request="create a file called todo.txt with my tasks / append this to my notes",
        example_action='TOOL_CALL:write_file:{"path": "~/todo.txt", "content": "Buy milk", "mode": "write"}',
        is_tool_call=True,
        params=[
            ToolParam("path", "string", True, "File path"),
            ToolParam("content", "string", True, "Content to write"),
            ToolParam("mode", "string", False, "'write' (default, overwrites) or 'append'"),
        ],
    ),
    Tool(
        name="list_directory",
        category="Files",
        description="List the contents of a directory with file sizes and types.",
        example_request="what's in my Downloads folder / list my home directory / "
                        "show me the files in ~/projects",
        example_action='TOOL_CALL:list_directory:{"path": "~/Downloads"}',
        is_tool_call=True,
        params=[
            ToolParam("path", "string", False, "Directory path (default: ~)"),
            ToolParam("show_hidden", "boolean", False, "Include hidden files (default: false)"),
        ],
    ),
    Tool(
        name="search_files",
        category="Files",
        description="Search for files by name or search inside files for text. "
                     "Use search_content=true to grep inside files.",
        example_request="find files named config / search for 'TODO' in my code / "
                        "where did I save that pdf",
        example_action='TOOL_CALL:search_files:{"path": "~", "pattern": "todo", "search_content": false}',
        is_tool_call=True,
        params=[
            ToolParam("path", "string", False, "Directory to search (default: ~)"),
            ToolParam("pattern", "string", True, "Filename pattern or text to search for"),
            ToolParam("search_content", "boolean", False, "If true, search inside files for the pattern"),
        ],
    ),
    Tool(
        name="find_file",
        category="Files",
        description="Find a file from a natural language description using multi-step "
                     "resolution: exact match → stem match → fuzzy name scoring → "
                     "content-based identification. Use this when the user describes "
                     "a file loosely ('my batman notes', 'the config file', 'that script "
                     "I wrote yesterday'). Returns FOUND: with exact path and confidence.",
        example_request="find my batman file / where is the project config / find that note about docker",
        example_action='TOOL_CALL:find_file:{"description": "batman", "directory": "~/Desktop"}',
        is_tool_call=True,
        params=[
            ToolParam("description", "string", True, "Natural language description of the file"),
            ToolParam("directory", "string", False, "Directory to search (default: Desktop, Documents, Downloads, home)"),
        ],
    ),
    Tool(
        name="delete_file",
        category="Files",
        description="Delete a file safely with fuzzy name matching and confirmation. "
                     "Always asks CONFIRM_DELETE: before deleting — relay that to the user, "
                     "then call again with confirmed=true on yes. "
                     "IMPORTANT: pass 'description' for the filename, optionally 'directory' "
                     "for where to look. Do NOT pass the directory as 'path' — that confuses "
                     "the tool. Examples: "
                     "delete 'french revolution file in Desktop' → "
                     "description='french revolution' directory='~/Desktop'. "
                     "delete 'batman.txt' → path='~/Desktop/batman.txt'. "
                     "Never use EXECUTE_COMMAND:rm for deletion.",
        example_request="delete the french revolution file / remove batman.txt / "
                        "delete my notes file from Documents",
        example_action='TOOL_CALL:delete_file:{"description": "french revolution", "directory": "~/Desktop"}',
        is_tool_call=True,
        params=[
            ToolParam("description", "string", False, "Filename or description (use this when path is approximate)"),
            ToolParam("path", "string", False, "Exact file path if known (e.g. ~/Desktop/batman.txt)"),
            ToolParam("directory", "string", False, "Directory to search in (e.g. ~/Desktop)"),
            ToolParam("file_type", "string", False, "Optional file extension filter: 'md', 'txt', 'py', etc."),
            ToolParam("confirmed", "boolean", False, "Set true after user confirms deletion"),
        ],
    ),
    Tool(
        name="file_info",
        category="Files",
        description="Get metadata about a file or directory — size, type, modified date.",
        example_request="how big is that file / when was this modified / what type is this",
        example_action='TOOL_CALL:file_info:{"path": "~/Downloads/archive.zip"}',
        is_tool_call=True,
        params=[ToolParam("path", "string", True, "File or directory path")],
    ),
    # ── Reminders and calendar ─────────────────────────────────────────────
    Tool(
        name="set_reminder",
        category="Reminders",
        description="Set a reminder that fires at a specific time and is spoken aloud. "
                     "Supports one-off and recurring reminders. Survives restarts. "
                     "Time formats: 'in 10 minutes', 'at 9pm', 'tomorrow at 3pm', "
                     "'next monday at 9am'. "
                     "Recurrence: 'every day at 8am', 'every monday at 9am', "
                     "'every hour', 'every 30 minutes', 'every weekday at 9am'.",
        example_request="remind me to take medicine at 9pm / set a reminder for my meeting "
                        "tomorrow at 2pm / remind me every day at 8am to drink water / "
                        "remind me in 20 minutes to check the oven",
        example_action='TOOL_CALL:set_reminder:{"message": "take medicine", "when": "at 9pm"}',
        is_tool_call=True,
        params=[
            ToolParam("message", "string", True, "What to remind the user about"),
            ToolParam("when", "string", False, "When to fire: 'in 10 minutes', 'at 9pm', 'tomorrow at 3pm'"),
            ToolParam("recurrence", "string", False, "Optional: 'every day at 8am', 'every monday at 9am', 'every hour'"),
        ],
    ),
    Tool(
        name="list_reminders",
        category="Reminders",
        description="List all pending reminders with their times and IDs.",
        example_request="what reminders do I have / show my upcoming reminders / "
                        "what have I asked you to remind me about",
        example_action='TOOL_CALL:list_reminders:{}',
        is_tool_call=True,
        params=[],
    ),
    Tool(
        name="cancel_reminder",
        category="Reminders",
        description="Cancel a pending reminder by its ID (shown in list_reminders).",
        example_request="cancel reminder 3 / remove that reminder / cancel the medicine reminder",
        example_action='TOOL_CALL:cancel_reminder:{"id": 3}',
        is_tool_call=True,
        params=[ToolParam("id", "number", True, "Reminder ID from list_reminders")],
    ),
    # ── Package management (Arch Linux) — complete pacman coverage ────────
    #
    # WRITE operations (need sudo + confirmation prompt):
    #   install_package  → pacman -S <pkg>
    #   remove_package   → pacman -R/-Rs/-Rns <pkg>
    #   update_system    → pacman -Syu
    #
    # READ-ONLY operations (no sudo, no confirmation, direct execute_command):
    #   search_package   → pacman -Ss <query>
    #   query_package    → pacman -Q/-Qs/-Qi/-Ql/-Qo/-Qe/-Qd/-Qdt/-Qm/-Qk
    #   package_info     → pacman -Si <pkg>  (repo info, not installed)
    #   package_files    → pacman -Fs/-Fl/-Fo/-Fy  (file database)
    #
    # For anything else (pacman -Sw, -Sg, -Sl, -Sc, -D, -V, -h) use
    # EXECUTE_COMMAND:pacman <flags> directly.
    Tool(
        name="install_package",
        category="Packages",
        description="Install one or more Arch Linux packages (pacman -S). Shows package "
                     "list and size, asks for confirmation before running with sudo.",
        example_request="install htop / install vim and neovim / get me firefox",
        example_action='TOOL_CALL:install_package:{"package": "htop"}',
        is_tool_call=True,
        params=[ToolParam("package", "string", True, "Package name or space-separated list")],
    ),
    Tool(
        name="remove_package",
        category="Packages",
        description="Remove an installed package (pacman -R). Use flags='Rs' to also "
                     "remove unneeded dependencies, 'Rns' to also remove config files.",
        example_request="remove htop / uninstall vim / remove neovim and its deps",
        example_action='TOOL_CALL:remove_package:{"package": "htop", "flags": "Rs"}',
        is_tool_call=True,
        params=[
            ToolParam("package", "string", True, "Package name"),
            ToolParam("flags", "string", False, "R (default), Rs, Rns, or Rsc"),
        ],
    ),
    Tool(
        name="update_system",
        category="Packages",
        description="Full system upgrade (pacman -Syu) — syncs package databases and "
                     "upgrades all installed packages. Asks for confirmation first.",
        example_request="update my system / upgrade everything / run system update",
        example_action='TOOL_CALL:update_system:{}',
        is_tool_call=True,
        params=[],
    ),
    Tool(
        name="search_package",
        category="Packages",
        description="Search for packages in the Arch repos (pacman -Ss). Read-only, "
                     "no sudo, no confirmation needed. Also use for 'is X available?'",
        example_request="search for a pdf viewer / is htop available / find a video editor",
        example_action='TOOL_CALL:search_package:{"query": "pdf viewer"}',
        is_tool_call=True,
        params=[ToolParam("query", "string", True, "Search term — name or description")],
    ),
    Tool(
        name="query_package",
        category="Packages",
        description="Query LOCALLY INSTALLED packages (pacman -Q and variants). "
                     "Use this to check if something is installed, list files, find owner, etc. "
                     "Operations: 'list' (-Q all), 'search' (-Qs name), 'info' (-Qi pkg), "
                     "'files' (-Ql pkg), 'owner' (-Qo /path/file), 'explicit' (-Qe), "
                     "'orphans' (-Qdt), 'foreign' (-Qm AUR), 'check' (-Qk pkg integrity). "
                     "IMPORTANT: use this (not search_package) when the user asks if "
                     "something is INSTALLED.",
        example_request="is htop installed / list installed packages / what package owns /usr/bin/vim / show orphan packages / list AUR packages",
        example_action='TOOL_CALL:query_package:{"operation": "search", "target": "htop"}',
        is_tool_call=True,
        params=[
            ToolParam("operation", "string", True,
                      "list / search / info / files / owner / explicit / orphans / foreign / check"),
            ToolParam("target", "string", False, "Package name or file path (required for most operations)"),
        ],
    ),
    Tool(
        name="package_info",
        category="Packages",
        description="Show info about a package in the REPOS (pacman -Si) — version, "
                     "description, dependencies. For INSTALLED package info use query_package "
                     "with operation='info'.",
        example_request="what does htop do / show info for firefox / what version of vim is in the repos",
        example_action='TOOL_CALL:package_info:{"package": "htop"}',
        is_tool_call=True,
        params=[ToolParam("package", "string", True, "Package name")],
    ),
    Tool(
        name="package_files",
        category="Packages",
        description="File database operations (pacman -F): find which package owns a file, "
                     "list files in a package, search by filename, or sync the file database. "
                     "Operations: 'search' (-Fs filename), 'list' (-Fl pkg), "
                     "'owner' (-Fo /path), 'sync' (-Fy, needs sudo).",
        example_request="which package provides ls / what files does bash install / sync file database",
        example_action='TOOL_CALL:package_files:{"operation": "owner", "target": "/usr/bin/ls"}',
        is_tool_call=True,
        params=[
            ToolParam("operation", "string", True, "search / list / owner / sync"),
            ToolParam("target", "string", False, "Filename, path, or package name"),
        ],
    ),
    # ── Files & general shell ───────────────────────────────────────────
    Tool(
        name="advanced_system_operations",
        category="Shell",
        description="Beyond basic shell commands, detailed command knowledge exists for: "
                     "disk/filesystem management (partitions, LVM, RAID, SMART health), "
                     "process tuning (nice/renice/strace/iotop), automation (cron, systemd "
                     "timers, rsync), security (firewall rules, encryption, checksums, nmap), "
                     "development (compilers, make/cmake, git, makepkg), display/audio control "
                     "(brightness, volume, xrandr), networking (IP info, VPN, packet capture), "
                     "system logs (journalctl, dmesg, sensors), and virtualization (docker, "
                     "podman, qemu, virsh). The exact command for an unusual request is looked "
                     "up from the knowledge base rather than guessed.",
        example_request="check disk health / set up a cron job / start a docker container",
        example_action="EXECUTE_COMMAND:<the specific command found in knowledge>",
        is_tool_call=False,
    ),
    Tool(
        name="run_shell_command",
        category="Shell",
        description="Run any shell command: open apps, list/move/copy files, check things, "
                     "launch GUI programs (add a trailing & so the app launches in the "
                     "background instead of blocking).",
        example_request="open firefox / list files in Downloads / make a folder called notes",
        example_action="EXECUTE_COMMAND:firefox &",
        is_tool_call=False,
    ),
    Tool(
        name="write_file",
        category="Files",
        description="Create or overwrite a text file with specific content (code, notes, configs).",
        example_request="write a python script that prints hello world to test.py",
        example_action="WRITE_TO_FILE:test.py\\nprint('hello world')",
        is_tool_call=False,
    ),
    # ── Knowledge & search — model-driven, not keyword-triggered ─────────
    Tool(
        name="self_knowledge_rag",
        category="Knowledge",
        description="Retrieves from the local knowledge/ folder — identity, capabilities, "
                     "user preferences, anything written there. Checked automatically before "
                     "every response; if relevant chunks appear in SELF_KNOWLEDGE above, "
                     "they are authoritative and should be used over guessing.",
        example_request="who are you / what can you do / remember that I like dark mode",
        example_action="Answer directly from SELF_KNOWLEDGE context — no command needed.",
        is_tool_call=False,
    ),
    Tool(
        name="web_search",
        category="Knowledge",
        description="Search the live web (DuckDuckGo) for facts, current events, or anything "
                     "your own knowledge can't answer confidently. You decide when to call "
                     "this — it is not run automatically. If unsure and the question needs "
                     "current/factual grounding, call it rather than guessing.",
        example_request="who won the game last night / what's the latest version of X",
        example_action='TOOL_CALL:web_search:{"query": "who won the game last night"}',
        is_tool_call=True,
        params=[ToolParam("query", "string", True, "Search query")],
    ),
    Tool(
        name="search_wikipedia",
        category="Knowledge",
        description="Look up an encyclopedic topic on Wikipedia. Prefer this over web_search "
                     "for well-established factual/historical/scientific topics.",
        example_request="what is quantum entanglement / who was Marie Curie",
        example_action='TOOL_CALL:search_wikipedia:{"query": "quantum entanglement"}',
        is_tool_call=True,
        params=[ToolParam("query", "string", True, "Topic to look up")],
    ),
    Tool(
        name="get_news",
        category="Knowledge",
        description="Fetch current news headlines, optionally for a specific region.",
        example_request="what's happening in the news / any news from india",
        example_action='TOOL_CALL:get_news:{"region": "world"}',
        is_tool_call=True,
        params=[ToolParam("region", "string", False, "e.g. 'world', 'india', 'us'")],
    ),
    Tool(
        name="get_weather",
        category="Knowledge",
        description="Current weather for the user's detected location, or a named city.",
        example_request="what's the weather like / weather in tokyo",
        example_action='TOOL_CALL:get_weather:{"location": null}',
        is_tool_call=True,
        params=[ToolParam("location", "string", False, "City name, or omit/null for current location")],
    ),
    # ── Permanent memory (TOML, human-editable, always in prompt) ────────
    Tool(
        name="save_to_memory",
        category="Permanent Memory",
        description="Save something permanently to memory.toml so the AI knows it forever. "
                     "Use section='aliases' for app aliases (discord->vesktop), "
                     "section='user' for profile info (name, location), "
                     "section='preferences' for settings (theme, editor), "
                     "section='facts' (or omit section) for free-form facts. "
                     "The user can also edit memory.toml directly at ~/.wavesai/memory.toml.",
        example_request="remember that my name is Bowser / whenever I say discord open vesktop / remember I prefer dark mode",
        example_action='TOOL_CALL:save_to_memory:{"section": "aliases", "key": "discord", "value": "vesktop"}',
        is_tool_call=True,
        params=[
            ToolParam("section", "string", False, "user / aliases / preferences / facts (default: facts)"),
            ToolParam("key", "string", False, "The key to set (not needed for facts)"),
            ToolParam("value", "string", True, "The value to store"),
        ],
    ),
    Tool(
        name="recall_permanent_memory",
        category="Permanent Memory",
        description="Show what's currently stored in permanent memory (memory.toml) — "
                     "user name, aliases, preferences, and facts.",
        example_request="what do you remember about me / show my memory / what aliases do I have",
        example_action='TOOL_CALL:recall_permanent_memory:{}',
        is_tool_call=True,
        params=[],
    ),
    Tool(
        name="forget_from_memory",
        category="Permanent Memory",
        description="Remove a specific entry from permanent memory.",
        example_request="forget that discord maps to vesktop / remove my name from memory",
        example_action='TOOL_CALL:forget_from_memory:{"section": "aliases", "key": "discord"}',
        is_tool_call=True,
        params=[
            ToolParam("section", "string", True, "user / aliases / preferences"),
            ToolParam("key", "string", True, "The key to remove"),
        ],
    ),
    # ── Long-term memory (zero RAM — all SQLite on disk) ─────────────────
    Tool(
        name="remember_fact",
        category="Memory",
        description="Persist a durable fact about the user to long-term memory so it's "
                     "recalled in future sessions — zero RAM, stored as SQLite on disk.",
        example_request="remember that I prefer dark mode / note that my username is bowser",
        example_action='TOOL_CALL:remember_fact:{"fact": "the user prefers dark mode"}',
        is_tool_call=True,
        params=[ToolParam("fact", "string", True, "The fact to store")],
    ),
    Tool(
        name="recall_memory",
        category="Memory",
        description="Search long-term memory (past sessions, stored facts) for information "
                     "relevant to a query — zero RAM, disk read only.",
        example_request="do you remember what editor I use / what did we talk about last time",
        example_action='TOOL_CALL:recall_memory:{"query": "what editor does the user prefer"}',
        is_tool_call=True,
        params=[ToolParam("query", "string", True, "What to search for in memory")],
    ),
    # ── Task management ───────────────────────────────────────────────────
    Tool(
        name="create_task",
        category="Tasks",
        description="Create a persistent multi-step task that survives restarts. Use when "
                     "the user asks for something that requires multiple actions over time.",
        example_request="remind me to update my system tonight / set up neovim step by step",
        example_action='TOOL_CALL:create_task:{"goal": "set up neovim", "steps": ["install neovim", "copy config"]}',
        is_tool_call=True,
        params=[
            ToolParam("goal", "string", True, "What needs to be accomplished"),
            ToolParam("steps", "string", False, "Optional list of sub-steps as a JSON array"),
        ],
    ),
    Tool(
        name="list_tasks",
        category="Tasks",
        description="List all pending and in-progress tasks.",
        example_request="what tasks are pending / what am I working on",
        example_action='TOOL_CALL:list_tasks:{}',
        is_tool_call=True,
        params=[],
    ),
    Tool(
        name="complete_task",
        category="Tasks",
        description="Mark a task as done.",
        example_request="mark task 1 as done / the neovim setup is finished",
        example_action='TOOL_CALL:complete_task:{"task_id": 1, "result": "neovim configured successfully"}',
        is_tool_call=True,
        params=[
            ToolParam("task_id", "number", True, "Task ID from list_tasks"),
            ToolParam("result", "string", False, "Optional summary of what was done"),
        ],
    ),
    # ── Dangerous operations (confirmation-gated) ───────────────────────
    Tool(
        name="dangerous_system_operation",
        category="System (high-risk)",
        description="Operations that can destroy data or disrupt the system: rm -rf, mkfs, dd, "
                     "disk partitioning, firewall flush, reboot/shutdown, bootloader changes.",
        example_request="wipe this drive / reboot the system",
        example_action="EXECUTE_COMMAND:<command> — intercepted automatically, generates a "
                        "5-digit confirmation code, will NOT run until the user repeats it back.",
        safety="confirm",
        is_tool_call=False,
        notes="Never try to bypass this by phrasing things conversationally instead of as a "
              "command — the safety gate checks the actual command, not your wording.",
    ),
]


def render_capabilities_block() -> str:
    """Render the tool registry into the text injected into the system
    prompt at {tool_capabilities}. Grouped by category, concrete examples
    for every entry."""
    by_category: Dict[str, List[Tool]] = {}
    for t in TOOLS:
        by_category.setdefault(t.category, []).append(t)

    lines = []
    for category, tools in by_category.items():
        lines.append(f"{category}:")
        for t in tools:
            risk_tag = " [REQUIRES CONFIRMATION CODE]" if t.safety == "confirm" else ""
            lines.append(f"  - {t.name}{risk_tag}: {t.description}")
            lines.append(f"      e.g. \"{t.example_request}\" -> {t.example_action}")
        lines.append("")
    return "\n".join(lines).strip()


def get_tool_call_schemas() -> Dict[str, Tool]:
    """Return only the tools dispatched via TOOL_CALL:, keyed by name —
    used by call_tool() in wavesai.py to validate incoming tool calls
    (unknown name, missing required args) before dispatching."""
    return {t.name: t for t in TOOLS if t.is_tool_call}


def tool_names() -> List[str]:
    return [t.name for t in TOOLS]


if __name__ == "__main__":
    print(render_capabilities_block())
    print("\n--- TOOL_CALL schemas ---")
    for name, t in get_tool_call_schemas().items():
        print(f"{name}: {[(p.name, p.type, p.required) for p in t.params]}")