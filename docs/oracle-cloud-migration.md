# 糖音機搬到 Oracle Cloud ARM（1 OCPU / 6GB）步驟

> 狀態：草案，等確認後才動手。全文只根據讀專案得到的資訊，還沒有碰雲端主機，也沒有改任何設定。
> 標 **【你】** 的步驟要在 OCI 主控台、Tailscale 後台、Discord 這類網頁介面操作，或要輸入帳密、密碼，由你來做。
>
> 公開網站改成由 bot 直接提供（分支 `direct-public-webui`），**不再經過 Vercel**：
> Funnel 直接把 `https://<機器名>.<tailnet>.ts.net` 接到 bot 的 8766 埠。
> 任何人拿到網址都能用播放器；設定、權限、日誌、重啟要先輸入管理密碼。
> 網站上沒有登入按鈕，登入頁在只有你知道的秘密網址。
> 部署前要先把這個分支合併進 `master`。

## 0. 現況盤點（從專案讀出來的）

| 項目 | 本機現況 | 搬家時的影響 |
|---|---|---|
| 程式 | bot 實際用系統 Python 3.12（`.venv` 只是空殼），discord.py 從 GitHub 安裝，yt-dlp | 雲端也用 3.12，另建 venv |
| FFmpeg | `bin/ffmpeg.exe`（Windows 版） | Linux 改用 `apt install ffmpeg`；`run.py` 會優先找 PATH 裡的 ffmpeg |
| Opus | Windows 內建 DLL | Linux 要另外裝 `libopus0`，語音才會通 |
| 本機 Web UI | `127.0.0.1:8765`，`WebUIAutoOpen = yes` | 只接受本機連線、沒有登入，**不能對外開放**；雲端上用公開網站的管理模式取代 |
| 公開網站 | Vercel 轉送到 `127.0.0.1:8766` | 改成 bot 在 8766 直接提供整個網頁，Funnel 直接接 8766 |
| 管理密碼 | 新功能，還沒設定 | 在主機上用 `python -m musicbot.webui_admin` 設定，存成 scrypt 雜湊（`data/webui-admin.password`），同時產生秘密登入網址（`data/webui-admin.entry`） |
| 音檔快取 | `audio_cache/` 約 29MB，`StorageLimitDays = 1` | 不用搬 |
| yt-dlp cookies／OAuth | `data/` 裡沒有 cookies 檔 | 本機靠住宅 IP，到雲端可能就需要了（見風險 1） |
| 現有 Dockerfile | `python:3.8-alpine` | 太舊，ARM 上還要自己編 pynacl／cffi，**不採用** |

要手動帶過去的檔案（都在 `.gitignore` 裡，git clone 拿不到）：

- `config/options.ini`（含 Discord Bot Token）
- `config/permissions.ini`、`config/aliases.json`
- `config/blocklist_songs.txt`、`config/blocklist_users.txt`
- `config/playlists/`（含中文檔名，要用 scp 或 rsync 傳，不要用 Windows 的 zip）
- 整個 `data/` 資料夾：伺服器資料夾、`playlist_cachemap.json`、`server_names.txt`
  - 舊的 `webui-public-proxy.token` 是 Vercel 用的，直接公開後用不到，可以不帶

`options.ini` 裡的路徑類設定（`AudioCachePath`、`AutoPlaylistDirectory`、`MediaFileDirectory`、兩個 blocklist）都是空的，用的是相對預設值，不必為了 Linux 修改。

---

## 1. 建主機 【你】

1. OCI 主控台 → Compute → Create instance
   - Image：**Ubuntu 24.04（aarch64）**，內建 Python 3.12，跟本機版本一致
   - Shape：`VM.Standard.A1.Flex`，1 OCPU / 6GB
   - 開機磁碟：預設 47GB 就夠
   - 上傳你的 SSH 公鑰
2. 確認 home region，記下公開 IP。
3. 網路：Security List **只留 22/tcp（SSH）**，不要開 8765／8766。Funnel 走的是對外連線，不需要開入站埠。

## 2. 主機基礎設定

