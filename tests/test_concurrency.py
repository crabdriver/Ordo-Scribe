"""并发回归：frontmatter、正文及JSON原子替换不产生半文件。"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ordo_scribe.package.frontmatter import parse_frontmatter_document, update_frontmatter_atomic
from shared.state import write_text_atomic


def _run_threads(worker, count: int = 8) -> list:
    results: list = []
    results_lock = threading.Lock()

    def wrapped(i):
        outcome = worker(i)
        with results_lock:
            results.append(outcome)

    with ThreadPoolExecutor(max_workers=count) as pool:
        list(pool.map(wrapped, range(count)))
    return results


def test_update_frontmatter_atomic_concurrent_never_corrupts(tmp_path):
    path = tmp_path / "article.md"
    path.write_text("---\nstable: 1\n---\n\n正文内容\n", encoding="utf-8")

    def worker(i):
        for _ in range(10):
            update_frontmatter_atomic(path, {f"key_{i}": f"value_{i}"})
        return i

    _run_threads(worker)

    metadata, body = parse_frontmatter_document(path.read_text(encoding="utf-8"))
    # 文件可解析、正文不丢、既有键不丢
    assert body == "正文内容\n"
    assert metadata["stable"] == 1
    # 每个出现的新键都是某个线程的完整写入值（无半写/交错）
    for i in range(8):
        key = f"key_{i}"
        if key in metadata:
            assert metadata[key] == f"value_{i}"


def test_write_text_atomic_concurrent_final_is_whole_content(tmp_path):
    path = tmp_path / "out.txt"
    contents = [f"CONTENT-{i}-\n" + ("x" * 5000) for i in range(8)]

    def worker(i):
        for _ in range(20):
            write_text_atomic(path, contents[i])
        return i

    _run_threads(worker)

    final = path.read_text(encoding="utf-8")
    assert final in contents, "终态必须是某一次写入的完整内容，绝不半写/交错"






def test_save_state_concurrent_never_corrupts(tmp_path):
    """save_state 是 temp+replace 原子写：并发保存后 JSON 必须完整可读。"""
    from shared import state

    path = tmp_path / "state.json"

    def worker(i):
        for _ in range(10):
            state.save_state(path, {"topics": {f"k{i}": {"v": i}}})
        return i

    _run_threads(worker)
    import json
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and isinstance(data["topics"], dict)