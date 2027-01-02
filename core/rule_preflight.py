"""Rule-level preflight — pure logic validation, no side effects.

Only validates Rule structure and basic step parameters.
Does NOT read StepContext, interaction mode, HWND, OCR, or any
input backend state.

Does NOT access:
- ctx (StepContext)
- mode (interaction_mode)
- HWND or window handles
- OCR or screenshot data
- Input backends (pynput/frida/hybrid)
- _run_rule() execution flow
- GUI modules
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _loader import load_sibling

_models = load_sibling("rule_models", "core/rule_models.py")
Rule = _models.Rule
Step = _models.Step

# target 白名單在 core 的資料契約層（rule_migration 只依賴標準函式庫，無循環依賴）。
_migration = load_sibling("rule_migration", "core/rule_migration.py")


@dataclass
class PreflightResult:
    """Preflight validation result.

    Attributes
    ----------
    status
        "passed" if no blocking issue found, "blocked" if execution should stop.
    problems
        List of issues that definitely prevent execution (may be empty).
    warnings
        List of issues that do not prevent execution but are worth noting (may be empty).
    issues
        UX3-03：每個問題的定位資訊 {key, step_idx, severity}。step_idx 為 0-based
        步驟位置，None 表示整條規則層級的問題。純附加欄位：problems／warnings
        的內容與順序不變，既有呼叫端不受影響。
    """

    status: Literal["passed", "blocked"]
    problems: list[str]
    warnings: list[str]
    issues: list[dict] = field(default_factory=list)


# Valid step types recognised by the core _run_step dispatcher.
_VALID_STEP_TYPES = frozenset(
    {
        "detect",
        "click",
        "key",
        "type_text",
        "color_detect",
        "wait",
        "jump",
        "drag",
        "scroll",
        "match_image",
        "compare",
        "sum",
        "notify",
    }
)

_SUM_GATE_OPERATORS = frozenset({">", "<", ">=", "<=", "==", "!="})
_MATCH_SOURCE_STEP_TYPES = frozenset({"detect", "match_image", "compare"})


def _finite_number(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def _roi_configured(roi) -> bool:
    if not isinstance(roi, dict):
        return False
    try:
        return float(roi.get("w", 0)) > 0 and float(roi.get("h", 0)) > 0
    except (TypeError, ValueError):
        return False


def rule_preflight(rule: Rule) -> PreflightResult:
    """Run Rule-level preflight validation.

    Only examines the Rule object's own data (steps, params).
    Does NOT read StepContext, interaction mode, HWND, OCR, or any
    input backend state.

    Parameters
    ----------
    rule
        The Rule to validate.

    Returns
    -------
    PreflightResult
        Validation result with status, problems and warnings.
    """
    problems: list[str] = []
    warnings: list[str] = []
    # UX3-03：問題的定位資訊。problems／warnings 會保序去重（同一問題只留一筆），
    # issues 保留每一次發生的位置 → 不同步驟的同類問題仍能分辨是哪一步。
    issues: list[dict] = []

    def _add_problem(key: str, step_idx: int | None = None) -> None:
        problems.append(key)
        issues.append({"key": key, "step_idx": step_idx, "severity": "blocked"})

    def _add_warning(key: str, step_idx: int | None = None) -> None:
        warnings.append(key)
        issues.append({"key": key, "step_idx": step_idx, "severity": "warning"})

    # ── 0. Rule 結構防護 ────────────────────────────────────────────────
    if rule is None:
        _add_problem("invalid_rule")
        return PreflightResult(
            status="blocked", problems=problems, warnings=warnings, issues=issues
        )

    if not isinstance(getattr(rule, "steps", None), list):
        # 步驟列表非 list（可能為 None、dict 等），直接 blocked，不嘗試遍歷
        _add_problem("invalid_steps")
        return PreflightResult(
            status="blocked", problems=problems, warnings=warnings, issues=issues
        )

    # ── 1. Step 物件結構與內容防護 ──────────────────────────────────────
    # 加總閘門防呆：閘門開啟後，這條規則的成敗靠它，設定不完整就直接不執行。
    gate_sum_seen = False
    match_source_seen = False
    for idx, step in enumerate(rule.steps):
        # 必須是 canonical Step 類別的實例。Step 取自 load_sibling("rule_models", ...)
        # 的共用模組實例，與 core/05_main_loop.py 的 fingerprint 判定的是同一個
        # class object，因此兩邊判定一致。不可改用類別名稱比對：一般 import 的
        # core.rule_models 是另一個 module 物件（另一個 class object），
        # 會被誤認為合法 Step，卻讓 fingerprint 回 None、cache 與 blocked 日誌靜默失效。
        if not isinstance(step, Step):
            _add_problem("invalid_step", idx)
            continue

        step_type = step.type if isinstance(step.type, str) else "invalid"
        # params 型態檢查：非 dict 時視為空 dict，但在 Detect 檢查中
        # 會產生 invalid_detect_text 問題
        params = step.params if isinstance(step.params, dict) else {}

        # ── 2. Detect 文字驗證 ────────────────────────────────────────
        if step_type == "detect":
            # 明確檢查 key 是否存在，避免 .get() 混淆「缺 key」與「值為 None」
            if "text" not in params:
                _add_problem("empty_detect_text", idx)
            else:
                text = params.get("text")
                if text is None:
                    _add_problem("invalid_detect_text", idx)
                elif not isinstance(text, str):
                    _add_problem("invalid_detect_text", idx)
                elif text == "":
                    _add_problem("empty_detect_text", idx)
                elif text.strip() == "":
                    _add_problem("empty_detect_text", idx)
            # 若 text 為非空白字串，則不產生任何問題

        # ── 2b. type_text 文字驗證 ─────────────────────────────────────
        if step_type == "type_text":
            if "text" not in params or params.get("text") == "":
                _add_problem("empty_type_text", idx)
            elif not isinstance(params.get("text"), str):
                _add_problem("invalid_type_text", idx)

        # ── 2c. color_detect 顏色格式驗證 ──────────────────────────────
        if step_type == "color_detect":
            import re as _re

            _color = params.get("color", "")
            if not isinstance(_color, str) or not _re.fullmatch(r"#[0-9A-Fa-f]{6}", _color.strip()):
                _add_problem("invalid_color_detect", idx)
            # 條件方向：只接受 present / absent；其他值會讓語意不明，直接擋下
            if params.get("expect", "present") not in ("present", "absent"):
                _add_problem("invalid_color_detect", idx)
            # 單點模式：點座標必須存在且為 0~1 比例值；(0,0) 是「尚未選點」哨兵
            if params.get("mode", "region") == "point":
                _point = params.get("point")
                if not isinstance(_point, dict):
                    _add_problem("invalid_color_detect", idx)
                else:
                    try:
                        _px, _py = float(_point.get("x", -1)), float(_point.get("y", -1))
                        if (_px == 0 and _py == 0) or not (0 <= _px <= 1 and 0 <= _py <= 1):
                            _add_problem("invalid_color_detect", idx)
                    except (TypeError, ValueError):
                        _add_problem("invalid_color_detect", idx)

        # ── 3. 未知 Step 類型檢查 ───────────────────────────────────────
        if step_type not in _VALID_STEP_TYPES:
            _add_problem("unknown_step_type", idx)
            # 一旦發現未知類型標記 blocked，但繼續累積其他問題
            # 我們不 break，是為為累積其他潛在問題；但跳過後續 type-specific 檢查
            continue

        # ── 3b. 加總閘門防呆 ──────────────────────────────────────────
        if step_type == "sum" and params.get("gate"):
            gate_sum_seen = True
            if not _roi_configured(params.get("roi")):
                _add_problem("sum_gate_roi_unset", idx)
            if (
                not _finite_number(params.get("value"))
                or str(params.get("operator", ">=")) not in _SUM_GATE_OPERATORS
            ):
                _add_problem("sum_gate_value_invalid", idx)
        elif step_type in _MATCH_SOURCE_STEP_TYPES:
            match_source_seen = True
        # 閘門成功不寫 ctx.matched_text（與 compare 不同），後續點擊辨識目標
        # 必須有前面的偵測步驟；否則一定 no_target，存檔即擋下。
        if (
            gate_sum_seen
            and not match_source_seen
            and step_type in ("click", "drag")
            and params.get("target", "text_center") == "text_center"
        ):
            _add_problem("gate_sum_click_no_target", idx)

        # ── 3c. Click／Drag 目標值合法性 ──────────────────────────────
        # 白名單來自 core/rule_migration（唯一事實來源），本模組不另寫一份。
        # 未知 target 在執行期只會 stop（unknown_click_target／unknown_drag_target），
        # 事前擋下可讓使用者在開始前就看到要改哪個欄位。
        if step_type in ("click", "drag"):
            target = params.get("target", "text_center")
            if not _migration.is_known_step_target(step_type, target):
                _add_problem(f"unknown_{step_type}_target", idx)

        # ── 4. Custom Click (0,0) 警告 ────────────────────────────────
        if (
            step_type == "click"
            and params.get("target") == "custom"
            and isinstance(params.get("x"), (int, float))
            and isinstance(params.get("y"), (int, float))
            and params.get("x") == 0
            and params.get("y") == 0
        ):
            _add_warning("custom_click_at_origin", idx)
            # status 不變為 blocked，僅記錄警告

    # ── 5. 保序去重 ────────────────────────────────────────────────────
    problems = list(dict.fromkeys(problems))
    warnings = list(dict.fromkeys(warnings))

    # ── 6. 判斷最終狀態 ────────────────────────────────────────────────
    if problems:
        status = "blocked"
    else:
        status = "passed"

    return PreflightResult(status=status, problems=problems, warnings=warnings, issues=issues)