```bash
sudo timedatectl set-timezone Asia/Taipei
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y python3-venv python3-dev build-essential git ffmpeg libopus0 libffi-dev libsodium-dev unzip
# 6GB RAM 很夠，但加 2GB swap 可以防 yt-dlp 偶爾吃記憶體
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
sudo useradd -m -s /bin/bash musicbot     # 用專用帳號跑，不要用 root

# deno：yt-dlp 抓 YouTube 要用的 JavaScript runtime（必裝）
curl -fsSLo /tmp/deno.zip https://github.com/denoland/deno/releases/latest/download/deno-aarch64-unknown-linux-gnu.zip
sudo unzip -o /tmp/deno.zip -d /usr/local/bin && rm /tmp/deno.zip
deno --version
```

- **deno 是必裝的，不是看到警告才裝。** 沒有它，yt-dlp 只能用單一種方式抓 YouTube，那條路被擋就沒有備案，會一直 403。雲端 IP 比家裡更容易被擋，所以這裡一定要裝。
- 裝在 `/usr/local/bin`，`musicbot` 帳號和 systemd 服務都找得到，不用另外設定 PATH。

## 3. 部署程式

```bash
sudo -iu musicbot
git clone https://github.com/funyhao0930/MusicBot.git ~/MusicBot   # repo 是 private 的話要先設 deploy key
cd ~/MusicBot && git checkout master
python3 -m venv .venv
.venv/bin/pip install -U pip wheel
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -U "yt-dlp[default]"   # 最新版，含 deno 要跑的 YouTube 解題腳本
.venv/bin/yt-dlp --version                   # 要是當天的最新版
```

- yt-dlp 一定要裝最新版。舊版最容易被 YouTube 回 403。
- `[default]` 會一併裝上 yt-dlp 交給 deno 執行的腳本；只裝 `yt-dlp` 的話，有 deno 也用不到。

- discord.py 是從 GitHub 安裝的，所以主機上要有 git。
- Ubuntu ARM 上 pynacl 有現成 wheel，通常不用自己編。

## 4. 從本機傳設定與資料（在本機 PowerShell 執行）

做這步之前，**先停掉本機的 bot**，避免 `data/` 在複製途中被寫入。

`musicbot` 帳號沒有 SSH 金鑰，所以先傳到 `ubuntu` 的暫存資料夾，再搬給 `musicbot`：

```powershell
ssh -i ~/.ssh/oracle_key ubuntu@<公開IP> "mkdir -p /tmp/mb-upload/config"
scp -i ~/.ssh/oracle_key -r C:\Users\User\MusicBot\data ubuntu@<公開IP>:/tmp/mb-upload/
scp -i ~/.ssh/oracle_key C:\Users\User\MusicBot\config\options.ini C:\Users\User\MusicBot\config\permissions.ini C:\Users\User\MusicBot\config\aliases.json C:\Users\User\MusicBot\config\blocklist_*.txt ubuntu@<公開IP>:/tmp/mb-upload/config/
scp -i ~/.ssh/oracle_key -r C:\Users\User\MusicBot\config\playlists ubuntu@<公開IP>:/tmp/mb-upload/config/
```

```bash
# 主機上（ubuntu 帳號）：搬進去、交給 musicbot、刪掉暫存
sudo cp -rn /tmp/mb-upload/data/. /home/musicbot/MusicBot/data/      # -n：不蓋掉主機上已有的 cookies.txt
sudo cp -r /tmp/mb-upload/config/. /home/musicbot/MusicBot/config/
sudo chown -R musicbot:musicbot /home/musicbot/MusicBot/data /home/musicbot/MusicBot/config
sudo rm -rf /tmp/mb-upload
```

接著換成 bot 的帳號檢查：

```bash
sudo -iu musicbot
cd ~/MusicBot
chmod 600 config/options.ini
sed -i 's/^WebUIAutoOpen = yes/WebUIAutoOpen = no/' config/options.ini   # 主機沒有螢幕
grep -E '^WebUIPublic(Enabled|Port)' config/options.ini                 # 要是 yes / 8766
ls config/playlists                                                     # 中文檔名的清單都要在
```

## 5. 設定管理密碼 【你】

```bash
sudo -iu musicbot        # 一定要用 bot 的帳號執行，不要用 root
cd ~/MusicBot && .venv/bin/python -m musicbot.webui_admin
```

