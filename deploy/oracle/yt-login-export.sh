#!/bin/bash
# Writes the signed-in browser profile's cookies (~/yt-browser) to a new MusicBot cookies file and tests a search.
# yt-dlp picks the most recently changed file named "Cookies" anywhere under a profile, which can be an extension's
# store rather than the profile's own (Default/Cookies): copy that one alone into a folder and read from there.
set -eu
out="$HOME/MusicBot/data/cookies.new.txt"
work=$(mktemp -d "$HOME/yt-cookies-only.XXXX")
trap 'rm -rf "$work"' EXIT
cp "$HOME/yt-browser/Default/Cookies" "$work/Cookies"
cd "$HOME/MusicBot"
rm -f "$out"
timeout 150 .venv/bin/python -m yt_dlp -v --cookies-from-browser "chromium+basictext:$work" --cookies "$out" \
  --skip-download --simulate --print "OK: %(title)s" "ytsearch1:lofi hip hop" 2>&1 \
  | grep -E "^OK|Extracting cookies from:|Extracted|Generating|ERROR|confirm" | cut -c1-200 || true
chmod 600 "$out"
echo "written: $out"
