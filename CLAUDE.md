# MusicBot（糖音機）

## 改網頁（`musicbot/webui_assets/`）之後一定要做的驗證

每次改動 `musicbot/webui_assets/` 底下的任何檔案（HTML、CSS、JS），交付前都要做完下面四步。只看一兩張截圖不算驗證。

1. **跑瀏覽器檢查**

   ```powershell
   node tests/e2e/webui_ui_check.cjs
   ```

   - 它會自己開預覽伺服器（假資料），用手機（390×650）和電腦（1280×800）、夜間與日間主題走過所有頁面。檢查項目：元件互相遮住、超出畫面、頁面能左右捲動、文字被截斷卻沒有刪節號、主控台錯誤、請求失敗。
   - 它也會實際操作：歌單列先捲動再點選、選單側邊欄（開、Escape、點變暗處、返回手勢）、播放佇列（開、Escape）。
   - 只想跑一種尺寸時加 `phone` 或 `desktop`。使用者用 iPhone，改到手機版時再加跑一次 `--webkit`（iPhone Safari 的核心）。
   - Playwright 用的是全域安裝的 `@playwright/cli`，不用在專案裡另外裝；WebKit 已用 `playwright install webkit` 裝好。
   - 有問題就修到通過，不能為了讓它通過而放寬檢查。檢查真的誤判時，先用截圖確認是誤判，再修正檢查並寫清楚理由。

2. **逐張看截圖**：截圖存在 `artifacts/ui-check/`（不進 git），每張都要用 Read 看過，留意腳本量不到的問題：版面擠、對齊、留白不均、顏色對比、字太小、元件看起來壞掉或不協調。失敗時會另存 `FAIL-*.png`，那是出錯當下的畫面。

3. **改到的互動要實際操作**：檢查腳本沒涵蓋的互動（新加的按鈕、拖曳、對話框），用 Browser 預覽（`.claude/launch.json` 的 `webui-preview`）在手機和電腦尺寸都操作一遍。要照真人的操作順序做（例如先捲動再點、點完確認狀態還在），不能只看靜態畫面。新增的重要互動要順手加進 `tests/e2e/webui_ui_check.cjs`。

4. **修互動 bug 時，先讓舊程式碼失敗**：修之前（或把修正暫時拿掉），先確認檢查能在舊程式碼上抓到這個 bug，才算真的有測到。抓不到就改檢查，直到它能分辨修好與沒修好。如果在無頭瀏覽器裡怎樣都重現不了（例如只在 iPhone 上發生），要老實告訴使用者「修法合理，但還沒在實機上確認」，請他用手機驗證，不可以說成已驗證。

其他規則：

- 改 `app.js`、`styles*.css`、`lumen-*.js` 時，要調高 `index.html` 裡對應的 `?v=` 版本號，並同步更新 `tests/test_webui_extended.py` 裡的版本斷言。
- 單元測試：`python -m unittest discover -s tests -t .`（用系統 Python，不要用 `uv run`，那個環境缺套件）和 `node tests/test_queue_drag_scroll.cjs`。

## 部署

- 正式環境在 Oracle 主機（`ssh -i ~/.ssh/oracle_key ubuntu@129.225.184.50`），systemd 服務 `musicbot`。同一台主機上的 AstrBot（Docker）不要碰。
- 部署方式：push 到 master，再到主機執行 `sudo -iu musicbot bash -c 'cd ~/MusicBot && git pull --ff-only'`。
- 只改網頁檔案時不必重啟：伺服器每次請求都會從硬碟讀檔。改到 Python 才需要 `sudo systemctl restart musicbot`，但重啟會中斷正在播的歌，要先問過使用者。
- 語音相關套件的版本是固定的（discord.py、davey、PyNaCl，見 `requirements.txt`），不要升級：新版在雲端主機上會沒有聲音。
