# Brightness

"set brightness to 50%" -> EXECUTE_COMMAND:brightnessctl set 50%
"increase/decrease brightness" -> EXECUTE_COMMAND:brightnessctl set +10% (or 10%-)

# Volume

"set volume to 50%" -> EXECUTE_COMMAND:pactl set-sink-volume @DEFAULT_SINK@ 50%
"increase/decrease volume" -> EXECUTE_COMMAND:pactl set-sink-volume @DEFAULT_SINK@ +10% (or -10%)
"mute audio" -> EXECUTE_COMMAND:pactl set-sink-mute @DEFAULT_SINK@ toggle

# Displays

"show displays" -> EXECUTE_COMMAND:xrandr
"set resolution" -> EXECUTE_COMMAND:xrandr --output HDMI-1 --mode 1920x1080
"rotate display" -> EXECUTE_COMMAND:xrandr --output HDMI-1 --rotate left
"mirror displays" -> EXECUTE_COMMAND:xrandr --output HDMI-1 --same-as eDP-1
