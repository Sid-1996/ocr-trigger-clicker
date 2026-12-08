# 進階步驟編輯器「自動展開進階」實作報告

日期：2026-12-08

## 一、實作前調查

| 項目 | 結果 |
|---|---|
| 分支／HEAD | `master` / `cf0a509`（`docs: 移除備註中無效的來源標記`），與 `origin/master` 同步 |
| 工作區 | 一開始完全乾淨，無既有 diff |
| 既有自動展開控制 | 無。以 `auto_expand`、`expand_depth`、`自動展開`、`_expand_advanced` 檢索，只找到 `_StepListWidget._expand_advanced`（開表單時強制展開部分 on_fail）與驗證／驗證進階的既有自動展開，沒有任何使用者可設定的開關或層級 |
| 設定持久化 | `SettingsDialog` → `_commit_config_and_task_mode()` → `RuleConfigController`（`gui/rule_config_controller.py`）→ `ConfigStore`（`core/config_store.py`），寫入 `%APPDATA%/ocr-trigger-clicker/config.json`，tempfile + 原子替換 + SHA256 衝突偵測 |
| DEFAULTS 限制 | `tests/test_config_store.py:273` 鎖死 `ConfigStore.DEFAULTS` 的 20 個 key，因此新設定不加入 DEFAULTS，改以 `get_setting(key, default)` 提供預設值，避免破壞既有契約 |

## 二、原始 UI 階層與實際展開機制

步驟編輯器是規則詳情頁的 `_StepListWidget`（`gui/06_gui_main.py:981`）。呼叫鏈：

`步驟列點擊 / 編輯鈕 → _toggle_expand(idx)`（`:1214`）→ `_collapse()`（`:1227`，先 `commit_pending()` 保存舊表單）→ `_build_form()`（`:1325`）→ 插入表單 → `_expand_advanced(form)`（原本只做舊行為）。

各表單的可收合區塊（皆為 `QWidget` + `setVisible()`，.toggle 只改 bool、呈現與按鈕文字）：

| 表單 | 可收合區塊 | 開關按鈕／方法 |
|---|---|---|
| `_MatchImageStepForm`（`:1442`） | `_adv_container`（`:1565`，進階設定：顏色比對／延遲）；`_on_fail_container`（`:1628`，找不到圖片時…） | `_adv_toggle_btn` → `_toggle_advanced`（`:2146`）；`_toggle_btn` → `_toggle_on_fail`（`:2155`） |
| `_DetectStepForm`（`:2227`） | `_advanced_container` 永遠可見（無開關）；`_on_fail_container`（`:2357`，找不到文字時…） | `_toggle_btn` → `_toggle_on_fail`（`:2506`） |
| `_VerifyWidget`（`:2856`，嵌在動作類表單內） | `_container`（`:2915`，驗證設定）；`_vf_adv_container`（`:3095`，驗證進階：逾時／輪詢／重試…） | `_verify_toggle_btn` → `_toggle_verify`（`:3639`）＋`_update_verify_visible`（`:3643`）；`_vf_adv_btn` → `_toggle_vf_adv`（`:3282`）。`_container` 另受 `_enable` 勾選狀態閘控 |
| `_ClickStepForm`（`:3758`） | `_adv_container`（`:3829`）；內嵌 `_VerifyWidget`（`:3871`） | `_adv_toggle_btn` → `_toggle_advanced`（`:3910`） |
| `_DragStepForm`（`:3946`）、`_ScrollStepForm`（`:4334`）、`_KeyStepForm`（`:5019`） | 只有內嵌 `_VerifyWidget`（`:4106`／`:4391`／`:5075`） | 同上 |
| `_CompareStepForm`（`:4445`） | `_adv_container`（`:4548`，比對規則與失敗處理）；`:4691` 有別名 `_on_fail_container = self._adv_container` | `_toggle_btn` → `_toggle_advanced`（`:4808`） |
| `_SumStepForm` / `wait` / `jump` / `notify` | 無可收合區塊 | — |

舊 `_expand_advanced` 行為：detect / match_image 直接 return（維持收合）；其他表單若有 `_on_fail_expanded` 則展開 `_on_fail_container` 並把 `_toggle_btn` 的 `▶` 改成 `▼`。Compare 因為別名，等於「開表單就展開進階區」——這是既有行為，必須保留。

## 三、修改檔案與關鍵程式碼位置

| 檔案 | 位置與用途 |
|---|---|
| `gui/06_gui_main.py` | `:1034` `set_expand_policy_provider()`；`:1160` `_set_expanded()`（只改 flag／ visibility／按鈕文字，不碰資料與 signal）；`:1176` `_expand_advanced()`（開關關閉走原程式碼，開啟依層級展開）；`:5640–5662` 設定頁 checkbox + 層級下拉；`:5783` checkbox 連動下拉啟用；`:5828–5829` 寫入 config；`:6524–6528` MainWindow 把設定接上 `_StepListWidget`（lazy 讀取，每次展開表單都讀） |
| `i18n/zh_TW.json`、`i18n/en.json`、`i18n/ja.json` | 各新增 8 個 key：`settings.auto_expand_advanced`(+tooltip)、`settings.auto_expand_depth`(+tooltip)、`.level1/.level2/.level3/.all` |
| `tests/test_auto_expand_advanced.py` | 新增 20 個測試：開關預設、四層級、手動收合無副作用、切換步驟、各步驟類型、持久化、MainWindow 接線 |
| `tests/test_gui_save_safety.py` | `:201–202` 補 fake dialog 的新欄位；`:962` 補新 key 寫入斷言（既有 fake 物件因 `_on_accept` 新增欄位而需同步） |

