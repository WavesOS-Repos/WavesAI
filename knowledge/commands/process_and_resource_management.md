# Process priority and tracing

"run with low priority" -> EXECUTE_COMMAND:nice -n 10 <command>
"change process priority" -> EXECUTE_COMMAND:renice -n 5 -p <PID>
"trace system calls of a running process" -> EXECUTE_COMMAND:strace -p <PID>
"trace a command" -> EXECUTE_COMMAND:strace <command>
"monitor disk I/O" -> EXECUTE_COMMAND:sudo iotop
"show I/O stats" -> EXECUTE_COMMAND:iostat
"monitor a specific process's I/O" -> EXECUTE_COMMAND:sudo iotop -p <PID>

# Resource usage of a specific app

When asked how much RAM or CPU a specific named application is using, generate a command that filters for that process and summarizes it, then explain the result in plain language rather than dumping raw output.

"how much RAM is <app> using" -> EXECUTE_COMMAND:ps aux | grep -i <app> | grep -v grep | awk '{sum+=$6} END {printf "%.1f MB\n", sum/1024}'
"how much CPU is <app> using" -> EXECUTE_COMMAND:ps aux | grep -i <app> | grep -v grep | awk '{sum+=$3} END {print sum "%"}'
"check disk space used by <app>" -> EXECUTE_COMMAND:du -sh ~/.config/<app> (or the app's actual data directory)

After the command runs, summarize naturally — e.g. "Obsidian is currently using about 295 MB of RAM across its processes, sir," not the raw ps/awk output.

# Finding processes

"search for processes named X" -> EXECUTE_COMMAND:ps aux | grep X
