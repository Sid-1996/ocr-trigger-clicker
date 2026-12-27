# 下一步（NEXT_STEPS）

> 最後更新：2026-12-27（HEAD `master` = `origin/master`；最新正式版 v0.5.0 已發布，tag `v0.5.0`）

## 建議順序

### 0. 發布狀態（2026-12-27 收尾）

- v0.4.9 已於 2026-11-09 發布；v0.5.0 已於 2026-12-27 發布（含 v0.4.9 之後累積功能與 issue #5 修復），發行說明見 `docs/dev/CHANGELOG.md` 的 v0.5.0 區塊與 GitHub Release。
- 待辦：追蹤 Windows Defender 誤判覆審結果（Submission ID `42f340d2-5890-41f1-b85c-113ee39cc9aa`，Pending）；結果出來後更新 release 內的誤判提醒（解除偵測則移除或改寫該段）。
- 程式碼簽章：SignPath Foundation 免費簽章申請已於 2026-12-27 遭拒（**非品質問題**，為當時專案的公開能見度訊號不足）。目前維持未簽章發行，無需行動；待專案更成熟、能見度提升後再重新申請。
- Frida 驗證範圍劃分見 §1：產品語意由測試視窗整合測試結案；真實遊戲接受度屬使用者現場驗收，非發版／結案阻塞條件。

### 1. Frida 驗證範圍劃分（自動化結案部分 ＋ 使用者現場驗收）

**規則：真實遊戲是否接受 Frida 是逐遊戲的現場驗收，不屬自動化測試範圍，也不是發版／結案阻塞條件。使用者會用產品內建的模式切換（frida／hybrid／pynput）與除錯驗證功能自行測試目標遊戲並存成任務。不要再把「尚未在真實遊戲驗證 Frida」列為未完成缺陷，或要求先做真機驗證才能結案。**

- **已自動化結案**：`tests/test_input_cancel_release_integration.py`（A/A2/B/C，測試視窗 `devtools/input_target.py`）覆蓋 Frida 按鍵／點擊／拖曳的取消與 Release 語意（取消後不再送出、UP 必定送出、拖曳序列 `down → move → up` 且物件真的移動），2026-12-27 以 `OTC_RUN_INPUT_INTEGRATION=1` 實際執行 **4/4 通過**。
- **使用者現場驗收（非測試範圍）**：特定遊戲是否接受 Frida 注入（Unity 原始輸入、防作弊封鎖）、拖曳按住時間在該遊戲是否足夠、hybrid 前景拖曳在該遊戲是否順暢。產品已提供三種互動模式與除錯驗證，本專案不以任何單一款遊戲的結果作為回歸判準。

### 2. C-2a-2：Drag Repair UI（✅ 已完成 — UX Phase 3C）
已完成：`gui/06_gui_main.py` 的 `_DragStepForm` 以 core `validate_drag_endpoint()` 為**唯一判定來源**，僅在 `needs_repair` 時顯示修復 banner（白話說明＋「重新拾取終點」＋「移除舊的像素偏移設定」）。流程：拾取終點（寫入 `end_x/end_y`／`end_roi_coord=client`）→ **使用者確認** → 才移除 `dx/dy` 與 `_migration` → 儲存 → reload 重檢為 `valid`。
相容性：既有假 marker **不自動清洗**（產品決策 keep）；未修復前舊欄位唯讀、原值（含小數）原樣保留；正常新版 Drag 不顯示 banner、也不產生 `dx/dy`。
核心同步修正：`validate_drag_endpoint()` 原把「只缺一軸」誤判為 `invalid_legacy_offset`（`incomplete` 分支為死碼），已與 `_detect_drag_legacy_marker()` 的規則對齊。

### 3. 後台失敗回報的剩餘項目

- **R-2（log 量）**：C-3 之後每次後台失敗都寫一筆 log。若某規則每幀都失敗
  （約 500ms／幀），一天約 17 萬筆。需產品決策是否對 log 也限流（與「每次都要寫」衝突）。
- **R-4（UP 失敗後重試）**：Frida UP 失敗後規則視為未 triggered → 下一幀會再試一次按鍵。
  與既有 click 失敗語意一致、受 CPS 上限約束；先觀察，必要時再調整。
