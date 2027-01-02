# 發版、CI 與任務鏡像同步

本檔由 `AGENTS.md` 分出，只在發版／同步任務 JSON 時需要讀取。日常開發不必載入。

---

## 版本管理與發行流程

### 更新架構（Velopack）

自動更新由 **Velopack** 框架接管（v0.4.0 起，自製 updater 已拆除）：
- 用戶端 `core/12_updater.py` 只是薄封裝；檢查／下載／換目錄／重啟全由框架處理
- feed 位址由 `build.py --feed prod|test` 烘入 `_update_feed.py`（防呆：打包後自動驗證內容）
  - `prod` = 本庫（正式使用者）；`test` = `ocr-trigger-clicker-release-test`（發版沙箱，直接公開、隨便打靶）
- 安裝模式：使用者跑 Setup.exe → 安裝至 `%LocalAppData%\OCRTriggerClicker`，此後更新全自動
- 單一實例防護：雙開會鎖死安裝目錄，第二份啟動即提示退出
- `latest_version.txt` **凍結於 0.3.0、刻意不動**——舊客戶端讀它永遠顯示「暫無更新」（斷糧），請勿刪除或更新

### 版本資訊
- `_version.py` — 單一事實來源（`__version__` / `__author__` / `__github__`）
- `latest_version.txt` — 凍結的歷史檔，僅供 v0.3.x 舊客戶端靜默斷糧用

### 發版流程

**手動準備階段：**
1. 更新 `docs/dev/CHANGELOG.md`，新增一個 `## [v$x.y.z]` 區塊（Keep a Changelog 格式）
2. 測試庫打靶（不打擾使用者）：`.\release.ps1 -Version "x.y.z" -FeedTest`
   - 自動 build → vpk pack → 上傳測試庫並**直接公開**
3. E2E 驗證（安裝測試庫 Setup.exe 後逐項點擊，2026-08-26 實測通過的清單）：
   - 檢查更新 → 應找到沙箱上的新版
   - 按自動更新 → 進度 → app 自動退出並重啟 → 狀態列顯示「已更新至 vX」
   - 防雙開：再開一次程式 → 第二份應彈「程式已在執行中」後退出
   - 切換介面語言 → 應自動重啟且語言生效
4. 失敗 → 修復 → 回到步驟 2

**正式發版：**
```powershell
.\release.ps1 -Version "x.y.z"
```

腳本自動完成：
1. Pre-flight（uv / gh / **vpk** / git 乾淨度 / tag 衝突）
2. 解析 CHANGELOG `## [v$x.y.z]` 區塊作為 release notes（缺日期自動補）
3. 更新 `_version.py` + pyproject version（**不動 latest_version.txt**）
4. `vpk download github` 取回前版資產（供 delta 計算；首次無前版屬正常）
5. `uv run python build.py`（PyInstaller + feed 烘入 + 防呆驗證 + `vpk pack`）
6. git commit（_version.py / pyproject.toml / CHANGELOG）+ tag + push
7. `vpk upload github` 上傳 Setup.exe／nupkg／releases.win.json 為 **Draft**，再以 `gh release edit` 補 notes

**發版後：**
- Draft 冒煙測試（下載 Setup.exe 安裝）→ GitHub 頁面按「Publish release」
- Draft 期間 stable 使用者看不到任何東西；有問題 → `-Force` 重發

### CI 自動打包（GitHub Actions）

`.github/workflows/build.yml`：在 windows-latest 上跑完整打包（PyInstaller → vpk pack），
產物只上傳成 workflow artifact（保留 7 天），**不上傳 Release、不發佈**。

**觸發方式**
- 手動：Actions 頁面按「Run workflow」，可選更新 feed（`prod` 正式庫 / `test` 沙箱庫）
- 自動：推 tag `v*.*.*`（正式版號才會跑，預設 prod feed）
- 實驗 tag（名稱含 `test`）會自動走 test feed，供打靶用；**用完必須刪掉**
  （`git push origin --delete <tag>`），別讓雜 tag 留在倉庫

**規則**
1. **tag 版號必須與 `_version.py` 的 `__version__` 一致**，不一致直接失敗（避免產物版號與程式內版號不同）
   - 非 `X.Y.Z` 的實驗 tag 以 `_version.py` 為準，不擋回
2. **Python patch 版釘死 3.13.15**：runner 預設會漂移（3.13.17 → 3.13.18…），
   每漂移一次產物雜湊就變一次，簽章與重現性都會受影響
3. **`custom_models/` 從既有 release 的 full nupkg 取回**：該目錄被 gitignore，
   但 OCR 引擎（`core/02_ocr_engine.py`）需要它；CI 自動從同 feed 的倉庫抓回同一份模型
