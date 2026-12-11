# OCR Trigger Clicker — 效能最佳化審計（2026-12-09）

> **本報告為第一階段調查**：只讀程式碼、建立 Benchmark、量測與提出方案。
> **未修改任何正式產品程式碼、未降低測試標準、未 commit / push。**
> 所有「預估效益」皆為推估，**不等於實測**；已量測者明確標註「實測」。

---

## 1. Repository branch / HEAD / 環境

| 項目 | 值 |
|---|---|
| branch | `master` |
| HEAD | `6fdc3d321f166b41860ba1566da3994aa2db6cff` |
| origin/HEAD、origin/master | 同一個 commit（同步） |
| 工作區 | 完全乾淨（無 staged / unstaged / untracked，開始時） |
| 專案版本 | `pyproject.toml` = 0.4.9；最新 tag `v0.4.9` |
| Python | 3.13.14 (MSC v.1944 64-bit) |
| OS | Windows 11 (NT 10.0.22631) |
| CPU | Intel Core i5-7600K @ 3.80 GHz，**4C / 4T** |
| RAM | 17,142,669,432 bytes（約 15.97 GiB） |
| GPU | NVIDIA GeForce RTX 3060（**但 ONNX Runtime 目前無 DML provider，見下**） |
| 關鍵依賴（實測版本） | rapidocr-onnxruntime 1.4.4、onnxruntime 1.29.0、opencv-python 5.0.0.93、numpy 2.5.2、mss 10.2.0、PyQt6 6.11.0 |
| ONNX available providers | `['AzureExecutionProvider', 'CPUExecutionProvider']` — **無 DirectML** |
| 省電模式 | `get_config_power_save() == False`（目前未限制 OCR 執行緒） |

**測試基準（修改前）**：`uv run python -m pytest --no-cov -q` →
**1922 passed, 13 skipped, 2 warnings in 117.28s**。警告為已知 i18n missing key 與 mss deprecation，非失敗。

**本階段新增檔案（全部 untracked，未 commit）**：
- `devtools/benchmarks/perf_audit_bench.py` / `perf_audit_bench_results.json`
- `devtools/benchmarks/ocr_batch_probe.py` / `ocr_batch_probe_results.json`
- `devtools/benchmarks/sim_task_audit_40f.json`
- 本報告 `devtools/reports/performance-optimization-audit-2026-12-09.md`

既有報告（`devtools/benchmarks/phase3b_bench.py` / `phase3b_bench_results.json`）**未被覆蓋**。

---

## 2. 現行效能架構與資料流

```
GUI 主執行緒 (PyQt6)
  ├─ QTimer 1s：狀態列 / perf 標籤（唯讀 PerformanceMonitor）
  ├─ QTimer 500ms：執行日誌面板（增量附加，gui/execution_log_widget.py:81-103）
  └─ WorkerSignals（AutoConnection → queued）← 主迴圈 callback
        │
        ▼
MainLoop（獨立 daemon threading.Thread，core/05_main_loop.py:3291-3292）
  ├─ capture_frame() ──► TimedCapture 背景 worker（PrintWindow，timeout 0.5s）
  │                    前景 mss → dxcam → GDI+padding
  ├─ 每幀快取 reset：_frame_ocr_cache / chrome / client size（:2780-2782）
  ├─ _prewarm_ocr_clusters()：union-find 合併步驟 0 ROI（:2567-2646）
  ├─ _process_rules()：OCR + match_image + rule engine（:2778）
  │     ├─ OCR：_ocr_region / _ocr_crop → recognize()
  │     │        └─ ThreadPoolExecutor(max_workers=1) → _run_engine()
  │     │              └─ _engine_lock（RLock）包住整個 ONNX inference
  │     └─ match_image：惰性 ThreadPoolExecutor(min(8, cpu)) 預匹配（:2897-2898）
  └─ scan_interval_ms（預設 500ms，下限 100ms）→ 上限約 10 輪/秒
```

