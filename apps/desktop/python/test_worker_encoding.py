"""Worker JSON must survive frozen Windows stdout encodings without path loss."""

import io
import json
import sys

import pytest
from update_worker import emit


@pytest.mark.parametrize("encoding", ["gbk", "cp1252", "utf-8"])
def test_worker_json_preserves_non_ascii_paths_under_any_stdout_encoding(monkeypatch, encoding):
    value = {"result": {"database_path": "D:\\新建文件夹 (2)\\测试数据\\行情.db"},
             "message": "暂无新行情", "completed": 1, "total": 3}
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding=encoding, write_through=True)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", stream)
            emit(value)
            raw = buffer.getvalue()
        assert raw.endswith(b"\n")
        assert raw.isascii()
        assert json.loads(raw.decode("utf-8")) == value
    finally:
        stream.detach()
