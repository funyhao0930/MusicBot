#!/bin/bash
# Opens a throwaway desktop on the host for signing the bot's YouTube account in by hand (through noVNC, localhost only)
set -u
mkdir -p ~/yt-browser ~/yt-login && chmod 700 ~/yt-browser ~/yt-login
cd ~/yt-login
pkill -u "$USER" -f 'Xvfb :99' ; pkill -u "$USER" -f 'x11vnc -display :99'; pkill -u "$USER" -f 'websockify --web'
sleep 1
nohup Xvfb :99 -screen 0 1280x800x24 -nolisten tcp > xvfb.log 2>&1 &
sleep 2
DISPLAY=:99 nohup "$HOME"/.cache/ms-playwright/chromium-1260/chrome-linux-arm64/chrome --user-data-dir="$HOME/yt-browser" --password-store=basic --no-first-run \
  --no-default-browser-check --lang=zh-TW --window-position=0,0 --window-size=1280,800 --start-maximized \
  "https://accounts.google.com/ServiceLogin?continue=https%3A%2F%2Fwww.youtube.com%2F" > chromium.log 2>&1 &
sleep 8
nohup x11vnc -display :99 -localhost -nopw -forever -shared -rfbport 5900 -quiet > x11vnc.log 2>&1 &
sleep 2
nohup websockify --web /usr/share/novnc 127.0.0.1:6080 127.0.0.1:5900 > websockify.log 2>&1 &
sleep 3
pgrep -a -u "$USER" -f 'Xvfb|x11vnc|websockify' | cut -c1-100
echo "chromium processes: $(pgrep -c -u "$USER" -f yt-browser)"
tail -3 chromium.log