**重要：OCR 序列化點有兩層**——`_ocr_executor` 只有 1 個 worker（`core/02_ocr_engine.py:17`），
且 `_engine_lock` 從檢查實例一直持有到推論結束（`02_ocr_engine.py:276-281`）。
所以全行程的 `recognize()` 呼叫本質上是單一序列。

---

## 3. 已完成最佳化（避免重複開發）

| 已完成項目 | 證據（file:line） |
|---|---|
| 增量式執行日誌面板（不再每 tick 重建） | `gui/execution_log_widget.py:81-103`；`docs/dev/TECHNICAL.md:127`；`CHANGELOG.md:167` |
| 每幀 hwnd 矩形，移除標題列舉 | `core/05_main_loop.py:3125-3129`；`core/01_screenshot.py:268-283`；`TECHNICAL.md:128` |
| chrome offset / client size 每幀快取、平行群組共享預運算 | `core/05_main_loop.py:1010-1029, 2781, 2899-2903`；`TECHNICAL.md:119` |
| PrintWindow 搬到 TimedCapture 背景 worker | `core/17_capture_pipeline.py:143-231`；`core/05_main_loop.py:3068-3091` |
| Pool shutdown 由 loop 執行緒擁有 | `core/05_main_loop.py:3259-3263` |
| OCR 步驟 0 預聚類合併（15→7~9 次/幀） | `core/05_main_loop.py:2567-2646`；`CHANGELOG.md:405, 422, 518` |
| OCR 跨幀內容快取（blake2b + LRU 64） | `core/05_main_loop.py:235-238, 388-391, 975-991`；`CHANGELOG.md:537` |
| 同幀 ROI superset / overlap union 重用 | `core/05_main_loop.py:928-959`；`CHANGELOG.md:537` |
| match_image 平行預算 + 共享幾何（快約 2 倍） | `core/05_main_loop.py:2897-2963`；`CHANGELOG.md:534-535` |
| 5 候選尺度（傳承 capture_size），避免 13 段全掃 | `core/11_template_matching.py:135-156` |
| inline 模板解碼 LRU 64 | `core/11_template_matching.py:121-127`；`CHANGELOG.md:538` |
| 省電模式（OCR intra-op 執行緒上限 2） | `core/02_ocr_engine.py:94-115, 165-172`；`CHANGELOG.md:299` |
| faulthandler + excepthook | `gui/06_gui_main.py:10568-10578` |
| 靜畫 frame-diff 略過 OCR、閱讀警告 | `core/05_main_loop.py:3176-3187, 1086-1094` |
| onedir 冷啟動 6.81s → <1s | `CHANGELOG.md:716, 736` |

**結論**：提到的「GUI 重建」「每幀列舉視窗」「ROI 合併」「模板快取」「平行預算」都已經做過，
不應列為新增建議。

---

## 4–5. 實測瓶頸、耗時與資源占比

### 方法與分層

| 層級 | 工具 / 腳本 | 說明 |
|---|---|---|
| 純函式 | `devtools/benchmarks/perf_audit_bench.py` A/D/G | init、影像前處理、hash、快取命中 |
| 模組整合 | 同腳本 B/C/E/F/H/I/J | OCR、模板比對、規則數、截圖 |
| 任務整合 | `sim_task.py --frames 40 --seed 1` | 65 條真實規則、動作 stub |
| 合成 GUI GIL | 同腳本 K（offscreen QApplication + QTimer） | **不是**真實 GUI / 遊戲量測 |
| 既有基準 | `phase3b_bench_results.json`（2026-11-10） | 交叉比對用 |

全部使用 `time.perf_counter_ns()`；每組預熱後量測， report min / avg / p50 / p95 / p99 / max / stdev。
硬體與環境寫入 `perf_audit_bench_results.json::meta`。

### 4.1 OCR 是主要瓶頸（實測）

