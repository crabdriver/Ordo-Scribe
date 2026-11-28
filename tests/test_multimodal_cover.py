"""MultimodalCoverClient 与封面第三链路注册的最小单测。"""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest import mock

from PIL import Image

from shared import cover_generation as cg


def _write_big_png(out_path: str) -> None:
    Image.new("RGB", (3000, 1300), (12, 34, 56)).save(out_path)


def test_multimodal_cover_client_generates_and_normalizes(tmp_path):
    target = tmp_path / "cover.png"
    captured = {}

    def fake_run(argv, **kwargs):
        out_idx = argv.index("--out")
        _write_big_png(argv[out_idx + 1])
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    with mock.patch.object(cg.subprocess, "run", fake_run):
        client = cg.MultimodalCoverClient(command="fake-gen --prompt")
        result = client.generate_cover("a cover prompt", target)

    assert result == target
    assert target.exists()
    with Image.open(target) as im:
        assert im.size == (2538, 1080)
    assert "--prompt" in captured["argv"]


def test_multimodal_cover_client_nonzero_exit_raises(monkeypatch, tmp_path):
    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 3, b"", b"boom")

    with mock.patch.object(cg.subprocess, "run", fake_run):
        client = cg.MultimodalCoverClient(command="fake-gen")
        try:
            client.generate_cover("p", tmp_path / "c.png")
        except cg.CoverProviderError as exc:
            assert exc.provider == "multimodal"
        else:  # pragma: no cover
            raise AssertionError("expected CoverProviderError")


def test_build_cover_client_includes_multimodal_when_env_set(monkeypatch, tmp_path):
    monkeypatch.setenv("LISTENHUB_API_KEY", "dummy")
    monkeypatch.setenv("MULTIMODAL_COVER_CMD", "fake-gen")
    client = cg.build_cover_client_from_env(state_path=tmp_path / "st.json")
    names = [n for n, _ in client._providers]
    assert "multimodal" in names
    assert names[-1] == "multimodal"  # 必须落在最后一道


def test_build_cover_client_omits_multimodal_without_env(monkeypatch, tmp_path):
    monkeypatch.setenv("LISTENHUB_API_KEY", "dummy")
    monkeypatch.setenv("YOUMIND_API_KEY", "dummy")
    monkeypatch.delenv("MULTIMODAL_COVER_CMD", raising=False)
    client = cg.build_cover_client_from_env(state_path=tmp_path / "st.json")
    names = [n for n, _ in client._providers]
    assert "multimodal" not in names
