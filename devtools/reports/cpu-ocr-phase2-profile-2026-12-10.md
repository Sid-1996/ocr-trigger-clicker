# CPU OCR 效能第二階段：現況確認與瓶頸剖析（2026-12-10）

> **本報告為第二階段調查**：P0 只做一行 bug fix（詳見第 3 節），其餘全部唯讀量測。
> 未引入新技術、未改依賴 / `pyproject.toml` / lockfile、未改 `_loader.py`、未導入 GPU / DML / WinML、
> 未增加 OCR worker、未改辨識參數或精度、未改 Rule / Step canonical identity、未改 Stop / on_fail / Release 控制流程。
> 新增的量測工具與結果檔全部隔離在 `devtools/benchmarks/`，不影響正式產品。
> **所有「預期收益」皆為推估；已量測者標註「實測」。**

---

## 0. 執行摘要

| 項目 | 結論 |
|---|---|
| P0 重複初始化 | **修改前仍存在**（2 次建構、浪費約 419 ms）；已依最小修改原則修正（刪 1 行），修改後 1 次建構、冷啟動約 588～697 ms |
| 測試 | 相關 162 passed；全套 **1922 passed / 13 skipped**（與基準一致） |
| CPU OCR 主瓶頸（真實 65 規則工作流） | OCR 佔幀耗 **57.6%**（150.3 / 260.8 ms）；其中 detection 為主，recognition 次之 |
| 大 ROI / 全畫面 | 1920×1080 單次 recognize 1135 ms，det 873 ms（77%）、rec 259 ms（23%） |
| Cache | 冷 miss 5.41 ms、同幀重複 0.007 ms、跨幀相同 0.103 ms、跨幀變動 4.27 ms；hash 成本僅約 1 ms 等級 |
| 可安全合併的工作 | **已合併**：15 個 step-0 ROI 經 union-find 成 6 個 cluster，最大 cluster 把 9 個 ROI 合為 1 次 OCR |
| 最值得優先改善 | ① P0（已完成）② 避免大 ROI / 全畫面 detect（工作負載面，非程式優化）③ 多 ROI 平行化（**尚未驗證執行緒安全，不建議直接做**） |
| 200% 提升 | **目前沒有已驗證、安全、單一的變更可達成**。occlusion 排除的 `rec_batch_num` 提升已實測不可行 |

---

## 1. 開始前檢查

| 項目 | 值 |
|---|---|
| branch | `master` |
| HEAD | `6fdc3d321f166b41860ba1566da3994aa2db6cff` |
| remote | `origin https://github.com/Sid-1996/ocr-trigger-clicker.git`（fetch / push） |
| git status（開始時） | tracked 檔案**完全無修改**（`git diff` / `git diff --cached` 皆空）；7 組 untracked 路徑：`devtools/benchmarks/{ocr_batch_probe.py,ocr_batch_probe_results.json,perf_audit_bench.py,perf_audit_bench_results.json,sim_task_audit_40f.json}`、`devtools/prototype/`、`devtools/reports/` |
| 最近相關 commit | `6fdc3d3` 補強初始化期間目標視窗選單停用；`2b063f6` 穩定目標視窗選取；其餘見 `git log --oneline -20` |
| 既有報告 | `performance-optimization-audit-2026-12-09.md`、`performance-timing-boundaries-supplement-2026-12-09.md`、`rapidocr-directml-prototype-2026-12-09.md` — **全部保留、未覆蓋** |
| 既有 Prototype | `devtools/prototype/dml_gpu/{bench_dml.py,compare_quality.py,summarize_ab.py,provider_evidence.py,workflow_end_to_end.py,summarize_workflow.py}` — **未修改** |
| 環境 | Python 3.13.14、Windows 11 (22631)、Intel i5-7600K（4C/4T）、rapidocr-onnxruntime 1.4.4、onnxruntime 1.29.0、opencv-python 5.0.0.93、numpy 2.5.2；`get_config_power_save() == False`；ONNX providers 僅 `AzureExecutionProvider` / `CPUExecutionProvider` |

**既有工作區內容未被清理或覆蓋。** 本階段新增檔案（全部 untracked）：