| 工作負載 | avg (ms) | p50 | p95 | p99 | n |
|---|---:|---:|---:|---:|---:|
| 全畫面 1280×720 | 764.128 | 732.525 | 987.389 | 1031.014 | 8 |
| 全畫面 1600×900 | 1013.455 | 1024.068 | 1255.547 | 1315.859 | 7 |
| 全畫面 1920×1080 | **1231.896** | 1170.448 | 1415.245 | 1421.152 | 6 |
| ROI 200×100 | 8.692 | 6.027 | 31.712 | 32.018 | 20 |
| ROI 600×400 | 96.632 | 94.241 | 123.766 | 125.889 | 12 |
| ROI 1280×720 | 654.032 | 617.611 | 818.565 | 841.926 | 6 |

- 全畫面 vs 小 ROI：**約 142 倍差距**（1231.9 / 8.7）。
- 既有基準（2026-11-10）全畫面 avg 1092.723 ms、小 ROI avg 6.096 ms，方向一致。
- 極大 p95/p99 來自文字框數量與推論批次，非排程抖動（見 6.4）。

**任務整合（`sim_task.py`，seed 1，40 幀，65 條規則）**：
穩態幀耗 **352.2 ms**（p50 345.3 / p95 670.6 / 最大 2685.5 含首幀暖機）；
OCR **4.45 次/幀、256.8 ms/幀 → 佔 `_process_rules` 約 73%**。
55 條規則從未命中、5 條從未被評估（被前面規則擋住）。

> 注意：sim_task 不含 capture、GUI 執行緒、真輸入，不能取代真機 A/B（見附錄 A）。

### 4.2 冷啟動（實測）

| 指標 | 值 |
|---|---:|
| `init_engine()` 總耗時 | **962.172 ms** |
| RapidOCR 建構次數 | **2** |
| 每次建構 | 418.324 ms / 414.510 ms |
| 重複建構浪費 | **414.510 ms（43.1%）** |
| 已有引擎時再呼叫 `init_engine()` | 0.0031 ms（singleton guard 正常） |

### 4.3 影像前處理 / Hash / 快取（實測）

| 項目 | avg (ms) | p95 | 備註 |
|---|---:|---:|---|
| `_prepare_image(preprocess=False)` | ~0.000 | — | 正式路徑（`05_main_loop.py:997`）完全跳過 |
| `_prepare_image(preprocess=True)` 全畫面 | 6.321 | — | 非正式路徑 |
| `_crop_hash` 200×100 | 0.100 | 0.113 | |
| `_crop_hash` 600×400 | 1.343 | 1.779 | |
| `_crop_hash` 1920×1080 | **14.981** | 19.815 | 每幀全畫面 detect 都要付 |

**快取情境（真 `MainLoop._ocr_crop`，600×400）**：

| 情境 | 耗時 | OCR 呼叫 |
|---|---:|---:|
| 冷 miss | 16.188 ms | 1 |
| 同幀重複 | 0.005 ms | 0 |
| 跨幀像素完全相同 | 0.081 ms | 0 |
| 跨幀像素有變動 | 4.647 ms | 1 |

→ hash 成本約為對應 OCR 的 **1.0～1.4%**，即使畫面持續變動也不構成主要瓶頸。
「hash 抵銷 OCR 收益」在本機數據上**不成立**；但靜止畫面上的收益極大（16 ms → 0.08 ms）。

### 4.4 ThreadPoolExecutor 與 GIL（實測）

| 比較 | avg (ms) | 結論 |
|---|---:|---|
| `recognize()` 經 executor | 63.585 | |
| 直接呼叫 `_run_engine()` | 63.721 | 差異 −0.136 ms（噪訊）→ **executor 提交/等待成本可忽略** |
| 合成 GUI idle | 66.855 | |
| 合成 GUI busy（QTimer 重建 20000 dict） | 77.767 | +16.3%，非 3 倍等級 |

