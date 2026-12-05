# Kernel and system logs

"show kernel logs" -> EXECUTE_COMMAND:dmesg | tail -50
"watch kernel logs live" -> EXECUTE_COMMAND:dmesg -w
"show journal logs" -> EXECUTE_COMMAND:journalctl -xe
"follow journal live" -> EXECUTE_COMMAND:journalctl -f
"show boot logs" -> EXECUTE_COMMAND:journalctl -b
"show logs for a specific service" -> EXECUTE_COMMAND:journalctl -u <service>

# Crash dumps

"check crash dumps" -> EXECUTE_COMMAND:coredumpctl list
"show crash info" -> EXECUTE_COMMAND:coredumpctl info

# Sensors and temperature

"show sensors" -> EXECUTE_COMMAND:sensors
"monitor temperature live" -> EXECUTE_COMMAND:watch -n 1 sensors