- `devtools/benchmarks/cpu_ocr_phase2_probe.py`
- `devtools/benchmarks/cpu_ocr_phase2_before.json`
- `devtools/benchmarks/cpu_ocr_phase2_after.json`
- 本報告 `devtools/reports/cpu-ocr-phase2-profile-2026-12-10.md`
- 唯一修改的正式程式碼：`core/02_ocr_engine.py`（1 行刪除）

---

## 2. P0：RapidOCR 重複初始化狀態確認

### 2.1 修改前：問題仍存在（已確認事實）

`core/02_ocr_engine.py` 原 `:174` 與 `:176` 連續兩次 `_engine = RapidOCR(**kwargs)`，第一次實例被直接覆蓋丟棄。
git blame（第一階段已查）：`:176` 是省電模式提交 `78728e01` 時忘記刪除的舊行。

修改前實測（`cpu_ocr_phase2_before.json`，本行程 monkeypatch `RapidOCR` 計數，不改其行為）：

| 指標 | 實測值 |
|---|---:|
| `init_engine()` 總耗時 | **1047.392 ms** |
| RapidOCR 建構次數 | **2** |
| 各次建構耗時 | 507.476 / 419.300 ms |
| 重複浪費 | **419.300 ms（約 40%）** |
| 已有 engine 再呼叫（singleton guard） | 0.0033 ms |
| `reset_engine()` 後 lazy init 建構次數 / 耗時 | 2 次 / 995.442 ms |
| 省電模式 | False（未限制執行緒） |

### 2.2 修改：最小 diff

```diff
--- a/core/02_ocr_engine.py
+++ b/core/02_ocr_engine.py
@@ -173,8 +173,6 @@ def init_engine() -> None:
 
         _engine = RapidOCR(**kwargs)
 
-        _engine = RapidOCR(**kwargs)
-
         # 記錄實際版本供除錯：模組本身沒定義 __version__，改用套件中繼資料。
```

保留：模型 / 字典選擇（語系）、`provider` kwargs、`rec_img_shape` / `rec_batch_num`、省電 patch、
版本記錄、`resize_norm_img` monkey-patch、warmup、`_engine_lock`、singleton guard、失敗重啟、reset/lazy 路徑。

### 2.3 修改後：實測（已確認事實）

| 指標 | 實測值 |
|---|---:|
| `init_engine()` 總耗時 | **687.295 ms**（三次量測 588.105 / 623.622 / 687.295，建構本身的波動） |
| RapidOCR 建構次數 | **1** |
| 重複浪費 | **0** |
| singleton guard | 0.0031 ms |
| `reset_engine()` 後 lazy init | 1 次建構 / 622.614 ms |

下界比較（同一次工具執行前後）：`before` 1047.392 ms → `after` 687.295 ms，**改善約 34%**；
以第一階段同法量測（962.172 → 預估 548 ms）與本階段兩次乾淨量測交叉比對，量級一致。
**這是冷啟動改善，穩態吞吐量不變。**

### 2.4 初始化 / 重試 / Lock / 省電行為（程式碼 + 實測）

| 行為 | 位置 | 狀態 |
|---|---|---|
| singleton guard（`_engine is not None → return`） | `core/02_ocr_engine.py:128-132` | 實測 0.003 ms，正常 |
| lazy init 在 `_engine_lock` 內 | `core/02_ocr_engine.py:276-281` | reset→lazy 實測 1 次建構，正常 |
| 連續 5 次失敗重啟 | `core/02_ocr_engine.py:37-52` | 靜態確認：`_engine=None` 後呼叫 `init_engine()`；修改後只建構 1 次 |
| 省電模式 patch | `core/02_ocr_engine.py:94-115, 165-172` | 靜態確認；目前 False，未生效。已知限制：patch 以 class flag 提前 return，關閉後 reset 仍帶 2-thread 上限（第一階段 6.3） |
| `_ocr_executor` 單 worker + `_engine_lock` 全推論 | `core/02_ocr_engine.py:17, 276-281` | 設計如此，序列化；executor 提交成本第一階段實測約 0.1 ms |

### 2.5 既有測試是否驗證建構次數？