→ 不應以「增加 executor worker」當作第一個動作；它省不到時間，還會踩到 ONNX 執行緒安全問題。

### 4.5 模板比對與規則數（實測）

| 工作負載 | avg (ms) | p95 |
|---|---:|---:|
| ROI 600×400，5 候選（正式路徑） | 32.977 | 36.390 |
| 全畫面，5 候選 | **268.556** | 269.818 |
| ROI 600×400，13 尺度（legacy） | 80.270 | 81.406 |

- 全畫面 ROI 是限定 ROI 的 **8.14 倍**；13 尺度是 5 候選的 **2.43 倍**（13 尺度已被現行程式避免）。

| 合成 detect 規則數 | 全 miss 總耗時 | 每條 | 全 hit 總耗時 | 額外 OCR |
|---:|---:|---:|---:|---:|
| 10 | 99.7 ms | 9.97 | 51.1 ms | 1 |
| 20 | 102.8 ms | 5.14 | 65.2 ms | 1 |
| 50 | 331.4 ms | 6.63 | 54.4 ms | 1 |
| 80 | 528.1 ms | 6.60 | 52.8 ms | 1 |

→ 規則數增加的成本近似線性（每條小 ROI ≈5～10 ms），**真正炸裂的是全畫面 ROI**。
快取命中時，N 條規則退化成「1 次 OCR + N 次 0.1ms 等級的 filter」。

### 4.6 截圖（實測）

| 模式 | avg (ms) | 視窗 |
|---|---:|---|
| 前景 `pynput`（mss） | 33.054 | 1936×1096 OpenCode 視窗 |
| 後台 `frida`（PrintWindow） | 33.042 | 同上 |

→ 兩模式成本相近；對「只有小 ROI 的任務」，**截圖 33 ms 已大於單次小 ROI OCR 8.7 ms**。
但這是在測試用 Electron 視窗量到，不能推論所有遊戲。

---

## 6. 已確認的程式碼問題（有程式碼 / 數據證據）

### 6.1 重複建立 RapidOCR（明確 bug）

`core/02_ocr_engine.py:174` 與 `:176` 連續兩次 `_engine = RapidOCR(**kwargs)`，
第一次實例直接被覆蓋丟棄。**git blame**：`:174` 來自 `78728e01`（2026-08-22 省電模式提交），
`:176` 是舊行（`10d98e99`）——新增時忘了刪舊行。

實測：2 次建構、浪費 **414.510 ms**、約 43% 冷啟動時間。
影響路徑：每次 `init_engine()`（含 failure restart `02_ocr_engine.py:41-47`、省電切換 `gui/06_gui_main.py:5931-5936`）。
這是**冷啟動**問題，不影響穩態吞吐量。

### 6.2 `provider=` 參數是 no-op（實測 + 函式庫碼）

`core/02_ocr_engine.py:153` 傳 `provider=["DmlExecutionProvider","CPUExecutionProvider"]`，
但 installed rapidocr 1.4.4 的 `OrtInferSession` 是由 `use_cuda` / `use_dml` 決定 provider
（`.venv/.../utils/infer_engine.py:36-47, 68-93, 131-133`），沒傳 `use_dml` 就不會選 DML。
實測 `onnxruntime.get_available_providers()` 也只有 CPU/Azure → **目前 RTX 3060 完全沒被用到**。
意圖與行為不一致，屬設定錯誤（不是效能退化本身）。

### 6.3 省電模式 patch 無法回復

`_apply_power_save_thread_limit()`（`02_ocr_engine.py:94-115`）以
`getattr(infer_engine.SessionOptions, "_power_save_patched", False)` 提前 return，
關掉省電模式後再 `reset_engine()`，新建的 session 仍帶 2-thread 上限。
目前設定為 False，所以尚未生效；來回切換設定會出現「警告已關閉但仍慢」的狀態。

### 6.4 `rec_batch_num=1` 是模型限制，不是可調參數（已排除的優化方向）