- 用 root 執行的話，密碼檔會變成 root 擁有、權限 600，bot 讀不到，秘密入口就會默默變成「找不到此功能」。

- 會問兩次密碼，輸入時不會顯示。至少 10 個字元，建議用密碼管理器產生一組長的。
- 密碼只以 scrypt 雜湊存在 `data/webui-admin.password`，權限是 600。
- 設定完會印出**秘密入口**，例如 `/AbC...`。公開網址後面加上這段就是登入頁，網站上沒有任何登入按鈕或連結。
  - 把完整網址存成書籤，不要分享。忘了就跑 `--show-entry` 再看一次。
  - 不小心外流了就跑 `--new-entry` 換一個，舊的立刻失效。
  - 入口和密碼檔一樣是 600 權限，也要用 `musicbot` 帳號執行。
- 之後要換密碼就重跑一次，秘密入口不會變。換掉後所有已登入的瀏覽器都會被登出。
- 要關掉管理登入：`.venv/bin/python -m musicbot.webui_admin --remove`，密碼和入口一起刪掉。
- bot 不用重啟，新密碼和新入口馬上生效。

## 6. 煙霧測試：YouTube 能不能抓（最關鍵的一步）

這一步不會登入 Discord，本機 bot 還沒停也沒關係。

```bash
cd ~/MusicBot
.venv/bin/yt-dlp -F "<播放清單裡任一首的網址>"
.venv/bin/yt-dlp -f bestaudio -o '/tmp/t.%(ext)s' "<同一首>"
```

- 能列出格式、也能下載 → 進第 7 步。
- 出現 `Sign in to confirm you're not a bot` → 見風險 1 的對策，解決前不要切換。
  - **2026-12-19 實測**：Oracle IP 不帶 cookies 三首都被擋；放上 YouTube 小號的 cookies（`data/cookies.txt`，權限 600）後三首都抓得到。測試時加 `--cookies data/cookies.txt`。
- 輸出裡**不能**出現跟 JavaScript runtime 有關的警告（例如找不到 JS runtime、JS 功能停用）。出現了就回第 2、3 步，確認 `deno --version` 跑得出來、yt-dlp 是用 `"yt-dlp[default]"` 裝的。
- 也不能出現「yt-dlp 版本太舊」的提醒。

## 7. systemd 服務

以 `musicbot.service.example` 為基礎，建立 `/etc/systemd/system/musicbot.service`：

```ini
[Unit]
Description=糖音機 MusicBot
After=network-online.target
Wants=network-online.target

[Service]
User=musicbot
WorkingDirectory=/home/musicbot/MusicBot
ExecStart=/home/musicbot/MusicBot/.venv/bin/python run.py --no-checks
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1
Environment=TZ=Asia/Taipei

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable musicbot     # 先 enable，切換那一步再 start
```

- `Environment=TZ=Asia/Taipei` 只讓 bot 用台灣時間。主機和別的服務共用時，不要改系統時區。
- 用 `Restart=always`，不用範例檔的 `on-failure`：bot 啟動失敗時（例如開機時網路還沒好）會以 exit code 0 結束，`on-failure` 不會再把它拉起來，公開網站就跟著停了。
- 代價是 Discord 裡的關機指令會被 systemd 重新拉起來；真的要停就用 `sudo systemctl stop musicbot`。
- 從公開網站按的兩種重啟都能在 systemd 下回來：軟重啟在同一個程序裡重來；完整重啟在 Linux 上用 `os.execlp` 原地換掉程序，PID 不變。

## 8. Tailscale Funnel（公開網站）

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --hostname=tangyin      # 用瀏覽器登入 【你】
sudo tailscale funnel --bg 8766           # 公開網站 → https://tangyin.<tailnet>.ts.net
```

- tailnet 若還沒開放 Funnel，第一次執行時會給一個連結，要到後台開啟 【你】。
- **到 Tailscale 後台對這台機器按「Disable key expiry」**【你】。機器金鑰預設大約 180 天過期，過期時網址不變，但會連不上。
- 網址只跟機器名稱和 tailnet 名稱有關。重啟 bot、重開主機、換 IP 都不會變。
- **只把 8766 放上 Funnel，8765 絕對不要。** 8765 是沒有登入的本機版。
- 管理功能直接在公開網站上用：打開第 5 步印出的秘密入口（公開網址加上 `/<入口>`），輸入密碼就會出現設定、權限、日誌。重啟按鈕在設定頁，登出也在設定頁。網站上沒有登入按鈕。
- 想用完全不經網路的本機版時，開 SSH tunnel：`ssh -L 8765:127.0.0.1:8765 musicbot@<IP>`，再開 `http://127.0.0.1:8765`。

