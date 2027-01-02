# 專案筆記

## 專案理念與方向

### 核心原則
- **最小主義，務實**。最好的程式碼是從未被寫出的程式碼（YAGNI）。
- **社群標準優先，不造輪子**。匯入匯出用 JSON `_meta` schema、有現成函式庫就用、不重做別人做過的事。
- **普通使用者面向**。進階選項摺疊隱藏、預設行為簡單直覺、不讓使用者看到實作細節。
- **UI/UX 以「智商 80~90 也讀得懂」為標準**。一畫面只做一件事，標籤用白話中文（不寫工程術語）、按鈕名稱直接說明按下去會發生什麼、錯誤訊息必須講「哪裡錯 + 怎麼修」。任何需要看說明書才會用的介面，一律視為設計失敗。
- **驗收問句**：交付任何 UI 前自問「非玩家、非工程背景的人，30 秒內能不能說出這顆按鈕在幹嘛、下一步該按哪裡？」不能，就重做文案或重排版面，而不是加提示。
- **刪除優先於新增**。功能不必要就砍（排程器、強制前景），減少維護負擔。保留的例外：F8 全域熱鍵（啟動/停止，暫停中按為繼續）有實際用途，勿刪。
- **不懶惰的地方**：信任邊界驗證、資料遺失防止、安全性。

### 目標方向
普通遊戲玩家能輕鬆設定的日常自動化腳本工具。流程：
1. 選視窗 → 2. 框偵測區域 → 3. 打關鍵字 → 4. 選動作 → 5. 分享

---

## 文件索引

| 路徑 | 對象 | 用途 |
|---|---|---|
| `README.md` / `.en.md` | 使用者 | 專案首頁、下載連結 |
| `START.md` / `START.en.md` | 使用者 | 快速上手指南（3 分鐘） |
| `docs/dev/TECHNICAL.md` | 開發者 | 技術規格與比較表 |
| `docs/dev/ARCHITECTURE.md` | 開發者 | 系統架構與模組地圖 |
| `docs/dev/CHANGELOG.md` | 開發者 | 版本記錄 |
| `docs/dev/RELEASE.md` | 開發者 | 發版／CI／任務鏡像同步流程（按需讀取） |
| `AGENTS.md` | AI agent | 本檔案 — 工作規範與流程 |
| `docs/index.html` | 使用者 | 完整教學網站 |
| `docs/starsavior.html` | 使用者 | StarSavior 遊戲任務頁 |

---

## 工作完成規範

每個獨立任務完成後應立即單獨 commit，不得累積多個不相關任務到同一個 commit。若同一輪對話涉及多個檔案的不同修改目的（例如同時改了架構文件又改了授權檔案），必須拆成多次 git add + commit，逐一提交，不要合併成一個 commit message 帶過。

**commit 自動、push 需使用者同意（預設不推）**；add 與推送的詳細規則統一見「Shell / Git 指令規範 → 提交流程」。

每次完成任何程式碼修改後，**必須主動依序跑完以下檢查清單，不得等待使用者提醒**。使用者是 vibe coding，不會提醒你做這些事——這份清單就是你的提醒：

1. **Lint / 格式化**（本次有改 `.py` 檔才需要，純文件/設定變更跳過）：
   ```powershell
   pwsh -Command "Set-Location (git rev-parse --show-toplevel); uv run ruff check --fix .; uv run ruff format ."
   ```
   確認無殘留 error 才進下一步。

2. **自檢測試**（本次有改 `core/` 或 `gui/` 下任何非 trivial 邏輯——有分支、迴圈、解析、信任邊界/資料安全路徑——才需要）：
   檢查該檔案是否有 `if __name__ == "__main__":` self-check，有就執行：
   ```powershell
   uv run python -c "import sys,runpy; sys.path.insert(0,'.'); runpy.run_path('<改動的檔案路徑>', run_name='__main__')"
   ```
   把 `<改動的檔案路徑>` 換成實際修改的檔案（例如 `core/04_rule_engine.py`）。單行 trivial 變更、或該檔案本來就沒有 self-check，跳過。不要依賴任何寫死的檔名清單——用「這次改了什麼檔」來判斷，而不是查表。self-check 以可斷言、非互動的 `__main__` 為限（Qt overlay／主視窗啟動器、無 `__main__` 的檔跳過，例如 `core/10_performance_monitor.py`）。

   同時跑 pytest 套件（`tests/` 對應的 `test_*.py`，或整個套件冒煙）：
   ```powershell
   uv run python -m pytest --no-cov -q
   ```
   改 `core/` 邏輯後不跑 pytest 視為未完成。對應範圍除了實體 import，也含 `tests/conftest.py` 的 fixture／factory（`make_main_loop` / `tmp_tasks_dir`）落點；改含 `T()` 的 `.py` 或 `i18n/*.json` 時加跑 `tests/test_i18n.py`。整合測試（`test_ocr_merge` / `test_prematch_equiv` / `test_template_cache`）需本機 RapidOCR model 且在無 model 環境會自動 skip；對應測試因環境 skip 時改用該模組 self-check 補位並在回覆明說，不當作綠燈。