`core/02_ocr_engine.py:156` 明確設 `rec_batch_num=1`；
rapidocr `ch_ppocr_rec/text_recognize.py:40,60-93` 會依此把文字列切成 batch，
`rec_batch_num=1` 代表**每一列各自一次 session Run**。
全畫面 1920×1080 測到 12 個文字框 → 12 次以上的 rec 推論，是 1232 ms 的主要來源之一。

**實測把 `rec_batch_num` 改成 2 直接失敗**：`recognize_detailed()` 回 `status="error"`，
原因為 `Got invalid dimensions for input: x ... index: 0 Got: 2 Expected: 1`；
rec ONNX 模型輸入形狀固定為 `[1, 3, 48, 320]`（實測 `session.get_inputs()`）。
失敗達 5 次會自動重啟引擎（`02_ocr_engine.py:41-47`），重啟後又回到 batch=1。
所以探測中「batch≥2 的結果與 batch=1 逐位元相同」其實是**重啟後的 batch=1 結果**，
不是批次化成功。此方向上行空間為零，除非重新匯出可變 batch 的模型（超出本階段範圍）。
（證據：`ocr_batch_probe_results.json` 的 `statuses`；模型 input shape 與錯誤訊息為實際執行所得。）

### 6.5 序列化是設計，不是 bug（但限制上行空間）

`_ocr_executor` 單 worker + `_engine_lock` 覆蓋整個 inference（`02_ocr_engine.py:17, 276-281`）。
實測 executor 本身只增加約 0.1 ms，**不是 overhead 來源**；它讓多 ROI / 多規則的 OCR 無法平行。

### 6.6 其他已確認的小問題

- `_pad_to_full()`（`core/17_capture_pipeline.py:20-29`）在 GDI fallback 用 title-based
  `get_window_rect` + `get_window_client_offset`，是 HOT path 上少數仍走標題列舉的位置；已被
  `TECHNICAL.md:128` 列為 GIL 風險。主路徑（mss 成功）不經過這裡。
- `TimedCapture` 在 busy 時回傳舊結果（`17_capture_pipeline.py:207-211`），模式切換瞬間可能拿到舊參數幀；無測試覆蓋。
- `gui/06_gui_main.py:8030-8036` 每秒走完整規則樹並無條件 `setIcon`（1Hz，成本隨規則數線性）。
- `faulthandler.dump_traceback_later()` 只存在文件（`TECHNICAL.md:130`），沒有接到執行期。

---

## 7. 尚待驗證的推測（明確標註，不當成結論）

### 7.1 已排除：提高 `rec_batch_num`（實測不可行，不建議再嘗試）

兩輪探測（第一輪與 `sim_task` 並行、第二輪乾淨）都出現相同模式：
batch=2/4/6/8/16 的前 4 次呼叫 `status="error"`，第 5 次才 `ok`。
原因是 rec ONNX 模型輸入固定 `[1,3,48,320]`，batch>1 直接 `INVALID_ARGUMENT`，
而 5 次失敗會自動重啟引擎並把 `rec_batch_num` 還原成 1。
乾淨輪 avg（batch=1/2/4/6/8/16 = 1021.57 / 1259.63 / 1249.16 / 1125.64 / 1119.79 / 1127.83 ms）
因此**不可解讀為批次化速度**——多數是錯誤路徑與重啟成本。
結論：**不列為改善方向**；若未來要試，必須先重新匯出 dynamic-batch rec 模型並做精度等價，
超出本階段範圍。工具與原始數據保留在 `ocr_batch_probe.py` / `ocr_batch_probe_results.json`。

### 7.2 啟用 DirectML / GPU

需要安裝 `onnxruntime-directml` 並讓 rapidocr 走 `use_dml=True`（或正確路由 provider）。
硬體有 RTX 3060，但本機 onnxruntime 1.29.0 無 DML provider，**本階段無法實測**。
若成型，ONNX 推論可望從 4C CPU 移到 GPU；潛力 >3x，但依賴使用者的 GPU 與驅動，需保留 CPU fallback。

