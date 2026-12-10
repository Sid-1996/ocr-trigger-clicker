"""Recording P0 回歸測試：座標契約、任務綁定、Session 資料安全。

使用產品自己的模組（load_sibling）與真實 dataclass / 原子寫入 API；
只在「清理失敗」與「使用者對話框選擇」這類無法自然重現的邊界做最小替身。
"""

import json
import sys
from pathlib import Path

_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from PyQt6.QtWidgets import QMessageBox  # noqa: E402

from _loader import load_sibling  # noqa: E402

_conv = load_sibling("recorder_convert", "core/20_recorder_convert.py")
_rec = load_sibling("recorder", "core/19_recorder.py")
_serial = load_sibling("rule_serialization", "core/rule_serialization.py")
_gui = load_sibling("gui_main", "gui/06_gui_main.py")


def _session(tmp_path, name, events, meta=None):
    sd = tmp_path / name
    (sd / "frames").mkdir(parents=True)
    (sd / "events.json").write_text(
        json.dumps({"meta": meta or {}, "events": events}, ensure_ascii=False), encoding="utf-8"
    )
    return sd


def _blank_frame(sd, name, w, h):
    import cv2
    import numpy as np

    img = np.full((h, w, 3), 200, dtype=np.uint8)
    cv2.imwrite(str(sd / "frames" / name), img)
    return img


def _click_of(rule):
    return next(s for s in rule.steps if s.type == "click")


# ── P0-A：座標契約 ──────────────────────────────────────────────────────────


def test_window_ratio_basis_ignores_client_offset(tmp_path):
    """有框視窗：比例分母是全視窗，client_offset 不可拿去改寫座標。"""
    sd = _session(
        tmp_path,
        "session-20261210-100000",
        [{"t": 1.0, "button": "left", "wx": 400, "wy": 300, "frame": "00001.jpg"}],
        {
            "coord_space": "window",
            "client_offset": [8, 31],
            "client_size": [1600, 869],
            "window_size": [1616, 900],
        },
    )
    _blank_frame(sd, "00001.jpg", 1616, 900)

    res = _conv.convert_sessions([sd])
    click = _click_of(res["rules"][0])
    assert click.params["x"] == round(400 / 1616, 4), click.params
    assert click.params["y"] == round(300 / 900, 4), click.params
    # 全視窗比例已正確，引擎不需要 roi_coord；加上它反而會二次換算。
    assert "roi_coord" not in click.params
    assert res["stats"]["timing"] == 1


def test_each_event_uses_its_own_window_size(tmp_path):
    """視窗在錄製期間縮放時，不能用前一筆的尺寸當後一筆的分母。"""
    sd = _session(
        tmp_path,
        "session-20261210-101000",
        [
            {"t": 1.0, "button": "left", "wx": 400, "wy": 300, "window_size": [800, 600]},
            {"t": 2.0, "button": "left", "wx": 100, "wy": 75, "window_size": [400, 300]},
        ],
        {"window_title": "resize"},
    )
    res = _conv.convert_sessions([sd])
    first, second = (_click_of(r) for r in res["rules"])
    assert first.params["x"] == 0.5 and first.params["y"] == 0.5
    assert second.params["x"] == 0.25 and second.params["y"] == 0.25, second.params
    assert res["stats"]["skipped"] == 0


def test_frame_size_contract_for_foreground_and_background(tmp_path, monkeypatch):
    """前景/後台皆為全視窗影像；幀尺寸不等於視窗尺寸時不可做錨點。"""
    called = []

    def fake_anchor(img, cx, cy, base_w, base_h):
        called.append((base_w, base_h))
        return ("確認", {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1})

    monkeypatch.setattr(_conv, "_find_anchor", fake_anchor)

    exact = _session(
        tmp_path,
        "session-20261210-102000",
        [
            {
                "t": 1.0,
                "button": "left",
                "wx": 300,
                "wy": 200,
                "window_size": [800, 600],
                "frame": "00001.jpg",
                "client_size": [1600, 869],
            }
        ],
    )
    _blank_frame(exact, "00001.jpg", 800, 600)
    res = _conv.convert_sessions([exact])
    assert res["stats"]["anchored"] == 1
    assert called == [(800, 600)], called  # 分母是全視窗，不是 client_size
    assert "roi_coord" not in res["rules"][0].steps[0].params

    clipped = _session(
        tmp_path,
        "session-20261210-103000",
        [
            {
                "t": 1.0,
                "button": "left",
                "wx": 300,
                "wy": 200,
                "window_size": [1000, 800],
                "frame": "00001.jpg",
            }
        ],
    )
    _blank_frame(clipped, "00001.jpg", 800, 600)  # 影像比視窗小（確定為裁切幀）
    res2 = _conv.convert_sessions([clipped])
    assert res2["stats"]["timing"] == 1 and res2["stats"]["anchored"] == 0
    click = _click_of(res2["rules"][0])
    assert click.params["x"] == round(300 / 1000, 4)