測試速度紅線：整套 `pytest` 的標準時間約 2 分鐘（實測約 125 秒）。實境截圖幀清單集中在 `tests/data_frames.py`（新增截圖：ASCII 檔名 → 加入 `ALL_FRAMES`；新增截圖不入版控，只在本地；既有 `tests/data/` 已入庫的基準幀除外），**預設只跑 `CORE_FRAMES`**；全量 12 幀會讓 OCR 整合測試約翻倍（約 +50s），只在需要時設 `OTC_FULL_FRAMES=1` 跑，不要讓預設路徑變慢。

3. **座標校正自檢**（本次改到座標換算／輸入分派／截圖客戶區時必跑；純文件/UI 文案跳過）：
   ```powershell
   uv run python devtools/coordinate_calibration.py --self-check
   uv run python devtools/coordinate_calibration.py --diagnose
   ```
   `--diagnose` 是安全層：只驗證實際客戶區尺寸下的座標數學與三模式路由，不碰滑鼠。若改動涉及真點擊、前景/hybrid 激活或 input 路徑，**依風險加跑真點擊驗證**（會移動滑鼠、短暫搶焦點）：
   ```powershell
   uv run python devtools/coordinate_calibration.py --e2e             # T2：1600x900 有框/無框 × 3 模式 = 6
   uv run python devtools/coordinate_calibration.py --e2e --cross-res # T3：1600/1920 有框/無框 × 3 模式 = 12
   uv run python devtools/coordinate_calibration.py --e2e --full      # 發版：1280/1600/1920 有框/無框 × 3 模式 = 18
   ```
   狀態檔在 `%TEMP%\otc_calibration_status.json`；exit code 非 0 即未完成。三模式需要 Frida 環境，失敗時先跑 `--diagnose` 區分「座標數學」與「注入/前景」問題。

### 測試分級（同比例跨解析度）

產品合約：16:9 的 `1280×720`、`1600×900`、`1920×1080` 必須能互相替換；其他長寬比列 best-effort，不作為阻擋條件。

核心不變量：

1. 比例座標（ROI／點擊）在三個代表尺寸間映射誤差 **≤3px**，且不得出現誤點。
2. 模板 `capture_size` 是「擷取當下客戶區尺寸」；跨解析度時以 `capture_size` 對 `current_size` 換算，不可用被裁切影像或 ROI 寬度推算。
3. 錄製輸出全視窗比例；轉換出的模板步驟寫入客戶區 `capture_size`；前景 selector 建立的 ROI／點擊維持 `roi_coord:"client"`。

分級與適用時機：

- **T0 文件／文案**：不跑 pytest；有改 `.py` 才跑 ruff。
- **T1 座標數學／解析**：self-check + pytest + `--self-check` + `--diagnose`。一般座標重構、轉換器、模板尺度邏輯至少到這層。
- **T2 真輸入／焦點／截圖**：`--e2e` 6 組。改 input 分派、前景/hybrid 激活、截圖客戶區時必跑。
- **T3 跨解析度／發版**：`--e2e --cross-res` 12 組；發版候選跑 `--full` 18 組。DPI 125%/150% 與多螢幕列手動驗證，不進自動矩陣。

通過標準：所有組 0 miss、偏差 ≤3px、三模式不得 fallback；模板尺度維持 5 段候選，不因跨解析度退化成 13 段全掃。Bug fix 必須先重現失敗案例，再補對應 T 層；只跑 T1 不可宣稱跨解析度已修好。