### 7.3 多 ROI OCR 平行化

ONNX Runtime session 的 `Run()` 一般被認為執行緒安全，但 RapidOCR 的 `TextRecognizer` /
`TextDetector` 是否有可變狀態、monkey-patch 過的 `resize_norm_img` 是否安全，
**尚未驗證**。目前 `_engine_lock` 覆蓋整個推論，且只有 1 個 worker。
若證明安全，可為 4.45 次/幀的任務節省最多約 4 倍（4C/4T 上限）——但正確性風險也最高。
**依限制，不得直接增加 worker，必須先做執行緒安全證明。**

### 7.4 其他低優先假設

- 模板檔案 `cv2.imread` / `build_color_mask` 每幀重做（`11_template_matching.py:228, 240-241`），
  只有 inline b64 走 LRU（`:121-127`）；65 條規則的 fixture 可能發生 >64 模板的 LRU thrash。
- 1Hz 規則樹 `setIcon` 全量走訪（`06_gui_main.py:8030-8036`）會吃 GIL，但 1Hz 下量級未測。
- `_rules_lock` 在 `_load_rules` 期間持有跨檔案 I/O（`05_main_loop.py:653-669`），GUI 編輯時可能短暫擋住 loop。

---

## 8. 各改善方向：預估效益 vs 實作成本

| 方向 | 狀態 | 預估效益（**非實測**） | 成本 | 風險 |
|---|---|---|---|---|
| 刪除 `02_ocr_engine.py:176` 重複建構 | **已證實 bug** | 冷啟動 962→約 548 ms（−43%）；穩態 0 | 1 行 | 極低，不碰推論 |
| ~~`rec_batch_num` 1→6/8~~ | **已實測排除** | 0：模型 input 固定 batch=1，>1 直接 ONNX error 並觸發失敗重啟 | — | 別再試，除非重導模型 |
| 啟用 DirectML（需 dependency） | 假設 | OCR 推論可能 >3x（GPU）；需保留 CPU fallback | 中（依賴 + provider 路由） | 中高：跨機器 GPU 差異 |
| 多 ROI OCR 平行（先證執行緒安全） | 假設 | 4.45 次/幀任務最多約 2～4x（4C 上限） | 高 | 高：ONNX/RapidOCR 執行緒安全未證；可能需多實例（記憶體上升） |
| 全畫面 detect 改為強制/引導 ROI | 已有警告，行為變更 | 全畫面 1232→97 ms（12.7x）或 →8.7 ms（142x） | 低～中 | 高：改變使用者工作負載與精度，不符合「相同工作負載」 |
| `_crop_hash` 省一次 copy / 取樣 hash | 已量測成本 | 全畫面約省 5～15 ms/幀（0.4～1.2%） | 低 | 低，但動到正確性前提 |
| 模板檔案 decode / color mask cache | 假設 | 大型並行群組可能省數 ms/幀 | 低 | 低 |

---

## 9. 是否有 200% 整體效能提升的可能？

**目前沒有任何「已證據支持、安全、單一」的變更可達成 3 倍整體提升。**

- 以真實 fixture 為例：352.2 ms/幀 → 要達 3 倍需降到約 117 ms，等於要把 256.8 ms 的 OCR
  降到約 22 ms（約 **11.6 倍**）。單靠移除重複建構（只影響冷啟動）或 executor 調整（省 0.1 ms）不可能。
- 有機會觸及 3 倍的路徑只剩三條，且都不滿足「已驗證」：
  1. **GPU / DirectML**（需依賴變更，本機無 DML provider 可測）；
  2. **多 ROI OCR 平行**（需先證明 ONNX / RapidOCR 執行緒安全；批次化已實測排除）；
  3. **限制全畫面 ROI**（本質是改變工作負載，不算相同條件下的 3 倍）。