4. **delta 基準取自同 feed 倉庫**較舊版的 full nupkg（版本必須比本次舊，否則 vpk 直接失敗）
5. vpk 版本寫死 `1.2.161`（dotnet tool），套件版本鎖 `uv.lock`（`uv sync --frozen`）

**分工（重要）**
- CI 只負責「打包 + 驗證 + 產物」，發佈仍走本機 `release.ps1`（版本 bump、tag、upload、Draft）
- 本機打包保留為備援（CI 掛掉時仍能出包）
- **目前所有發佈包皆未簽章**：SignPath Foundation 免費簽章申請已於 2026-12-27 遭拒（理由與程式品質無關，為當時專案的公開能見度訊號不足）；README 的 Code Signing Policy 已改為誠實版，不再寫「審核中／尚未啟用」。
- 日後若再次申請並取得簽章，簽章只作用在 CI 產出的檔案上，簽完再由本機或 CI 上傳 Release

### Delta Update

Velopack 內建處理：`vpk download github` 取回前版後，`vpk pack` 自動產生 delta nupkg；
用戶端下載失敗或 delta 不適用時框架自動退回 full。無需人工維護 manifest 協定。
v0.3.0 及更早的免安裝版不在 Velopack 版鏈上，對其永不產生 delta。

### 重發流程

```powershell
.\release.ps1 -Version "x.y.z" -Force            # 正式庫
.\release.ps1 -Version "x.y.z" -Force -FeedTest  # 測試庫
```

`-Force` 自動刪除既有遠端 tag + release 後正常重發。

### CHANGELOG 維護

docs/dev/CHANGELOG.md 是 release notes 的唯一事實來源。
格式：`## [v$x.y.z] - YYYY-MM-DD`（日期由 `release.ps1` 自動補填）。
每次發版前手動新增該版本區塊；`release.ps1` 解析後寫入 GitHub release。

**寫法：白話、面向一般玩家、只講使用者有感的結果**（單人維護，不寫開發者細節／不需維護「給開發者」區塊）：
1. 頂部一行「請下載 XXX（檔名）」，再以分類標題（`### 性能優化`／`### 問題修復`／`### 新功能`）條列。
2. 每條講「使用者看到什麼變化」，不要寫模組名、函式名、毫秒數字（要數字就給體感量級，如「快約 2.6 倍」）。
3. 主要改版（安裝方式變更等）頂部以引用塊標註英日文下載提示（`> **🌐 English**: ...` ／ `> **🌐 日本語**: ...`），直接展開顯示，無需收合。
4. 實作細節留在 commit message 與 `docs/dev/TECHNICAL.md`，不進 CHANGELOG。

---

## 任務 JSON 同步（GitHub Pages）

本地任務目錄 `%APPDATA%\ocr-trigger-clicker\tasks\` 是唯一事實來源。
`docs/tasks/` 是 GitHub Pages 提供下載的鏡像，兩者需手動同步。

**流程：**
1. **比較差異**：用 Python 載入兩邊 JSON，比對 groups/rules 數量、enabled 狀態、step 內容
2. **覆蓋檔案**：`Copy-Item` 從本地複製到 `docs/tasks/`
3. **同步 GitHub 討論**：更新 [Discussion #1](https://github.com/Sid-1996/ocr-trigger-clicker/discussions/1) 的原始貼文，把標題與內文的更新日期改為本次同步日期，並確認檔名、任務介紹與下載連結仍符合目前 JSON／任務頁；保留既有使用說明，不要只新增留言。每次同步 StarSavior 任務鏡像都必須完成這一步。
4. **核對提交內容**：確認 `docs/tasks/` 兩份 StarSavior JSON 與本機來源內容相同；提交時只 stage 本次要同步的任務 JSON 與流程文件，不要把其他工作區修改一起提交。
5. **提交（推送需同意）**：commit（任務鏡像同步的 commit 訊息：`docs: sync task JSON`）；push 依 `AGENTS.md`「提交流程 ②」——先取得使用者同意再推。

**HTML 不再逐次同步：** `docs/starsavior.html` 使用通用性介紹（不寫死群組數、群組名稱、規則清單、enabled 狀態），使用者下載 JSON 後自行啟停調整。因此任務內容更新時**不需要**改 HTML。僅當網頁的整體功能描述本身需要調整（例如新增/移除整個功能類別）時才動 HTML。

**注意：**
- `.gitignore` 已放行 `!docs/tasks/`，不需要額外處理
- HTML 下載連結是相對路徑 `tasks/XXX.json`，只要 JSON 檔名不變就不需改链接
- 體力型/力量型跑馬通常是二選一，使用者自行啟停