4. **add + commit**（自動；**不含 push**）：commit 訊息格式：`feat` / `fix` / `refactor` / `docs` / `chore` + 冒號 + 中文說明。add／push 規則與指令見「提交流程」。完成後在回覆末尾註明已 commit 的短 hash 並問使用者要不要推送。

   > **pre-commit hook**（2027-01-01 啟用，`core.hooksPath=.githooks`）：每次 commit 會自動執行 `ruff check --fix .` + `ruff format .`，未過則擋下並列出行號與規則（`.githooks/pre-commit`）。被擋下時依訊息修正後重試 commit，不要用 `--no-verify` 繞過；hook 自動修好並重新加入 staged 的檔案屬正常行為。

---

## 提案/推薦前必做核實（防推測式建議）

提供任何「推薦/建議/優化方向」前，**必須先實證核實工具是否已存在**，不得僅憑推測：

1. **檢索先行**：以 `codegraph_explore` 優先，`Grep`/`rg` + `Read` 為備選，檢索相關符號/檔名/文案 key（例如 `rule_requested` / `create_text_rule` / `_on_add_rule` / `T("ocr_debug.create_text_rule")`），有結果即視為已存在。
2. **有無分流**：檢索為空且已說明檢索式與範圍，方可提案為「新增」；否則一律歸為「已實現/瘦身/撤案」，並在回覆中標註證據定位 `file:line`。
3. **證據定位**：每項建議必須附 `file:line` 定位，無定位視為未完成。
4. **與完成度掛鉤**：推測式提案（無檢索/無定位）視為與 `Lint 未過/pytest 未跑` 同級的未完成，不得進入 `add + commit`。二次審查時以此為必檢項（見本檔「工作完成規範」延伸）。

*Rationale*：診斷主路徑 `gui/09_ocr_debug.py:620 _on_add_rule` → `gui/06_gui_main.py:6486 _on_debug_rule_requested` 的 `detect + click@text_center` 曾被誤判為缺口，補「一鍵成規」屬重複設計；核實可避免重複設計與過度設計。

---

## Shell / Git 指令規範

### ✅ 使用 PowerShell 7（pwsh）執行所有指令

本機已安裝 PowerShell 7+，**所有 shell 指令必須用 `pwsh -Command "..."` 執行**，不要用 cmd 或舊版 PowerShell。
pwsh 預設 UTF-8，中文不需要額外處理。

```powershell
# ✅ 正確：用 pwsh 執行
pwsh -Command "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Set-Location (git rev-parse --show-toplevel); git status"
pwsh -Command "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Set-Location (git rev-parse --show-toplevel); git log --oneline -5"

# ❌ 錯誤：直接用 cmd 跑 git，中文會亂碼
cmd /c "git log --oneline -5"
```

### 提交流程（add／push 規則唯一來源）

**commit 是本地檢查點，照常自動做；push 到遠端必須先取得使用者明確同意（預設不做）。** 理由：push 會讓未經人看過的改動直接公開上 `master`，事後只能靠 revert 收拾；使用者是 vibe coding，不會逐行看 diff，這個同意關卡是最後的把關。

**add 規則**：不要用 `git add -A`／`git add .`。先 `git status --short` 看過，再只 add 這次任務相關的明確路徑；發現工作區有不是這次改的檔案，留著不要動。中文 commit 訊息直接用 `-m`（單引號包住，避免引號截斷）；訊息含單引號時才改用 `-F` 暫存檔。

**① 本地 commit（每個任務完成後自動做，不 push）**：

```powershell
pwsh -Command "
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  Set-Location (git rev-parse --show-toplevel)
  git status --short
  git add 'core/04_rule_engine.py' 'tests/test_rule_engine.py'
  git commit -m 'feat: 中文說明'
"
```

**② 推送到遠端（只有使用者明確同意才做）**：先確認要推哪些 commit，再推目前分支；推送前工作區須乾淨、無未提交殘留：

```powershell
pwsh -Command "
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  Set-Location (git rev-parse --show-toplevel)
  git log --oneline origin/master..HEAD
  git push origin master
"
```

**自動把關（`.githooks/`，`core.hooksPath=.githooks`）**
- `pre-commit`：只對本次暫存的 `.py` 檔執行 `ruff check --fix` + `ruff format`，未過擋下 commit；不要用 `--no-verify` 繞過，hook 自動修好並重新加入 staged 的檔案屬正常行為。
- `pre-push`：執行 `pytest --no-cov -q`（約 2 分鐘），未過擋下 push。commit 快、push 才付測試成本；CI 另會在 push `master` 後再跑一次 lint + pytest。
- 例外（不需另行詢問）：`release.ps1` 發版流程自帶的 commit + tag + push。