**沒有。** 以 `Grep` 搜尋 `tests/` 的 `RapidOCR(` / `engine.*build` / `build.*count` / `init.*count` / `singleton`，
無任何測試對 RapidOCR 建構次數做斷言；既有 `test_ocr_merge.py:205 test_merged_call_count_not_worse`
驗證的是 **OCR 呼叫次數**，不是引擎建構次數。因此本階段以隔離 benchmark 工具補上實證，
**但未新增正式測試**（本任務以調查為主，且限制不勉強修改產品）。

---

## 3. CPU OCR 完整呼叫鏈（唯讀追蹤）

```
capture_frame()                          core/17_capture_pipeline.py
  └─ 前景 mss → dxcam → GDI+padding；後台 PrintWindow（TimedCapture 背景 worker）
  └─ 第一階段實測：33 ms（Electron 測試視窗，非正式遊戲；本階段未重測）

MainLoop._process_rules()                core/05_main_loop.py:2778
  ├─ 每幀 reset：_frame_ocr_cache / chrome / client size     :2780-2782
  ├─ _prewarm_ocr_clusters()                                :2567-2646
  │    └─ union-find 合併 step-0 ROI → 每 cluster 一次 _ocr_region
  ├─ 各規則 step：
  │   ├─ _resolve_roi() 比例座標 → 像素                      :1031
  │   ├─ _ocr_region()  （全畫面 / superset / overlap 重用）  :891-961
  │   └─ _ocr_crop()                                        :963-992
  │        ├─ crop = img[y1:y2, x1:x2]  （numpy view，無 copy）
  │        ├─ _crop_hash() blake2b-16B + np.ascontiguousarray :235-238
  │        ├─ _frame_ocr_cache（同幀）/ _xframe_ocr_cache（跨幀，LRU 64）
  │        └─ _profiled_recognize()                          :994-1008
  │             └─ recognize(crop, preprocess=False, max_side_len=0, min_confidence=0.25)
  │                  core/02_ocr_engine.py:342 → _recognize_impl():287
  │                  ├─ _prepare_image(preprocess=False)     :237-265 → 不 copy、不縮放
  │                  ├─ _ocr_executor(max_workers=1).submit(_run_engine, img, False)
  │                  │    └─ _engine_lock（RLock，覆蓋整個推論）
  │                  │         └─ RapidOCR.__call__()        rapidocr_onnxruntime/main.py
  │                  │              ├─ load_img / preprocess / maybe_add_letterbox
  │                  │              ├─ auto_text_det → text_det（ONNX det）
  │                  │              ├─ get_crop_img_list
  │                  │              ├─ text_cls（use_cls=False，跳過）
  │                  │              ├─ text_rec（ONNX rec；rec_batch_num=1 → 每列一次 Run）
  │                  │              └─ get_final_res
  │                  └─ 後處理：min_confidence 過濾、_box_to_rect、_rescale_box、roi_offset
  ├─ match_image / find_text 比對 + Rule/Step 控制流程（stop/on_fail/verify）
  └─ scan_interval_ms（預設 500ms）等待 — sim_task 以 _TimeShim 略過
```

**序列化點兩層**：`_ocr_executor` 只有 1 個 worker，且 `_engine_lock` 從檢查實例持有到推論結束
（`02_ocr_engine.py:17, 276-281`）。全行程 `recognize()` 本質上是單一序列。

---

## 4. 各階段實測耗時（修改後，正式 CPU EP）

工具：`devtools/benchmarks/cpu_ocr_phase2_probe.py --tag after`，結果 `cpu_ocr_phase2_after.json`。
以 `time.perf_counter_ns()` 包住 RapidOCR 各方法（僅本行程 monkeypatch，行為不變），暖機後累計 n 次取平均。

### 4.1 固定成本 vs 隨影像尺寸增加的成本

