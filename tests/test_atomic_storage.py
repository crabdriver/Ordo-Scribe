"""写盘失败必须保留旧文件、清除临时文件；全部使用临时目录。"""
import json
import os

import pytest

from shared.state import save_state, write_text_atomic


@pytest.mark.parametrize("writer,value", [(write_text_atomic, "新正文"), (save_state, {"topics": {}})])
@pytest.mark.parametrize("operation", ["fsync", "replace"])
def test_atomic_write_failure_preserves_old_file_and_removes_temp(tmp_path, monkeypatch, writer, value, operation):
    target = tmp_path / "existing"
    target.write_text("旧内容", encoding="utf-8")

    def fail(*args):
        raise OSError("disk failure")

    monkeypatch.setattr(os, operation, fail)
    with pytest.raises(OSError, match="disk failure"):
        writer(target, value)

    assert target.read_text(encoding="utf-8") == "旧内容"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("text", ["", "中文\n" * 100000])
def test_atomic_text_write_keeps_exact_bytes(tmp_path, text):
    target = tmp_path / "nested" / "body.md"
    write_text_atomic(target, text)
    assert target.read_bytes() == text.encode("utf-8")
    assert list(target.parent.iterdir()) == [target]


def test_state_serialization_error_creates_no_files(tmp_path):
    with pytest.raises(TypeError):
        save_state(tmp_path / "state.json", {"topics": {"invalid": object()}})
    assert list(tmp_path.iterdir()) == []


def test_state_write_keeps_existing_json_format(tmp_path):
    target = tmp_path / "state.json"
    payload = {"topics": {"中文": True}, "a": 1}
    save_state(target, payload)
    assert target.read_text(encoding="utf-8") == json.dumps(
        payload, ensure_ascii=False, indent=2, sort_keys=True
    ) + "\n"
