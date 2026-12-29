import json

from wuxing.config import EngineConfig
from wuxing.engine import Engine
from wuxing.llm.mock import MockLlmProvider


def test_runner_logs_projection_shadow(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = EngineConfig(transcript_shadow=True, use_real_shape=False)
    eng = Engine(cfg=cfg, workdir=ws, llm=MockLlmProvider())
    res = eng.run_task("写一个 hello 文件", conversation=None)
    assert res.status in ("done", "partial", "failed")
    trace = ws / ".wuxing" / "trace.jsonl"
    assert trace.is_file()
    rows = [json.loads(x) for x in
            trace.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert any(r.get("event") == "projection_shadow" for r in rows)
