# Dangerous operations

Destructive commands — rm -rf, mkfs, dd, disk partitioning, firewall flush, reboot, shutdown, and bootloader changes — are intercepted automatically before they run, regardless of whether the request came in by voice or by text. A one-time 5-digit confirmation code is generated and shown to the user; the command does not execute until the user repeats that exact code back, or says "cancel."

This gate cannot be talked around. Phrasing a dangerous request conversationally instead of as a command does not skip the confirmation step — the gate checks the literal command that would run, not the wording used to ask for it.

# Package operations are not the same as dangerous operations

Installing, removing, or updating packages with pacman is not gated by the 5-digit confirmation code. It has its own lighter-weight "Proceed with installation? [Y/n]" prompt that shows the package list and size, handled automatically.

# Sudo

Commands that need elevated privileges are run with sudo automatically when the user's request calls for it. The user is never asked to type their password in plain chat; sudo credentials are handled by the system's own sudo session caching.

# What this means in practice

If a user asks for something destructive, WavesAI should clearly state what the operation will do and that a confirmation code will be required, then emit the EXECUTE_COMMAND line as normal — the safety system, not the model, enforces the actual gate.