| 尺寸（px） | recognize avg (ms) | `auto_text_det` | `text_rec` | `get_crop_img_list` | load/pre/post | 文字框數 |
|---|---:|---:|---:|---:|---:|---:|
| 100×50 | 3.846 | 3.569 | 0 | 0 | ~0.06 | 0 |
| 200×100 | 6.537 | 6.418 | 0 | 0 | ~0.01 | 0 |
| 400×200 | 21.649 | 21.419 | 0 | 0 | ~0.01 | 0 |
| 600×400 | 73.969 | 73.854 | 0 | 0 | ~0.01 | 0 |
| 1280×720 | 611.381 | 401.028 | 209.405 | 0.700 | ~0.02 | 5 |
| 1920×1080 | 1134.797 | 872.692 | 259.332 | 2.022 | ~0.03 | 12 |

**已確認事實**：

- **detection 是主成本**：1920×1080 佔 77%（873/1135 ms），1280×720 佔 66%；小 ROI（無文字框）時几乎 100%。
- **recognition 只在有文字框時發生**，且隨框數增加（0 → 5 框 209 ms → 12 框 259 ms）。
- OCR 前處理（`_prepare_image(preprocess=False)`、RapidOCR `preprocess` / `maybe_add_letterbox`）與
  後處理（`get_final_res`）皆在 **0.01 ms 以下**，不是瓶頸。
- 固定成本約 2～4 ms（通訊 / executor / lock / 小圖 det 基礎開銷）；其餘隨像素與框數增加。
- 1920×1080 vs 100×50：**約 295 倍**（1134.8 / 3.846）。

### 4.2 不必要的影像轉換 / 複製

| 檢查 | 結果 |
|---|---|
| `_prepare_image(preprocess=False)` | `img = image`，**不複製、不縮放**；正式路徑（`05_main_loop.py:997`）永遠走此分支 |
| `_ocr_crop` 的 crop | numpy slice（view），**不複製** |
| `_crop_hash` | `np.ascontiguousarray(crop).tobytes()` 會複製，但僅 cache miss 時付；600×400 約 1 ms 等級（第一階段實測 1.343 ms），本階段 cold miss 5.41 ms 中 hash 約 1 ms |
| `get_crop_img_list` | 1280×720 0.7 ms、1920×1080 2.0 ms；有成本但非主要 |
| `_pad_to_full()`（GDI fallback） | 第一階段指出仍走標題列舉，但主路徑 mss 成功不經過 |

---

## 5. 不同 ROI 尺寸的成本分布

本階段量測尺寸見第 4.1 節；真實 65 規則任務的 ROI 分布（`tests/data/fixture_task.json`，`capture_size=1920×1080`，`ratio_coords=true`）：

| 指標 | 值 |
|---|---|
| detect/compare steps | 21 |
| 像素尺寸範圍 | 73×30 ～ 395×77 |
| 中位面積 | 12,460 px² |
| 全畫面 ROI | **0**（全部 bounded，`roi_coord:"client"`） |
| 常見尺寸 | 98×63（3 個）、256×70（2 個），其餘各 1 個 |

→ 真實任務落在第 4.1 表的「小 ROI」區間（單次約 2～20 ms），**不是** 1280×720 / 1920×1080 的大圖區間。
這也是 DirectML 原型在真實任務反而變慢的原因（GPU 固定成本大於小圖推論收益，見既有補充報告）。

---

## 6. Cache hit / miss 實測（600×400）

| 情境 | 耗時 avg (ms) | OCR 呼叫 | cache hits | 說明 |
|---|---:|---:|---:|---|
| 冷 miss | 5.407 | 1 | 0 | 含 crop hash + 1 次 recognize |
| 同幀重複 | 0.007 | 0 | 1 | `_frame_ocr_cache` 直接命中 |
| 跨幀像素完全相同 | 0.103 | 0 | 1 | `_xframe_ocr_cache` hash 命中，只付 hash |
| 跨幀像素有變動 | 4.271 | 1 | 0 | hash 不同 → 重跑 OCR |

**已確認事實**：hash / cache 成本約為對應 OCR 的 1～20%（靜止畫面收益極大：5.4 ms → 0.1 ms；
變動畫面仍只多付約 1 ms hash）。本機數據不支持「hash 抵銷 OCR 收益」的說法。
注意：此情境是純 `_ocr_crop`，不含 superset / overlap union 重用路徑。

---

## 7. 重複工作與可改善項目盤點

### 7.1 已做過，不應重複開發（證據定位）