def test_old_session_without_window_size_uses_frame_size(tmp_path):
    sd = _session(
        tmp_path,
        "session-20261210-104000",
        [{"t": 1.0, "button": "left", "wx": 400, "wy": 300, "frame": "00001.jpg"}],
    )
    _blank_frame(sd, "00001.jpg", 800, 600)
    res = _conv.convert_sessions([sd])
    click = _click_of(res["rules"][0])
    assert click.params["x"] == 0.5 and click.params["y"] == 0.5


def test_non_window_coord_space_falls_back_to_timing(tmp_path):
    sd = _session(
        tmp_path,
        "session-20261210-105000",
        [
            {
                "t": 1.0,
                "button": "left",
                "wx": 400,
                "wy": 300,
                "window_size": [800, 600],
                "frame": "00001.jpg",
            }
        ],
        {"coord_space": "client", "window_title": "client-space"},
    )
    _blank_frame(sd, "00001.jpg", 800, 600)
    res = _conv.convert_sessions([sd])
    assert res["stats"]["timing"] == 1 and res["stats"]["anchored"] == 0
    assert "roi_coord" not in _click_of(res["rules"][0]).params


def test_serialization_round_trip_keeps_window_ratio(tmp_path):
    sd = _session(
        tmp_path,
        "session-20261210-106000",
        [{"t": 1.0, "button": "left", "wx": 321, "wy": 123, "window_size": [1616, 900]}],
        {"window_title": "roundtrip"},
    )
    res = _conv.convert_sessions([sd])
    path = tmp_path / "task.json"
    assert _serial.save_task_with_groups(res["rules"], res["groups"], str(path))
    loaded_rules = _serial.load_rules(str(path))
    before = _click_of(res["rules"][0]).params
    after = _click_of(loaded_rules[0]).params
    assert after["x"] == before["x"] and after["y"] == before["y"]
    assert "roi_coord" not in after


# ── P0-B：任務綁定 ──────────────────────────────────────────────────────────


def test_task_binding_from_session_meta(tmp_path, isolated_data_dir):
    sd = _session(
        tmp_path,
        "session-20261210-110000",
        [{"t": 1.0, "button": "left", "wx": 100, "wy": 100, "window_size": [800, 600]}],
        {"window_title": "MyGame", "interaction_mode": "hybrid", "coord_space": "window"},
    )
    res = _conv.convert_sessions([sd])
    assert res["task_binding"] == {"window_title": "MyGame", "interaction_mode": "hybrid"}

    path = isolated_data_dir / "tasks" / "new.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    assert _serial.save_task_with_groups(
        res["rules"], res["groups"], str(path), metadata=res["task_binding"]
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["window_title"] == "MyGame"
    assert data["interaction_mode"] == "hybrid"


def test_conflicting_and_old_sessions_do_not_write_binding(tmp_path):
    base = [{"t": 1.0, "button": "left", "wx": 100, "wy": 100, "window_size": [800, 600]}]
    s1 = _session(
        tmp_path,
        "session-20261210-111000",
        base,
        {"window_title": "A", "interaction_mode": "pynput"},
    )
    s2 = _session(
        tmp_path,
        "session-20261210-112000",
        base,
        {"window_title": "B", "interaction_mode": "pynput"},
    )
    assert _conv.convert_sessions([s1, s2])["task_binding"] == {"interaction_mode": "pynput"}

    old = _session(tmp_path, "session-20261210-113000", base, {})
    assert _conv.convert_sessions([old])["task_binding"] == {}