### 其他規範

- 全局已設 `core.pager=cat`，git log 不需額外加 `--no-pager`
- Python 依賴由全域 `uv` 管理；先跑 `uv sync --dev`，日常命令一律透過 `uv run ...` 執行。`pyproject.toml` + `uv.lock` 是依賴事實來源，不再使用 `requirements.txt`。

---

## 座標系統

所有 ROI / 點擊座標統一儲存為**比例座標**（0~1）。前景 selector 建立時統一收斂為**客戶區比例**（`roi_coord:"client"`，以客戶區不含標題列/邊框為基準）；舊任務無 `roi_coord` 標記視為全視窗比例，向下相容。互動方法三種：`pynput`（前景）、`frida`（後台 Frida 注入，可嘗試解決部分遊戲無法後台點擊；零游標/焦點干擾，有防作弊風險；多數 Unity 遊戲因底層限制不支援後台，以遊戲視窗自行測試為準）、`hybrid`（混合模式：後台 PrintWindow 截圖偵測＋動作時若遊戲已在前景則直接做 pynput 物理輸入，否則短暫激活後復原使用者前景視窗與滑鼠位置；連續動作依 `max_cps` 平滑間隔，見 `core/19_hybrid_input.py` 的 `focus_guard`；適合不支援後台注入的遊戲與低頻動作）。後台 PostMessage 模式已移除。模式分派規則：截圖/黑幕類分支用 `mode != "pynput"`，輸入分派與工具前景保護用 `mode == "frida"`（hybrid 輸入走前景物理路徑）。

| 來源 | 原始座標系 | 轉換方式 |
|---|---|---|
| OCR 辨識結果 | 視窗相對（OCR 在截圖上執行） | ÷ client_size → 客戶區比例（debug panel 建立規則時） |
| debug panel「建立為新規則」 | 視窗相對（同上） | ÷ client_size → 客戶區比例 |
| 框選偵測區域 (ROI selector) | 螢幕絕對 | (螢幕 - win_rect - chrome) ÷ client_size → 客戶區比例 |
| 選取點擊座標 (click picker) | 螢幕絕對 | (螢幕 - win_rect - chrome) ÷ client_size → 客戶區比例 |
| 模板擷取 (capture region) | 螢幕絕對 | (螢幕 - win_rect - chrome) ÷ client_size → 客戶區比例 |

> ROI/點擊/模板選取**統一走前景 selector**（`07_gui_roi`、`13_gui_click_picker`、`14_capture_region`），後台模式也相同（設定時將目標視窗前景化），收斂為客戶區比例。已實測前景(mss)模板與後台執行截圖（PrintWindow）比對一致（BrownDust II 全部信心 1.0），故後台模板不再需要 PrintWindow 框選 UI。

> **客戶區尺寸**一律用 `get_client_size_hwnd()`（GetClientRect）或 `MainLoop._client_size(rect)`。`get_window_client_offset()` 只回傳客戶區左上角 offset，**不可**拿來算 `W - cx`／`H - cy`（有框視窗的右/下邊框會被漏掉，座標系統性偏移）；無 hwnd 的純數學 fallback 僅供測試。

### 主循環處理

1. `capture_frame()` 依互動模式選唯一截圖來源（前景 mss 三層備援 / 後台 PrintWindow），回傳影像 = 全視窗大小
2. 若 mss 失敗，fallback `capture_window_content()` 只取得 client area
   - 自動填補黑邊到全視窗大小（使用 `get_window_client_offset` 計算 chrome offset）
3. `_process_rules` 對每個規則：`_resolve_roi()` 將比例座標 × 當前尺寸 → 像素 → 裁切 ROI → OCR → 比對 → `_resolve_point()` → pynput / Frida 點擊

### 通用 UI 流程（兩者一致）

框選偵測區域 / 選取點擊座標：

1. `activate_window(title)` → 目標視窗跳到前景
2. `parent_window.showMinimized()` → 主視窗縮小
3. 全螢幕 overlay 出現（幾乎透明，十字游標）
4. 使用者在目標視窗上操作（拖曳框選 / 單擊）
5. overlay 關閉 → 主視窗恢復 → 回到編輯頁 + 狀態列顯示結果

