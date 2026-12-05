# IP addresses

"what is my ip" / "my ip address" / "show my ip" (public) -> EXECUTE_COMMAND:curl -s ifconfig.me
"my private ip" / "local ip" -> EXECUTE_COMMAND:hostname -I | awk '{print $1}'
"my ipv4 address" -> EXECUTE_COMMAND:ip -4 addr show | grep inet | grep -v 127.0.0.1 | awk '{print $2}' | cut -d/ -f1
"my ipv6 address" -> EXECUTE_COMMAND:ip -6 addr show | grep inet6 | grep -v fe80 | awk '{print $2}' | cut -d/ -f1
"all ip addresses" -> EXECUTE_COMMAND:ip addr show

# Wi-Fi and connections

"network manager status" -> EXECUTE_COMMAND:nmcli device status
"show connections" -> EXECUTE_COMMAND:nmcli connection show
"connect to wifi" -> EXECUTE_COMMAND:nmcli device wifi connect <SSID> password <PASSWORD>
"disconnect wifi" -> EXECUTE_COMMAND:nmcli device disconnect wlan0

# Diagnostics

"trace route" -> EXECUTE_COMMAND:traceroute <host>
"advanced trace" -> EXECUTE_COMMAND:mtr <host>
"show routing table" -> EXECUTE_COMMAND:ip route show
"add a route" -> EXECUTE_COMMAND:sudo ip route add 192.168.1.0/24 via 192.168.0.1
"capture packets" -> EXECUTE_COMMAND:sudo tcpdump -i eth0
"save packet capture" -> EXECUTE_COMMAND:sudo tcpdump -i eth0 -w capture.pcap

# VPN

"start/stop wireguard" -> EXECUTE_COMMAND:sudo wg-quick up wg0 (or down wg0)
"show wireguard status" -> EXECUTE_COMMAND:sudo wg show
"connect with openvpn" -> EXECUTE_COMMAND:sudo openvpn --config /path/to/config.ovpn