- 對「小 ROI、少 detect 規則」的輕量任務，瓶頸已變成截圖（33 ms），
  目前看不到 3 倍空間。

**誠實結論**：可預期的是「特定工作負載（全畫面 detect、冷啟動）有 1.4～2 倍，
樂觀情境有 2～3 倍的候選方案」；**不得對外宣稱已達成 200%**。

---

## 10. 建議優先實作的前三項

### 1）移除重複的 `RapidOCR(**kwargs)`（`core/02_ocr_engine.py:176`）

- **證據**：程式碼重複 + blame + 實測 2 次建構 / 414.51 ms 浪費。
- **效益**：冷啟動 −43%；不影響穩態。
- **成本**：1 行；風險極低。
- **定位**：這是「bug fix」，不是效能取捨，應最先做。

### 2）把 DirectML provider 真正接上（保留 CPU fallback）

- **證據**：`02_ocr_engine.py:153` 的 `provider=` 是 no-op；本機 RTX 3060 未使用；provider 清單無 DML。
- **效益推估**：OCR 推論可能 >3x；是目前唯一有機會碰到 200% 目標的單一路徑。
- **成本**：依賴變更（`onnxruntime-directml`）+ provider 路由 + 跨平台 fallback。
- **必須先做**：在兩台以上機器（有/無 GPU）實測，確認精度不變、CPU fallback 正常。

### 3）多 ROI OCR 平行化（先證明執行緒安全，再談增加 worker）

- **證據**：OCR 序列化於 `_ocr_executor` 單 worker + `_engine_lock`（`02_ocr_engine.py:17, 276-281`）；
  executor 本身約 0.1 ms，不是 overhead 來源；真實 fixture 有 4.45 次/幀 OCR（256.8 ms）。
- **效益推估**：4.45 次/幀任務在 4C/4T 上最多約 2～4x。
- **成本**：高；需並發壓力測試 + 逐位元結果等價，可能需要少量獨立實例。
- **必須先做**：證明 ONNX session 與 RapidOCR（含 monkey-patch 過的 `resize_norm_img`）可安全並發；
  依限制**不得直接增加 worker**；若需多實例，先評估記憶體增量是否可接受。

> 已排除的方向：`rec_batch_num` 提高——rec 模型 input 固定 `[1,3,48,320]`，
> 實測 batch>1 直接 ONNX `INVALID_ARGUMENT` 並觸發失敗重啟（見 7.1），不建議再嘗試。

---

## 11. 各項改善的回歸風險與測試要求

| 改善 | 必須通過的測試 | 禁止破壞的行為 |
|---|---|---|
| 移除重複建構 | `tests/test_ocr_merge.py`、`test_ocr_precluster.py`、`test_ocr_debug_text_diff.py`；自檢 `core/02_ocr_engine.py::__main__`（需 test_output.png） | singleton guard、failure restart、省電切換 reset；模型與 dict 選擇不可變 |
| ~~`rec_batch_num` 提高~~ | **已排除，無需測試**：模型 input 固定 batch=1；若未來重匯模型，才需全套 `test_ocr_*` + 逐框等價 | — |
| DirectML | 有 GPU / 無 GPU 兩機 A/B；`test_ocr_*` 全套；provider fallback 測試 | CPU-only 機器必須自動退回；不得改變模型、dict、on_fail / verify / input backend 語意 |
| 多 ROI 平行 | 先做 ONNX session 並發壓力 + 逐位元結果等價；`test_prematch_equiv.py`、規則順序測試 | 不得破壞 first-trigger short-circuit、pool shutdown 執行緒歸屬、canonical class identity |
| Hash / cache 調整 | `test_main_loop.py:414-534`、`test_ocr_merge.py:194-210`、self-check `:4378-4441` | 不同影像不得誤用結果；解析度變化必須 miss |
| 模板快取調整 | `test_template_cache.py`、`test_template_matching.py`、`test_prematch_equiv.py` | NMS min-area vs IoU 語意、5 候選、worker purity |