## 9. 切換（同一個 Discord Token 不能兩邊同時上線）

1. 本機：關掉 `run.bat`，並取消本機的開機自動啟動（如果有設）【你】
2. 主機：`sudo systemctl start musicbot && journalctl -u musicbot -f`，看到登入成功、WebUI 有在聽 8765／8766
3. Discord：叫 bot 進語音頻道放一首，確認有聲音（測 libopus 與 ffmpeg）【你】
4. 用手機網路（不要用主機本身）打開 `https://tangyin.<tailnet>.ts.net` 【你】
   - 播放器狀態要跟 Discord 一致
   - 用秘密入口登入一次，確認設定頁打得開；再開一次 `https://tangyin.<tailnet>.ts.net/admin`，要看到「找不到此功能」
   - 在設定頁按一次「軟重啟」和一次「完整重啟」，兩次都要在一分鐘內自己連回來
   - 在主機上 curl 自己的 Funnel 網址可能遇到 hairpin 而失敗，那不代表壞掉
5. 本機 Tailscale 的 `msi` 停掉 Funnel（`tailscale funnel reset`），讓舊網址失效 【你】
6. 穩定一兩週後，再處理 Vercel 專案 `musicbot-public-site` 和 `.sites-sync`，看要刪除還是保留 【你】

**回滾**：停雲端服務 → 本機重開 `run.bat` → 本機 `msi` 重新 `tailscale funnel --bg 8766`。本機安裝在穩定之前都先別刪。

## 10. 之後的日常維護

- 更新程式：`cd ~/MusicBot && git pull && .venv/bin/pip install -U -r requirements.txt && sudo systemctl restart musicbot`
  - 也可以在公開網站登入管理後，從設定頁按「完整重啟」。但 `git pull` 還是要 SSH 進去做。
- 單獨更新 yt-dlp：`.venv/bin/pip install -U "yt-dlp[default]"`，再 `sudo systemctl restart musicbot`。YouTube 常改版，抓不到歌時先做這個。
  - 一定要重啟 bot：bot 執行中換版本，新舊程式碼會混在一起。
- 更新 deno：`sudo deno upgrade`。yt-dlp 更新後說 deno 版本太舊時做這個。
- 看日誌：公開網站管理模式的「日誌」頁，或 `journalctl -u musicbot -n 200`
- 備份：定期把 `config/` 與 `data/` 拉回本機（`scp -r`）
- `sudo apt install unattended-upgrades` 自動安裝安全更新

### 重新登入 YouTube 小號（cookies 失效時）

在主機上開一個只有本機連得到的桌面，從自己電腦經 SSH 通道操作，登入後把 cookies 匯出給 bot。帳號密碼由你自己在畫面裡輸入。

這些腳本、`bgutil-pot.service` 和 AppArmor 設定的原始檔在 repo 的 `deploy/oracle/`。主機重建時，腳本複製到 `/home/musicbot/`（擁有者 musicbot，權限 700），服務檔放 `/etc/systemd/system/`，AppArmor 檔放 `/etc/apparmor.d/musicbot-yt-chrome` 並執行 `sudo apparmor_parser -r` 載入。

1. 主機上開啟登入用的瀏覽器：`sudo -iu musicbot ./yt-login-start.sh`
   - 這會開 Xvfb 虛擬螢幕（:99）、Playwright 的 arm64 Chromium（資料夾 `~/yt-browser`，已有登入狀態就會直接是已登入）、x11vnc 和 noVNC，全部只聽 127.0.0.1。
   - Chromium 靠 `/etc/apparmor.d/musicbot-yt-chrome` 才能在 Ubuntu 24.04 上開沙箱。Playwright 換版本後 Chromium 路徑會變（`chromium-1260`），要同步改這個檔和 `yt-login-start.sh`。
