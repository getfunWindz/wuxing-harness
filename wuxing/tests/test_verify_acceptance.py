"""verify 验收门槛接线（2026-11-20）：机械判据 + 连续无新证据早停。"""
import pathlib

from wuxing.config import EngineConfig
from wuxing.protocols import UnitResult
from wuxing.runner import Runner
from wuxing.workspace import Workspace


def _gate(tmp_path, *, require_run=False, run_ok=False):
    obj = object.__new__(Runner)
    obj.cfg = EngineConfig(verify_acceptance_enabled=True,
                           verify_acceptance_stop_rounds=2)
    obj.ws = Workspace(pathlib.Path(tmp_path))
    obj.trace = None
    obj._run_ok = run_ok
    obj._require_run = require_run
    obj._acceptance_no_progress = 0
    obj._acceptance_last_evidence = None
    obj._acceptance_nudge = False
    obj._messages = []
    obj._fail_reason = ""
    obj._deliverables = []
    return obj


def _verdict():
    return UnitResult(unit_id="V-1", domain_id="verify", status="ok")


def test_gate_passes_when_all_paths_exist(tmp_path):
    (pathlib.Path(tmp_path) / "a.py").write_text("x", encoding="utf-8")
    obj = _gate(tmp_path)
    verdict = _verdict()
    assert obj._gate_verify_acceptance(
        "V-1", "verify", {"paths": "a.py"}, verdict) is verdict


def test_gate_rejects_pass_when_path_missing(tmp_path):
    obj = _gate(tmp_path)
    assert obj._gate_verify_acceptance(
        "V-1", "verify", {"paths": "missing.py"}, _verdict()) is None
    assert obj._messages
    assert "验收门槛" in obj._messages[-1]["content"]
    assert obj._acceptance_no_progress == 0


def test_gate_skips_when_no_acceptance_items(tmp_path):
    obj = _gate(tmp_path)
    verdict = _verdict()
    assert obj._gate_verify_acceptance(
        "V-1", "verify", {"paths": ""}, verdict) is verdict


def test_gate_requires_successful_test_run(tmp_path):
    (pathlib.Path(tmp_path) / "a.py").write_text("x", encoding="utf-8")
    obj = _gate(tmp_path, require_run=True, run_ok=False)
    assert obj._gate_verify_acceptance(
        "V-1", "verify", {"paths": "a.py"}, _verdict()) is None
    obj._run_ok = True
    assert obj._gate_verify_acceptance(
        "V-1", "verify", {"paths": "a.py"}, _verdict()) is not None


def test_gate_early_stops_after_two_no_new_evidence_rounds(tmp_path):
    obj = _gate(tmp_path)
    params = {"paths": "missing.py"}
    for _ in range(3):
        obj._gate_verify_acceptance("V-1", "verify", params, _verdict())
    assert obj._fail_reason.startswith("contract: acceptance")
    failure_class, message = obj._exit_failure()
    assert failure_class == "contract"
    assert "验收" in message


def test_gate_resets_progress_when_evidence_changes(tmp_path):
    obj = _gate(tmp_path)
    params = {"paths": "late.py"}
    obj._gate_verify_acceptance("V-1", "verify", params, _verdict())
    obj._gate_verify_acceptance("V-1", "verify", params, _verdict())
    (pathlib.Path(tmp_path) / "late.py").write_text("x", encoding="utf-8")
    verdict = _verdict()
    assert obj._gate_verify_acceptance(
        "V-1", "verify", params, verdict) is verdict
    assert obj._acceptance_no_progress == 0
    assert obj._fail_reason == ""