**通用回歸流程（依 AGENTS.md）**：
1. `uv run ruff check --fix .` + `uv run ruff format .`（有改 `.py` 時）
2. 對應檔案 `__main__` self-check + `uv run python -m pytest --no-cov -q`（本次基準 1922 passed / 13 skipped）
3. 動到座標 / 輸入 / 截圖：`uv run python devtools/coordinate_calibration.py --self-check --diagnose`，
   必要時 `--e2e`
4. 效能變動**必須真機 A/B**（`docs/dev/TECHNICAL.md:132`）：真 app + F8，兩版交替各 ≥90s，
   比較 `[perf]` 的幀耗與執行緒 CPU；**不得用本報告的無 GUI / offscreen 數字代替**。
5. 每完成一個獨立任務立即單獨 commit（本階段不執行）。

---

## 附錄 A：Benchmark 法制與解釋邊界

**可重現命令**（全部在 `C:\Code play first\ocr-trigger-clicker`，`pwsh`）：

```powershell
uv run python -m pytest --no-cov -q
uv run python devtools/benchmarks/perf_audit_bench.py
uv run python sim_task.py --frames 40 --seed 1 --out devtools/benchmarks/sim_task_audit_40f.json
uv run python devtools/benchmarks/ocr_batch_probe.py
```

**限制（誠實揭露）**：
- 全畫面 / ROI OCR 數字是在 **i5-7600K / CPU-only ONNX** 量到；不能外推到別的 CPU/GPU。
- `_prepare_image(preprocess=True)` 的 6.321 ms 不是正式路徑（正式永遠 `False / max_side_len=0`）。
- 合成 GIL 測試使用 offscreen Qt 與自建 list-rebuild 工作負載，**不是真實 GUI 或遊戲**；
  真實 GIL 凍結仍須依 `TECHNICAL.md:132` 的真機 A/B。
- 截圖量測對象是一 maximized Electron 視窗（OpenCode），不是遊戲；PrintWindow 能不能用依遊戲而異。
- `sim_task` 動作是 stub，幀耗不含 capture / GUI / 真輸入，也不含 `scan_interval_ms` 等待。
- `rec_batch_probe` 兩輪（第一輪與 `sim_task` 並行）都因 batch>1 的 ONNX 輸入維度錯誤而觸發
  OCR 失敗重啟；乾淨輪的 `ocr_batch_probe_results.json` 用來**排除**此方向，不是速度結論。
- 任何 pre-merge 結論都不得當作「200% 已達成」的證據。

## 附錄 B：本階段實際執行的命令（摘要）

1. `git branch --show-current` / `git rev-parse HEAD` / `git status --short` / `git log --oneline -10` / `git tag`
2. 讀取 `pyproject.toml`、`docs/dev/TECHNICAL.md`、`docs/dev/CHANGELOG.md`、
   `devtools/benchmarks/phase3b_bench.py` 與既有結果、`core/10_performance_monitor.py`
3. `uv run python -c "..."` 查依賴版本、`onnxruntime.get_available_providers()`、`get_config_power_save()`
4. `git blame -L 170,180 -- core/02_ocr_engine.py`
5. `uv run python -m pytest --no-cov -q` → 1922 passed / 13 skipped
6. `uv run python devtools/benchmarks/perf_audit_bench.py` → 本報告第 4、5 節
7. `uv run python sim_task.py --frames 40 --seed 1 --out ...` → 任務整合數據
8. `uv run python devtools/benchmarks/ocr_batch_probe.py`（兩輪皆因 batch>1 失敗；第二輪無並行負載）→ 第 7.1 節
9. 靜態檢索：`codegraph` / `Grep` / `rg` 對 A～E 五個模組與呼叫端

---

**最後更新**：2026-12-09。報告是新檔，未覆蓋任何既有報告；本階段沒有修改正式產品程式碼、
沒有 commit / push。
