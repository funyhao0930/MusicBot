#!/bin/bash
# Closes the sign-in desktop: the browser first so it writes its cookies out, then the display and VNC
pkill -u "$USER" -f 'user-data-dir=.*yt-browser' ; sleep 5
pkill -u "$USER" -f 'websockify --web'; pkill -u "$USER" -f 'x11vnc -display :99'; pkill -u "$USER" -f 'Xvfb :99'
sleep 1; echo "left: $(pgrep -c -u "$USER" -f 'Xvfb :99|x11vnc|websockify|yt-browser')"