def _binding_session(tmp_path, name, meta):
    return _session(
        tmp_path,
        name,
        [{"t": 1.0, "button": "left", "wx": 100, "wy": 100, "window_size": [800, 600]}],
        meta,
    )


def test_binding_title_missing_in_one_session_is_not_written(tmp_path):
    """一邊有 window_title、另一邊缺：不得只採納有值的那邊。"""
    a = _binding_session(tmp_path, "session-20261210-114000", {"window_title": "A"})
    b = _binding_session(tmp_path, "session-20261210-114001", {"interaction_mode": "frida"})
    assert _conv.convert_sessions([a, b])["task_binding"] == {}


def test_binding_mode_missing_in_one_session_is_not_written(tmp_path):
    """一邊有 interaction_mode、另一邊缺：欄位獨立判斷，不寫 mode。"""
    a = _binding_session(tmp_path, "session-20261210-115000", {"window_title": "Game"})
    b = _binding_session(
        tmp_path, "session-20261210-115001", {"window_title": "Game", "interaction_mode": "frida"}
    )
    assert _conv.convert_sessions([a, b])["task_binding"] == {"window_title": "Game"}


def test_binding_invalid_mode_is_not_written(tmp_path):
    """合法模式 + 無效模式視為不完整，不可只寫合法值。"""
    a = _binding_session(tmp_path, "session-20261210-116000", {"interaction_mode": "pynput"})
    b = _binding_session(tmp_path, "session-20261210-116001", {"interaction_mode": "postmessage"})
    assert _conv.convert_sessions([a, b])["task_binding"] == {}


def test_binding_blank_title_is_not_written_but_mode_is(tmp_path):
    """空白／缺值標題不寫；兩個 session 模式一致仍可獨立寫入 mode。"""
    a = _binding_session(
        tmp_path,
        "session-20261210-117000",
        {"window_title": "   ", "interaction_mode": "hybrid"},
    )
    b = _binding_session(
        tmp_path, "session-20261210-117001", {"window_title": "Game", "interaction_mode": "hybrid"}
    )
    assert _conv.convert_sessions([a, b])["task_binding"] == {"interaction_mode": "hybrid"}


def test_metadata_never_overwrites_existing_task_binding(tmp_path):
    path = tmp_path / "existing.json"
    path.write_text(
        json.dumps(
            {"window_title": "Original", "interaction_mode": "frida", "rules": [], "groups": []}
        ),
        encoding="utf-8",
    )
    assert _serial.save_task_with_groups(
        [], [], str(path), metadata={"window_title": "Session", "interaction_mode": "pynput"}
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["window_title"] == "Original"
    assert data["interaction_mode"] == "frida"


def test_gui_new_task_saves_binding(real_mainwindow, monkeypatch, isolated_data_dir):
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.No)
    )
    binding = {"window_title": "RecordedGame", "interaction_mode": "frida"}
    win = real_mainwindow
    win._pending_merge_into = ""
    win._pending_task_name = "p0-new-task"
    win._pending_session_dirs = []
    rule = _conv.Rule(id="p0r", name="p0 rule", enabled=True, steps=[])
    group = _conv.RuleGroup(id="p0g", name="p0 group", enabled=True, mode="once", rule_ids=["p0r"])
    win._on_convert_done({"rules": [rule], "groups": [group], "stats": {}, "task_binding": binding})
    path = isolated_data_dir / "tasks" / "p0-new-task.json"
    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["window_title"] == "RecordedGame"
    assert data["interaction_mode"] == "frida"


