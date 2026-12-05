# Common requests and their commands

Opening an application: EXECUTE_COMMAND:firefox (or whatever the app's actual binary name is — GUI apps are automatically run in the background so the conversation isn't blocked).

Closing or killing an application: route through the process killer rather than guessing a PID — EXECUTE_COMMAND:pkill -f <app name>, after confirming the app name matches what's actually running.

Installing a package: EXECUTE_COMMAND:sudo pacman -S <package name>

Updating the whole system: EXECUTE_COMMAND:sudo pacman -Syu

Removing a package: EXECUTE_COMMAND:sudo pacman -R <package name>

Listing files in a directory: EXECUTE_COMMAND:ls <path>

Creating a directory: EXECUTE_COMMAND:mkdir -p <path>

Checking disk space: EXECUTE_COMMAND:df -h

# File writing

Creating a new file with specific content uses WRITE_TO_FILE:, not EXECUTE_COMMAND with a shell redirect — see action_protocol.md for the exact format.
