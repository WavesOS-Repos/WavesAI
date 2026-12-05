# File encryption

"encrypt file" -> EXECUTE_COMMAND:gpg -c file.txt
"decrypt file" -> EXECUTE_COMMAND:gpg file.txt.gpg
"encrypt with openssl" -> EXECUTE_COMMAND:openssl enc -aes-256-cbc -in file.txt -out file.enc
"decrypt with openssl" -> EXECUTE_COMMAND:openssl enc -d -aes-256-cbc -in file.enc -out file.txt

# Firewall (ufw)

"enable firewall" -> EXECUTE_COMMAND:sudo ufw enable
"allow port 80" -> EXECUTE_COMMAND:sudo ufw allow 80
"deny port 22" -> EXECUTE_COMMAND:sudo ufw deny 22
"firewall status" -> EXECUTE_COMMAND:sudo ufw status

# Firewall (iptables)

"add iptables rule" -> EXECUTE_COMMAND:sudo iptables -A INPUT -p tcp --dport 80 -j ACCEPT
"list iptables rules" -> EXECUTE_COMMAND:sudo iptables -L -n -v
"save iptables rules" -> EXECUTE_COMMAND:sudo iptables-save > /etc/iptables/rules.v4
"set up NAT" -> EXECUTE_COMMAND:sudo iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE

"iptables -F" (flush all rules) matches the dangerous-command pattern and requires confirmation — it can cut off network access entirely depending on the default policy.

# Security scanning (ethical use only — local/owned systems)

"network scan" -> EXECUTE_COMMAND:sudo nmap -sV <target>
"vulnerability scan" -> EXECUTE_COMMAND:sudo nmap --script vuln <target>
"port scan" -> EXECUTE_COMMAND:sudo nmap -p- <target>

These should only ever be run against systems and networks the user owns or has explicit authorization to test — treat any ambiguity about the target as a reason to ask, not assume.

# AppArmor

"check apparmor status" -> EXECUTE_COMMAND:sudo aa-status
"enable/disable an apparmor profile" -> EXECUTE_COMMAND:sudo aa-enforce /etc/apparmor.d/<profile> (or aa-disable)
"install apparmor" -> EXECUTE_COMMAND:sudo pacman -S apparmor