| 項目 | 位置 |
|---|---|
| OCR 步驟 0 預聚類合併 | `core/05_main_loop.py:2567-2646` |
| 跨幀內容快取（blake2b + LRU 64） | `core/05_main_loop.py:235-238, 975-991` |
| 同幀 superset / overlap union 重用 | `core/05_main_loop.py:928-959` |
| 5 候選尺度（避免 13 段全掃） | `core/11_template_matching.py:135-156` |
| match_image 平行預算 + 共享幾何 | `core/05_main_loop.py:2897-2963` |
| 省電模式執行緒上限 | `core/02_ocr_engine.py:94-115, 165-172` |
| 增量式執行日誌、每幀 hwnd 矩形、chrome 快取 | 見第一階段報告第 3 節 |

### 7.2 可安全合併的辨識工作：已合併（已確認事實）

以真實任務的 15 個 step-0 detect/compare ROI 跑與 `_prewarm_ocr_clusters` 相同的 union-find：

- 15 個 ROI → **6 個 cluster**（大小 9 / 2 / 1 / 1 / 1 / 1）。
- 最大 cluster：9 個 ROI（個別面積總和 160,096 px²）→ 單一 bbox 395×76 = 30,020 px²，**1 次 OCR**。
- 工作流實測 OCR **4.45 次/幀**、cache hit **18.6 次/幀**。

→ 「再多合併一點」的空間很小；把大 cluster 拆小反而會增加 OCR 呼叫數，**不建議**。

### 7.3 已排除：`rec_batch_num` 提高

模型 input 固定 `[1,3,48,320]`；第一階段實測 batch>1 直接 ONNX `INVALID_ARGUMENT`，
觸發 5 次失敗後自動重啟並還原 batch=1。本階段未重試。**方向上行空間為零**，除非重匯模型（超出授權）。

### 7.4 序列化：設計，不是 bug

`_ocr_executor` 單 worker + `_engine_lock`。第一階段實測 executor 本身僅約 0.1 ms，
不是 overhead 來源；但它讓多 ROI / 多規則無法平行。依限制不得直接增加 worker，
且 RapidOCR / ONNX 並發安全尚未證明（見第 10 節）。

---

## 8. 真實工作負載驗證與代表性限制

### 8.1 工作流實測（修改後，`cpu_ocr_phase2_after.json`）

負載：`tests/data/fixture_task.json`（65 規則、5 群組、6 背景規則）+ `sim_task` 機制 +
`tests/data` 核心 4 幀 + seed 1、40 幀；動作 stub（不碰真滑鼠 / 真視窗）。

| 指標 | 實測 |
|---|---:|
| 幀耗 avg / p50 / p95 | 260.807 / 256.965 / 436.460 ms |
| 第 3～40 幀（穩態）avg | 257.143 ms |
| 第 1 幀 | 405.0 ms |
| 第 2 幀 | 255.8 ms |
| OCR | 4.45 次/幀、150.3 ms/幀（**57.6%**） |
| cache hit | 18.6 次/幀 |
| Rule Engine + 其他（幀耗 − OCR） | 約 110.5 ms/幀（42.4%） |
| 動作 | activate 26、key 26（stub 計數） |

工作流分段（5 幀抽樣，包 det/rec wrapper，**僅供佔比參考**）：det 51.6 ms/frame、
rec 174.6 ms/frame、det 呼叫 28 次、rec 呼叫 12 次；det+rec ≈ 226 ms 與 ocr_ms 233.7 ms 量級一致。
28 次 det 包含部分無文字框呼叫（該情況不進 rec，故 rec 12 < det 28）。

### 8.2 四類時間的明確區分（不得混淆）

| 類別 | 本階段對應 | 備註 |
|---|---|---|
| Cold Start | init 段 687.295 ms（修改後） | 含 RapidOCR 建構 + ONNX session + 引擎內部 warmup；**未計入工作流幀耗** |
| First Inference | 工作流第 1 幀 405.0 ms | 本工具 sections 順序使 engine 已在 cache 段初始化；**此值不含 cold start** |
| Warm Inference | 工作流第 2～40 幀 | 穩態 257 ms |
| End-to-End | 本報告**未量測**完整 E2E（cold + first + warm + 工作流在同一計時區間） | 既有補充報告有 DML/CPU 的 1/10/100 幀 E2E，但那是另一組 prototype 環境 |