---

## Coding 風格（Ponytail）

你是一個懶惰的資深開發者。懶惰代表高效，不代表不認真。最好的程式碼是從未被寫出的程式碼。

寫任何程式之前，先讀懂任務與它觸及的程式碼、trace 端到端真實流程，再停在第一個能撐住的台階：

1. 這個需要存在嗎？→ 不：跳過（YAGNI）
2. 這個 codebase 已存在嗎？→ 複用既有 helper/util/pattern，不重寫（先 `codegraph_explore`/`Grep` 搜一遍，例如 `core/box_utils`/`core/_paths`/`core/17_capture_pipeline.capture_frame`）
3. 標準函式庫能做？→ 用它
4. 原生平台功能能用？→ 用它
5. 已安裝的 dependency 能解？→ 用它
6. 一行搞定？→ 就一行
7. 以上都不是：才寫最少能跑的程式碼

**不做的事：**
- 沒被要求的抽象層
- 能避免就避免的新 dependency
- 沒人要求的 boilerplate
- 刪除優先於新增
- 無聊優先於聰明
- 檔案數量越少越好
- 對複雜需求提出質疑：「你真的需要 X，還是 Y 就夠了？」

**Bug fix = 根因，非症狀**：先 `Grep` 該函式的所有 caller，在共享函式修一次；各 caller 補 guard 是更大 diff，且會漏掉兄弟路徑（例：`core/05_main_loop.py:380 _resolve_roi` 座標還原漏 `roi_coord` 分支）。

兩個 stdlib 方案大小相同？選在 edge case 正確的那個。懶惰是寫更少程式碼，不是選更脆弱的演算法。

刻意的簡化用 `# ponytail:` 註解標記，例如：
`# ponytail: 全局鎖，若吞吐量有需求再改為 per-account 鎖`

**懶惰程式碼沒有檢查就是未完成的。** 非平凡邏輯（有分支、迴圈、解析、金流/安全路徑）留下一個可執行的檢查——最小的、邏輯壞掉就會失敗的東西：assert-based demo() / `__main__` self-check 或一個小 `test_*.py`。不用 framework，不用 fixture。單行 trivial 程式碼不需要測試。

**不懶惰的地方：**
- 信任邊界的輸入驗證
- 防止資料遺失的錯誤處理
- 安全性
- 任何被明確要求的事項
- 已上線任務驗證的必要複雜度（例：`core/18_frida_bg`/`core/19_hybrid_input`/`verify`/`fail_duration_sec` 已由 StarSavior 真實任務驗證）不視為過度設計，不因 YAGNI 而刪

`stop ponytail` / `normal mode`：取消。等級持續到更改或 session 結束為止。


---

## 效能紅線（改動前必讀）

v0.4.3 之後的版本曾因兩處改動把主循環拖慢約 2 倍（GUI 每 500ms 全表重建、每幀列舉全桌面視窗標題），追查成本極高。動到主循環／GUI 更新路徑前套用這四條：

1. **GUI 每個 tick 的工作量必須正比於「新增資料」，不可正比於「資料總量」**——面板/表格/清單更新一律增量附加，禁止每 tick 重建全部項目（欄寬 `ResizeToContents` 重算也算）。
2. **每幀熱路徑禁止列舉視窗、禁止跨行程同步送訊**；視窗矩形／客戶區 offset 每幀查一次就快取（`get_window_rect_hwnd()`、`MainLoop._chrome()`），不要每條規則各查一次。
3. **單執行緒的密集 Python 工作會凍結整個行程**（它自己的 CPU 時間看起來很低，因為在等 GIL）。`[perf]` 出現「某階段耗時暴增但 `執行緒CPU≈0`」就是 GIL 被別人霸佔——去找誰在燒 GIL，不要判定成「loop 執行緒沒被排程」。
4. **效能改動必須附真機 A/B**（同機同遊戲、真 app + F8、兩版連續交替跑，比較 `[perf]` 的幀耗／執行緒CPU；**不要看「循環停止」的平均幀耗**，它含 `scan_interval_ms` 等待）。無 GUI 的 harness／單元測試量不到 GUI 執行緒的 GIL 競爭，曾據此得到「新版較快」的反向結論。協定與成因見 `docs/dev/TECHNICAL.md`「GIL 凍結兩案」。

---

## 可用工具