def test_gui_merge_keeps_existing_binding(real_mainwindow, monkeypatch, write_task, rule_engine):
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.No)
    )
    path = write_task(
        "p0-merge",
        [],
        groups=[rule_engine.RuleGroup(id="g0", name="g", enabled=True, mode="once", rule_ids=[])],
    )
    run_config = load_sibling("run_config", "core/run_config.py")
    assert run_config.set_task_window(path, "OriginalWindow")
    assert run_config.set_task_interaction_mode(path, "frida")

    win = real_mainwindow
    win._pending_merge_into = "p0-merge"
    win._pending_task_name = "p0-merge"
    win._pending_session_dirs = []
    rule = _conv.Rule(id="p0r2", name="p0 rule", enabled=True, steps=[])
    group = _conv.RuleGroup(
        id="p0g2", name="p0 group", enabled=True, mode="once", rule_ids=["p0r2"]
    )
    win._on_convert_done(
        {
            "rules": [rule],
            "groups": [group],
            "stats": {},
            "task_binding": {"window_title": "Session", "interaction_mode": "pynput"},
        }
    )
    assert run_config.get_task_window(path) == "OriginalWindow"
    assert run_config.get_task_interaction_mode(path) == "frida"


# ── P0-C：Session 資料安全 ──────────────────────────────────────────────────


def test_cleanup_scope_and_failure_report(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    root.mkdir()
    good = root / "session-20261210-120000"
    (good / "frames").mkdir(parents=True)
    keep = root / "other-data"
    keep.mkdir()

    deleted, failed = _rec.cleanup_sessions([good, keep, root / "session-missing"], root)
    assert deleted == [str(good)]
    assert len(failed) == 2 and all(reason for _, reason in failed)
    assert not good.exists() and keep.exists()

    # 刪除失敗要能被看見，而不是被吞掉
    def boom(path):
        raise OSError("permission denied")

    monkeypatch.setattr(_rec.shutil, "rmtree", boom)
    good2 = root / "session-20261210-130000"
    good2.mkdir()
    deleted2, failed2 = _rec.cleanup_sessions([good2], root)
    assert deleted2 == [] and failed2 == [(str(good2), "刪除失敗")]


def _gui_convert(win, result, pending, question=QMessageBox.StandardButton.No):
    win._pending_merge_into = ""
    win._pending_task_name = "p0-session-safety"
    win._pending_session_dirs = list(pending)
    win._on_convert_done(result)


def _result():
    rule = _conv.Rule(id="p0sr", name="p0", enabled=True, steps=[])
    group = _conv.RuleGroup(id="p0sg", name="p0", enabled=True, mode="once", rule_ids=["p0sr"])
    return {"rules": [rule], "groups": [group], "stats": {}}


def test_no_rules_or_save_failure_keeps_sessions(real_mainwindow, monkeypatch, isolated_data_dir):
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    root = isolated_data_dir / "recordings"
    sd = root / "session-20261210-140000"
    sd.mkdir(parents=True)

    _gui_convert(real_mainwindow, {"rules": [], "groups": [], "stats": {}}, [sd])
    assert sd.exists()

    monkeypatch.setattr(_gui, "save_task_with_groups", lambda *a, **k: False)
    _gui_convert(real_mainwindow, _result(), [sd])
    assert sd.exists()


def test_success_keeps_sessions_by_default(real_mainwindow, monkeypatch, isolated_data_dir):
    questions = []

    def ask(*args, **kwargs):
        questions.append(args)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", staticmethod(ask))
    root = isolated_data_dir / "recordings"
    sd = root / "session-20261210-150000"
    sd.mkdir(parents=True)
    _gui_convert(real_mainwindow, _result(), [sd])
    assert questions, "成功後必須明確詢問是否刪除原始資料"
    assert sd.exists()


def test_success_deletes_only_used_session(real_mainwindow, monkeypatch, isolated_data_dir):
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    root = isolated_data_dir / "recordings"
    used = root / "session-20261210-160000"
    unused = root / "session-20261210-161000"
    used.mkdir(parents=True)
    unused.mkdir(parents=True)
    _gui_convert(real_mainwindow, _result(), [used])
    assert not used.exists()
    assert unused.exists(), "未參與本次轉換的 session 不得受影響"


def test_cleanup_failure_is_observable(real_mainwindow, monkeypatch, isolated_data_dir):
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warnings.append(a)))
    monkeypatch.setattr(
        _rec, "cleanup_sessions", lambda *a, **k: ([], [(str(a[0][0]), "刪除失敗")])
    )

    root = isolated_data_dir / "recordings"
    sd = root / "session-20261210-170000"
    sd.mkdir(parents=True)
    _gui_convert(real_mainwindow, _result(), [sd])
    assert warnings, "清理失敗必須回報使用者"