- **R-6（中止提示）**：被作廢的驗證 worker 不再提示使用者「已中止」，
  只看到按鈕恢復。是否補提示屬產品決策，不影響輸入安全。

### 4. 已知限制（保留，非阻斷）

- **C-4**：`_last_error` 跨執行緒歸屬／遺失風險。已用 C-5 限制重疊操作；
  若要嚴格歸屬需 per-operation error handle（架構擴張，暫不做）。
- **C-6**：`_notified_conditions` 只在「規則被評估到且偵測失敗」時重新武裝；
  群組輪替期間條件不為真卻未被觀察到時，條件再次成立不會再通知。
  修正需改變通知觸發條件 → 產品決策。
- **C-9**：後台失敗回報僅 frida 模式生效（pynput／hybrid 維持原語意）。
- **C-10**：死碼清理（`RuleRunOutcome` 死成員、`_preflight_last_fingerprint`、死綁定）。
- **C-11**：環境性 flaky（frida 游標 1px、座標校正首次必失敗）。

### 5. 效能與清理（P3）

- F-08 fingerprint 效能重構（算一次往下傳；detect fp 改 hash）
- F-09 刪 `_preflight_last_fingerprint`；F-10 死綁定清理；`RuleRunOutcome` 死成員
- F-11 競態測試未真正製造競態（hold 僅 5ms）；F-16 WM_ACTIVATE 的「不中斷」只對回傳 0 成立
- F-17 測試缺口彙整

### 6. 全員 disabled 並行群組 stall（另案，已記為 C2-1）

與 NEW-C 同類等待語義，但屬使用者明確配置；需要產品決策（等待提示 vs 視為結束）。

### 7. 已完成（不需重做）

- 輸入層 cancel 傳遞鏈（舊 F-6／F-7／F-8）→ **E2-A2 已完成**
- Stop 路徑整體設計審查（E-2）→ **E2-A1／E2-A2／E2-A2-F1 已完成並驗收**
- 回傳值判斷覆蓋（舊 F-14）→ **鍵盤於 F1、滾輪於 C-2、點擊於 R-1 已完成**
- 後台失敗回報（舊 F-15）→ **drag／scroll 已於 C-2 完成；click 已於 R-1（`45aefbd`）完成**
- Global Stop 與 Scheduler 控制流程（E2-A1）→ **已完成**
- `_last_error` 生命週期（P2-1）與跨執行緒審查（P2-1-R）→ **已完成**
- 通知去重鎖存跨啟動／重載殘留（P2-3）→ **已完成**
- C-1／C-2／C-3／C-5 診斷與輸入回報缺陷 → **已完成**
- R-1 Click PostMessage 失敗原因、R-3 在途驗證 worker 中止 → **已完成（`45aefbd`）**
- R-5 MainLoop 啟動與 OCR Debug 閘門的競態窗口 → **已完成（`0f77931`）**
- AppCompat 自癒（RUNASADMIN 層級清除）→ **已完成（`989fd10`、`a957e3b`）**
- OCR Debug UX（Visual／文字差異、OCR 框開關）→ **已完成（`2375f42`～`535c80a`）**
- Hybrid 啟動最小化 → **已完成（`10ea662`）**
- 數字加總閘門（ADR-0007）→ **已完成（`ed88873`）**
- 輸入整合驗證 harness（P0）→ **已落地並已執行**：2026-12-27 以 `OTC_RUN_INPUT_INTEGRATION=1` 跑完 A/B/C 共 4 項全通過（見 §1）

## 暫時不要做的事

- **不要**自動清洗既有任務檔的假 `_migration`（keep 決策）。
- **不要**把 Parallel Once 全 BLOCKED 改成自動推進或自動停止（C 決策：等待＋reload 恢復）。
- **不要**把「尚未在真實遊戲驗證 Frida」當成缺陷或結案阻塞（見 §1 劃分）；也不要宣稱測試視窗結果等同任何一款真實遊戲已接受 Frida。
- **不要**動 `_loader.load_sibling()` 與 canonical `rule_models` 載入路徑；**不要**以 `from core.rule_models import ...` 進產品路徑。
- **不要**只為了 lint 格式化無關檔案。
- **不要**為了拆分 commit 而做 hunk 級手術（本次已收斂為單一整合 commit）。
- **不要**把 `.agents/`、`skills-lock.json` 納入任何 commit。