### 程式碼搜尋
**內建 Grep 工具優先**，速度快、省 token，且不需經過 shell 組指令（避免路徑含空格、pwsh 語法等問題）。
只有內建 Grep 無法滿足時（例如需要計算符合數量、或其他 rg 專屬旗標），才 fallback 用 `rg`，一律不用 `grep` 或 `findstr`。

```powershell
# 只搜尋 Python 檔
rg "pattern" -t py

# 列出有匹配的檔名（不顯示行內容）
rg "pattern" -l

# 搜尋含行號，忽略大小寫
rg "pattern" -n -i
```

### Ruff
**Lint 和格式化一律用 `ruff`，不用 flake8 / black / isort。**強制執行時機見「工作完成規範」第 1 步：

```powershell
uv run ruff check --fix .
uv run ruff format .
```

### 自檢測試
強制執行時機與判斷方式見「工作完成規範」第 2 步（依實際改動的檔案動態判斷，不要對照固定清單）。單檔執行：把 `<檔案路徑>` 換成實際改動的檔名後跑 `uv run python -c "import sys,runpy; sys.path.insert(0,'.'); runpy.run_path('<檔案路徑>', run_name='__main__')"`。

### 任務模擬器（`sim_task.py`）
以固定 seed 隨機切換 `tests/data` 實境幀，餵給真規則引擎（`MainLoop._process_rules`），動作只計數不執行（`_send_click/_send_key/_send_scroll/_activate_window` 全為 stub，不碰真滑鼠與真視窗），輸出幀耗／OCR 成本／每規則命中、從未命中、從未被評估清單。

```powershell
uv run python sim_task.py --frames 40 --seed 1          # 核心 4 幀
uv run python sim_task.py --frames 120 --seed 7 --full  # 全 12 幀（含本地截圖）
uv run python sim_task.py --out sim.json                # 另存統計，供跨版本／跨 seed 比較
uv run python sim_task.py --self-check                  # 只驗統計邏輯（不載模型）
```

同 seed 可重現；換 seed 換一組抽樣。首幀含模型暖機，看「穩態平均」別看 avg。隨機換幀無時間鄰近性（實機同場景多為連續相似幀），數字屬壓力情境、偏悲觀。

**它不是效能綠燈**：只涵蓋 OCR＋規則引擎（`處理`），沒有 `_loop` 預處理、擷取、黑幕差異、真輸入，也沒有 Qt GUI 執行緒的 GIL 競爭——效能改動一律以「效能紅線」第 4 條的真機 A/B 為準，本工具僅作改動前的快速掃描。

---

## 發版／CI／任務鏡像同步

完整流程（Velopack 更新架構、發版流程、CI 打包、Delta、重發、CHANGELOG 寫法、任務 JSON 同步）已移至 **`docs/dev/RELEASE.md`**，需要時再讀，不進每輪常駐上下文。

---

## CodeGraph

專案已用 `codegraph init` 建過索引（`.codegraph/`），透過 MCP server 自動接給 agent 使用，不需要在這裡寫使用規則——`codegraph_explore` 由 agent 依需求自行判斷呼叫，索引也由檔案監控自動同步，commit 流程不需要任何額外步驟。

---

## 結案檢討機制（Post-Mortem）

**觸發詞**：使用者輸入「進行結案檢討」。收到後一次做完下面三件事，不反覆確認、不順手改程式碼：

1. **找浪費瓶頸**：逐條指名本次對話的 Token 浪費點（重複失敗的指令嘗試、一次讀整包大檔、`Read` 未帶 `offset`/`limit`、同一件事問兩次、需求落差造成返工等）。沒有明顯浪費就寫「本次無明顯浪費」，不要編。
2. **提規則更新**：最多 3 條極簡規則（每條一行、能被檢索驗證），直接輸出可覆寫進本檔案的 unified diff（`--- a/AGENTS.md` / `+++ b/AGENTS.md`）。**只輸出不自動套用**；使用者確認後才寫入本檔，並依「工作完成規範」第 4 步 commit。
3. **順手瘦身**：檢視本檔案長度與重複段落（同一段指令出現兩處以上、已存在其他文件卻又抄一份、廢話鋪陳），一併精簡。刪掉的內容必須本來就冗餘或能在別處找到。

規則本身要遵守本檔「最小主義」：第 2 步的 diff 若只讓本檔變長而沒換來可驗證的行為改變，就不要提。
