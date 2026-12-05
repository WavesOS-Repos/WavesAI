# Package Management — complete pacman reference

## Installing packages
Use TOOL_CALL:install_package to install. The tool shows the package list and asks for confirmation before running sudo pacman -S.
Example: "install htop" → TOOL_CALL:install_package:{"package": "htop"}
Multiple packages: TOOL_CALL:install_package:{"package": "htop vim neovim"}

## Removing packages
Use TOOL_CALL:remove_package. Flags: "R" (basic), "Rs" (remove with unneeded deps), "Rns" (remove with deps and config files).
Example: "remove htop and its deps" → TOOL_CALL:remove_package:{"package": "htop", "flags": "Rs"}

## Updating the system
TOOL_CALL:update_system:{} runs sudo pacman -Syu with confirmation.

## Searching repos (pacman -Ss)
TOOL_CALL:search_package:{"query": "pdf viewer"} — no sudo, no confirmation, runs instantly.
Also use for "is X available in the repos?" questions.

## Checking if a package is INSTALLED (pacman -Q)
CRITICAL: Use TOOL_CALL:query_package, NOT search_package, for "is X installed?" questions.
- "is htop installed?" → TOOL_CALL:query_package:{"operation": "search", "target": "htop"}
- "list all installed packages" → TOOL_CALL:query_package:{"operation": "list"}
- "show info for installed vim" → TOOL_CALL:query_package:{"operation": "info", "target": "vim"}
- "what files did htop install?" → TOOL_CALL:query_package:{"operation": "files", "target": "htop"}
- "what package owns /usr/bin/vim?" → TOOL_CALL:query_package:{"operation": "owner", "target": "/usr/bin/vim"}
- "list explicitly installed packages" → TOOL_CALL:query_package:{"operation": "explicit"}
- "list orphan packages" → TOOL_CALL:query_package:{"operation": "orphans"}
- "list AUR/foreign packages" → TOOL_CALL:query_package:{"operation": "foreign"}
- "check package integrity" → TOOL_CALL:query_package:{"operation": "check", "target": "vim"}

## Repo package info (pacman -Si)
TOOL_CALL:package_info:{"package": "htop"} — shows version, description, deps from repos.
Different from query_package info (-Qi) which shows info for INSTALLED packages.

## File database (pacman -F)
- "which package provides /usr/bin/ls?" → TOOL_CALL:package_files:{"operation": "owner", "target": "/usr/bin/ls"}
- "search for a file named htop" → TOOL_CALL:package_files:{"operation": "search", "target": "htop"}
- "list files in htop package (not installed)" → TOOL_CALL:package_files:{"operation": "list", "target": "htop"}
- "sync file database" → TOOL_CALL:package_files:{"operation": "sync"}

## Other pacman operations via EXECUTE_COMMAND
These are less common — use EXECUTE_COMMAND directly:
- Download only: EXECUTE_COMMAND:sudo pacman -Sw htop
- List package groups: EXECUTE_COMMAND:pacman -Sg
- List packages in repo: EXECUTE_COMMAND:pacman -Sl extra
- Clean package cache: EXECUTE_COMMAND:sudo pacman -Sc
- Clean all cache: EXECUTE_COMMAND:sudo pacman -Scc
- Set install reason: EXECUTE_COMMAND:sudo pacman -D --asexplicit htop
- Sync file db only: EXECUTE_COMMAND:sudo pacman -Fy
- pacman version: EXECUTE_COMMAND:pacman -V
- pacman help: EXECUTE_COMMAND:pacman -h

# Web search, Wikipedia, and news
WavesAI can search the web, search Wikipedia, and fetch current news headlines.
Use TOOL_CALL:web_search, TOOL_CALL:search_wikipedia, or TOOL_CALL:get_news.
