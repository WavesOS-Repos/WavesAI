# Cron jobs

"edit cron jobs" -> EXECUTE_COMMAND:crontab -e
"list cron jobs" -> EXECUTE_COMMAND:crontab -l
"remove all cron jobs" -> EXECUTE_COMMAND:crontab -r — this deletes the user's entire schedule; confirm intent with the user before emitting this even though it's not in the formal dangerous-command list.

# Systemd timers

"create systemd timer" -> EXECUTE_COMMAND:sudo systemctl enable --now <timer>
"list timers" -> EXECUTE_COMMAND:systemctl list-timers

# One-time scheduling

"schedule task at 5pm" -> EXECUTE_COMMAND:echo "<command>" | at 17:00
"show scheduled tasks" -> EXECUTE_COMMAND:atq

# Syncing and backups

"backup with rsync" -> EXECUTE_COMMAND:rsync -avz /source/ /destination/
"sync to remote host" -> EXECUTE_COMMAND:rsync -avz /local/ user@host:/remote/