未改動：步驟資料結構、步驟執行邏輯、`ConfigStore.DEFAULTS`、其他 UI 配置、座標／輸入路徑。

## 四、設定儲存方式

- `auto_expand_advanced`：bool，預設 `False`（關閉時行為與修改前逐字相同）。
- `auto_expand_depth`：字串 `"1"` / `"2"` / `"3"` / `"all"`，預設 `"1"`。
- 沿用 `SettingsDialog._on_accept()` 既有 config 更新流程（與其他設定一起寫入），不需重新啟動即生效：`_open_settings()` 本來就會 `reset_cache()`，而 provider 是每次展開表單時才讀取。
- 重啟後由 `ConfigStore.load()` 從同一份 `config.json` 讀回；測試以「新 controller 實例」模擬重啟驗證。
- 未提供新儲存系統、未新增任務欄位、未碰 `_meta` schema。

## 五、各層級的實際對應關係

| 選項 | 實際展開內容 | 備註 |
|---|---|---|
| 第 1 層「進階主分類」 | 表單的 `_adv_container`（MatchImage／Click／Compare） | Detect 的進階區本來就永遠可見，故此層對 Detect 無動作；Compare 因別名等同展開「比對規則與失敗處理」 |
| 第 2 層「主分類及子分類」 | 第 1 層 + `_on_fail_container`（MatchImage 的找不到圖片、Detect 的找不到文字） | Compare 的失敗處理與進階區是同一個 container |
| 第 3 層「個別步驟設定」 | 第 2 層 + `_VerifyWidget._container`（驗證設定） | 僅在該步驟已啟用驗證（`_enable` 已勾選）時展開；不代為勾選，避免改寫 `params["verify"]` |
| 全部展開 | 第 3 層 + `_VerifyWidget._vf_adv_container`（驗證進階） | 目前 UI 最深就是這層，沒有更深的巢狀可展開元件 |

展開只做 `setVisible(True)`、flag 設 `True`、按鈕文字 `▶ → ▼`（以及驗證 container 呼叫既有 `_update_verify_visible()`）；不發 signal、不改資料、不存檔。展開後按鈕仍可手動收合，切換到下一個步驟時新表單重新建立並依設定重套。

未知／損壞的 depth 值：視為第 0 層（不展開任何東西），不拋例外。

## 六、測試命令與完整結果

```powershell
# Lint / 格式化
uv run ruff check --fix .        # All checks passed!
uv run ruff format .             # 首次 2 檔案重新格式化，之後 176 files left unchanged
uv run ruff check .              # All checks passed!
uv run ruff format --check .     # 176 files already formatted

# 新功能 + 直接相關檔案
uv run python -m pytest --no-cov -q tests/test_auto_expand_advanced.py   # 20 passed in 1.97s
uv run python -m pytest --no-cov -q tests/test_auto_expand_advanced.py tests/test_i18n.py tests/test_config_store.py tests/test_form_collapse_2b08.py tests/test_step_editor_flow.py
                                                                        # 85 passed in 13.78s
uv run python -m pytest --no-cov -q tests/test_gui_save_safety.py tests/test_auto_expand_advanced.py
                                                                        # 56 passed in 1.58s

# 全套
uv run python -m pytest --no-cov -q
# 1891 passed, 13 skipped, 2 warnings in 138.51s (0:02:18)
```

警告兩則皆為既有：`test_execution_log_widget` 故意使用不存在的 i18n key 測試 fallback；`mss.mss` 棄用警告。13 個 skipped 是需要本機 Frida／環境的整合測試。

自我檢查：`gui/06_gui_main.py` 的 `__main__` 是主視窗啟動器（非可斷言 self-check），依專案規範略過。本次未改動座標換算／輸入分派／截客戶區，故未跑座標校正 `--self-check` / `--diagnose` / `--e2e`。

## 七、尚未驗證的項目與風險

1. **真機 GUI 手動驗證**：所有測試在 offscreen Qt 環境執行，未以真實視窗／遊戲逐層目視確認版面；建議在設定頁切換四個選項後，點開 match_image／detect／click／click+verify 各一份表單目視檢查。
2. **已開啟表單不回溯展開**：設定只在新建立表單時套用（符合「切換不同步驟編輯時重新套用」）；若先開著表單再改設定，目前表單不會即時變動。
3. **驗證未啟用時不展開驗證區**：這是刻意的資料安全取捨；使用者若想看驗證欄位，仍須先自行勾選「動作後驗證」。
4. **翻譯**：英文／日文文案由實作時撰寫，未經母語者審校。
5. **損壞 config 值**：非預期 depth 值靜默降為不展開；不會自動修正檔案內容。
6. **效能**：展開僅發生在開表單的離散事件，不在主循環熱路徑；未做真機 A/B（不涉及幀耗路徑）。

## 八、工作區與 Git 狀態

- 開始前：`master` @ `cf0a509`，工作區乾淨。
- 交付時（提交前）：修改 `gui/06_gui_main.py`、`i18n/{zh_TW,en,ja}.json`、`tests/test_gui_save_safety.py`；新增 `tests/test_auto_expand_advanced.py` 與本報告。
- `ruff format .` 曾順手移除 `_version.py` 末尾空行，已用 `git restore -- _version.py` 還原，未納入本次變更。
- 依專案規範以單一 `feat:` commit 提交並推送；commit 訊息：`feat: 新增步驟編輯自動展開進階設定`。