2. 本機開通道：`ssh -i ~/.ssh/oracle_key -N -L 127.0.0.1:6080:127.0.0.1:6080 ubuntu@129.225.184.50`，瀏覽器開 `http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale`，在裡面登入小號，停在 YouTube 首頁。
3. 主機上關掉瀏覽器並匯出：`sudo -iu musicbot ./yt-login-stop.sh`，再 `sudo -iu musicbot ./yt-login-export.sh`
   - 匯出到 `data/cookies.new.txt`，並用它試搜尋一首，看到 `OK:` 才算成功。
   - 不要直接用 `--cookies-from-browser chromium:~/yt-browser`：yt-dlp 會挑資料夾裡「最近修改的 Cookies 檔」，可能拿到擴充功能的而不是 `Default/Cookies`，匯出來會沒有登入 cookies。腳本已處理這個問題。
4. 換上並重啟：`cd ~/MusicBot && cp -p data/cookies.txt data/cookies.txt.old && mv data/cookies.new.txt data/cookies.txt && sudo systemctl restart musicbot`（重啟會中斷播放）

---

## 風險與要你決定或查證的事

1. **YouTube 擋資料中心 IP（最大的風險）**：Oracle 的 IP 很容易被要求驗證。依序可試：
   - (a) 更新 yt-dlp
   - (b) YouTube 小號的 cookies 放在 `data/cookies.txt`（程式已支援，`config.cookies_path`）。不要用主帳號。**目前採用這個做法。**
     - 2026-12-19 起改成**在主機上登入**，不再從本機匯出。原因：本機匯出的 cookies 搬到 Oracle 用，幾小時內就失效（推測是同一個登入狀態同時從住家 IP 和機房 IP 出現，被 Google 作廢）。
     - cookies 失效時（日誌出現 `cookies are no longer valid` 或 `Sign in to confirm`，網頁點歌出現「伺服器暫時無法處理請求」），照下面的「重新登入 YouTube 小號」做。
   - (b2) PO token：主機上有 `bgutil-pot` 服務（bgutil 2.0.2，Deno，只開在 `127.0.0.1:4416`），yt-dlp 透過 `bgutil-ytdlp-pot-provider` 外掛向它要 PO token。單靠它過不了機房 IP 的檢查，要搭配 cookies。
     - 程式在 `/home/musicbot/bgutil-ytdlp-pot-provider`，服務檔 `/etc/systemd/system/bgutil-pot.service`。升級時外掛（`requirements.txt`）和服務要換成同一版。
     - 確認有在運作：`.venv/bin/python -m yt_dlp -v --cookies data/cookies.txt --simulate "ytsearch1:test"` 的輸出要有 `Generating a ... PO Token ... via bgutil HTTP server`。
   - (c) 在 `YtdlpProxy` 設一個住宅代理，需要另外付費
   - 第 6 步過不了就先不要切換。
2. **Always Free 閒置回收**：Oracle 可能回收長期低使用率的 Always Free 主機，音樂 bot 大部分時間 CPU 很低。請到你帳號的 OCI 文件查目前的規則；升級成 Pay As You Go 但只用免費額度的帳號通常不受影響。
3. **管理密碼是公開網站唯一的一道門**：
   - 密碼用長的、不要跟其他地方共用。
   - 不知道秘密入口的人連登入頁都找不到：錯的路徑、沒有入口的登入請求，回應都跟不存在的網頁一模一樣，也不會算進鎖定次數。
   - 在入口連續錯 5 次會鎖 1 分鐘，之後每錯一次等待時間加倍，最多 1 小時。
   - 鎖定是全站共用的，所以入口外流的話，別人可以一直讓登入鎖著。這時先跑 `--new-entry` 換入口；急著用就開 SSH tunnel 連本機版，不受影響。
   - 登入有效 12 小時，重啟 bot 不會被登出。
4. **bot 掛掉時整個網站都打不開**：不像 Vercel 還能顯示「連不到 bot」的頁面。要排查只能 SSH。
5. **1 OCPU 的負載**：一個伺服器、一條語音串流加 ffmpeg 轉碼很輕鬆。同時開很多伺服器、又常用變速（`DefaultSpeed`）時 CPU 會比較吃緊，切換後用 `htop` 觀察一天。