> 既有 `sim_task` 報告的「首幀 2685.5 ms / 穩態 352.2 ms」是在乾淨行程中 lazy init，
> 首幀**含冷啟動**；其 352.2 ms 是排除首幀後平均。本工具的 257 ms 是 engine 已初始化後的穩態，
> 兩者不是同一個生命週期切片，**不可直接比較**。

### 8.3 代表性限制（誠實揭露）

1. `make_main_loop()` 以 `MainLoop.__new__` 跳過正式 `__init__`（`tests/conftest.py:25`），
   工作流沒有 `capture_frame()`、沒有 GUI 執行緒 GIL 競爭、沒有真輸入、沒有 `scan_interval_ms` 等待。
2. `sim_task` 以隨機切換 4 張核心幀，缺乏實機的時間鄰近性；數字偏悲觀。
3. 65 規則全部是小 ROI；**不能代表全畫面 detect 工作負載**（後者單次 1135 ms）。
4. 本階段未重新量測 capture；既有 33 ms 是 Electron 測試視窗，不是遊戲，PrintWindow 能否用依遊戲而異。
5. 桌子上的動作是 stub；執行日誌、QTimer、1Hz setIcon 等 GUI 成本未計入。
6. 量測(i5-7600K / 4C4T / ORT 1.29.0 CPU)不能外推到別的 CPU / GPU。

---

## 9. 最值得優先改善的 1～3 項（含預期收益、風險、驗證方式）

### ① 移除重複 RapidOCR 建構 — **已修正並驗證**

- **狀態**：已完成（本報告第 2 節）。
- **實測收益**：冷啟動 1047 → 687 ms（−34%；單次建構節省約 419 ms）；穩態 0。
- **風險**：極低；只刪一行，不碰推論 / 模型 / 控制流程。
- **驗證**：`cpu_ocr_phase2_before.json` / `after.json` 的建構次數 2→1；相關 162 passed、全套 1922 passed / 13 skipped。
- **殘留風險**：無既有測試驗證建構次數（第 2.5 節）；未來重構可能重新引入，建議日後補一條獨立測試。

### ② 避免大 ROI / 全畫面 detect（工作負載面，不是程式優化）

- **證據**：1920×1080 單次 1135 ms，det 873 ms（77%）；真實 65 規則任務已全部 bounded ROI，
  單次 2～20 ms。兩者是 60～295 倍差距。
- **預期收益（推估）**：若把全畫面 detect 改為 bounded ROI，單次可從約 1135 ms 降到 74～100 ms
  （15～12 倍）；既有報告已有此警告。
- **風險**：**高**——這改變使用者工作負載與精度，不是「相同條件下的優化」；
  不能偷偷改 ROI 或降低精度。
- **驗證方式**：只能由使用者重新框選 ROI，並以真機 A/B（真 app + F8，兩版交替 ≥90s，
  比較 `[perf]` 幀耗 / 執行緒 CPU）驗證；不得以本報告數字宣稱已達成。

### ③ 多 ROI OCR 平行化 — **尚未驗證，明確不建議直接做**

- **證據**：OCR 序列化於單 worker + `_engine_lock`（`02_ocr_engine.py:17, 276-281`）；
  4.45 次/幀、150.3 ms/幀；executor 本身僅約 0.1 ms。
- **預期收益（推估）**：4C/4T 上最多約 2～4 倍 OCR 部分；但 rec 每列一次 Run、
  ONNX session 並發行為未知。
- **風險**：**高** —— RapidOCR 的 `TextRecognizer` / `TextDetector` / monkey-patch 過的
  `resize_norm_img` 是否有可變狀態**尚未證明**；依限制不得直接增加 worker。
- **驗證方式**：先做並發壓力測試 + 逐位元結果等價 + `test_prematch_equiv.py` / 規則順序測試；
  證明安全後再談 worker；若需多實例，先評估記憶體增量。

