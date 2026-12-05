# Boot and startup

"analyze boot performance" -> EXECUTE_COMMAND:systemd-analyze blame
"show boot critical chain" -> EXECUTE_COMMAND:systemd-analyze critical-chain
"show default boot target" -> EXECUTE_COMMAND:systemctl get-default
"set default target to graphical/multi-user" -> EXECUTE_COMMAND:sudo systemctl set-default graphical.target (or multi-user.target)
"isolate rescue mode" -> EXECUTE_COMMAND:sudo systemctl isolate rescue.target — this matches the dangerous "systemctl isolate" pattern and requires confirmation.

# Time and timezone

"show current timezone" -> EXECUTE_COMMAND:timedatectl
"change timezone to Asia/Kolkata" -> EXECUTE_COMMAND:sudo timedatectl set-timezone Asia/Kolkata
"sync time with ntp" -> EXECUTE_COMMAND:sudo timedatectl set-ntp true

# Users, groups, and sessions

"create user john" -> EXECUTE_COMMAND:sudo useradd -m john
"add user to group" -> EXECUTE_COMMAND:sudo usermod -aG <group> <user>
"create group developers" -> EXECUTE_COMMAND:sudo groupadd developers
"show login history" -> EXECUTE_COMMAND:last
"show last login" -> EXECUTE_COMMAND:lastlog
"who is logged in" -> EXECUTE_COMMAND:who
"show current users and what they're doing" -> EXECUTE_COMMAND:w

# Editing system config

"edit the config file" / "edit system config" -> EXECUTE_COMMAND:sudo nano /etc/<config-file> — confirm the actual file path with the user if it's ambiguous rather than guessing.