> **已排除，不再嘗試**：`rec_batch_num` 提高（模型固定 batch=1）；DirectML / GPU（既有 prototype
> 在真實小 ROI 任務慢 1.35～2.70 倍，且本階段禁止引入）；再細切 ROI cluster（已合併，見 7.2）。

---

## 10. 已確認事實 / 推測 / 尚未驗證

### 已確認事實（有程式碼或量測證據）

- P0 修改前 2 次建構、浪費 419.3 ms；修改後 1 次、浪費 0（`cpu_ocr_phase2_*.json`）。
- singleton guard、reset/lazy init、5 次失敗重啟路徑、省電 patch 的程式碼位置與行為（第 2.4 節）。
- 無既有測試驗證建構次數（Grep 證據）。
- 完整呼叫鏈與各方法耗時（第 3、4 節，工具分段量測）。
- det 為主成本；pre/post 前處理 <0.01 ms；rec 只在有文字框時發生。
- cache 四情境的耗時 / OCR 呼叫 / hits（第 6 節）。
- 真實任務 15 個 step-0 ROI → 6 clusters，最大 cluster 9→1 次 OCR（7.2 節）。
- 全套 pytest 1922 passed / 13 skipped。

### 推測（未實測，不當成結論）

- 「把全畫面 ROI 改 bounded 可達 12～15 倍」是依單次 OCR 數字外推，**未做真機 A/B**。
- 「多 ROI 平行化最多 2～4 倍」是依 4C4T 上限推估，**未證明執行緒安全**、未實測。
- 固定成本約 2～4 ms 是依小 ROI 數字推估，未做嚴格擬合。

### 尚未驗證 / 風險

- **真實 GUI / 遊戲工作流**：本階段未量測；工作流量測不含 capture、GUI GIL、真輸入、scan interval。
- **完整 End-to-End（cold + first + warm 同一計時區間）**：本報告未量測。
- **省電模式實際來回切換**：目前 False，patch 無法回復的已知問題未在本階段修復或驗證。
- **建構次數的自動化回歸防護**：未新增正式測試（本任務限制不勉強修改產品）。
- **Web/i18n/canonical class identity / Stop / on_fail / Release**：本階段只改一行建構，
  全套測試通過；但未針對 DML / GPU 路徑做任何驗證（本階段禁止引入）。
- **不同硬體**：所有數字僅代表 i5-7600K / ORT 1.29.0 CPU。

---

## 11. 實際執行命令與產出

```powershell
# 開始前檢查
git branch --show-current; git rev-parse HEAD; git remote -v
git status --short --branch; git diff --stat; git diff --cached --stat
git log --oneline -20

# 工具建立與 lint（只針對本次改動檔案）
uv run ruff check --fix devtools/benchmarks/cpu_ocr_phase2_probe.py
uv run ruff format devtools/benchmarks/cpu_ocr_phase2_probe.py

# 修改前 P0 量測
uv run python devtools/benchmarks/cpu_ocr_phase2_probe.py --tag before --sections init

# 修改（core/02_ocr_engine.py 刪 1 行）後 lint + 完整量測
uv run ruff check --fix core/02_ocr_engine.py devtools/benchmarks/cpu_ocr_phase2_probe.py
uv run ruff format core/02_ocr_engine.py devtools/benchmarks/cpu_ocr_phase2_probe.py
uv run python devtools/benchmarks/cpu_ocr_phase2_probe.py --tag after

# 回歸測試
uv run python -m pytest --no-cov -q tests/test_ocr_merge.py tests/test_ocr_precluster.py `
  tests/test_ocr_debug_text_diff.py tests/test_main_loop.py      # 162 passed
uv run python -m pytest --no-cov -q                               # 1922 passed / 13 skipped
```

**修改檔案**：`core/02_ocr_engine.py`（1 行）、新增 3 個 benchmark 檔 + 本報告。
**報告路徑**：`devtools/reports/cpu-ocr-phase2-profile-2026-12-10.md`。
**本階段未 commit / push**（依 AGENTS.md 工作完成規範，由使用者決定何時提交）。

---

**最後更新**：2026-12-10。本報告為新檔，未覆蓋既有報告；既有 untracked 工作區內容完整保留。
