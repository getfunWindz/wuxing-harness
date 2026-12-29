"""Wave3 壳：DAG 账本查看/重规划（Manager + REST）。"""
import copy
import http.client
import json

from wuxing.shell.web.hub import EventHub


class _LedgerEngine:
    """最小引擎桩：manager 只调用 start_session/run_task + 账本公开面。"""

    def __init__(self, workdir, auto_confirm=False, **kwargs):
        self.workdir = workdir
        self._owner = "cli"
        self._base = {
            "enabled": True, "available": True, "path": "/tmp/dag.json",
            "task_id": "fp-1",
            "current": {"revision_id": "rev-1", "seq": 1,
                        "task_id": "fp-1", "owner": self._owner,
                        "reason": "initial", "supersedes": None,
                        "front": True, "created_at": 0.0,
                        "tickets": [], "handoff_from": "",
                        "fragments": [], "conflict_edges": []},
            "revisions": [],
            "error": "",
        }
        self._base["revisions"] = [self._base["current"]]
        self.replans = []

    def start_session(self, conversation_path=None):
        from wuxing.conversation import ConversationState
        from wuxing.session_api import ConversationSession
        return ConversationSession(self, ConversationState(conversation_path))

    def run_task(self, text, on_event=None, **kwargs):
        class _R:
            def __init__(self):
                self.status = "done"
                self.report = "ok"
                self.artifacts = []
                self.metrics = {}
        return _R()

    def dag_ledger_view(self):
        return copy.deepcopy(self._base)

    def replan_dag(self, frags, *, reason="replan", owner=None, tickets=None):
        if owner and owner != self._owner:
            raise PermissionError(f"replan owner 不匹配：{owner!r}")
        self.replans.append((frags, reason, owner))
        seq = len(self.replans) + 1
        cur = {"revision_id": f"rev-{seq}", "seq": seq,
               "task_id": "fp-1", "owner": self._owner,
               "reason": reason, "supersedes": "rev-1",
               "front": False, "created_at": 0.0,
               "tickets": [], "handoff_from": "",
               "fragments": list(frags), "conflict_edges": []}
        self._base["current"] = cur
        self._base["revisions"].append(cur)
        return self._base


def _mk(tmp_path):
    from wuxing.shell.web.api import register_api
    from wuxing.shell.web.manager import EngineManager
    from wuxing.shell.web.server import ShellServer
    hub = EventHub()
    mgr = EngineManager(hub=hub, state_path=tmp_path / "ws.json",
                        engine_factory=_LedgerEngine)
    srv = ShellServer(port=0, hub=hub)
    register_api(srv, mgr)
    return srv, srv.start(), mgr


def _post(port, path, body):
    c = http.client.HTTPConnection("127.0.0.60", port, timeout=10)
    c.request("POST", path, body=json.dumps(body),
              headers={"X-Wuxing": "1", "Content-Type": "application/json"})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


def _get(port, path):
    c = http.client.HTTPConnection("127.0.0.60", port, timeout=10)
    c.request("GET", path)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


def _submit_wait(mgr, tmp_path, text="账本演示"):
    wd = tmp_path / "proj"
    wd.mkdir(exist_ok=True)
    ws = mgr.open_workspace(str(wd))
    run_id = mgr.submit(ws["id"], text)
    mgr.wait(run_id, timeout=10)
    return ws, run_id


def test_manager_dag_ledger_and_replan(tmp_path):
    srv, port, mgr = _mk(tmp_path)
    try:
        ws, run_id = _submit_wait(mgr, tmp_path)
        base = f"/api/v1/workspaces/{ws['id']}/tasks/{run_id}"
        status, data = _get(port, f"{base}/dag-ledger")
        assert status == 200, data
        dto = json.loads(data)
        assert dto["enabled"] is True and dto["available"] is True
        assert dto["run_id"] == run_id
        assert dto["current"]["seq"] == 1

        status, data = _post(port, f"{base}/dag-ledger/replan", {
            "fragments": [{"fragment_id": "F-2", "domain": "execute",
                           "deps": [], "deliverables": ["b.py"],
                           "text": "写 b"}],
            "reason": "ui_replan",
            "owner": "cli"})
        assert status == 200, data
        out = json.loads(data)
        assert out["current"]["seq"] == 2
        assert out["current"]["fragments"][0]["fragment_id"] == "F-2"
    finally:
        srv.stop()


def test_manager_replan_owner_mismatch_is_403(tmp_path):
    srv, port, mgr = _mk(tmp_path)
    try:
        ws, run_id = _submit_wait(mgr, tmp_path)
        status, data = _post(
            port,
            f"/api/v1/workspaces/{ws['id']}/tasks/{run_id}/dag-ledger/replan",
            {"fragments": [{"fragment_id": "F-2", "domain": "execute",
                            "deps": [], "deliverables": [], "text": ""}],
             "owner": "someone-else"})
        assert status == 403, data
        assert "owner" in json.loads(data)["error"]["message"]
    finally:
        srv.stop()


def test_manager_dag_ledger_unknown_run_is_404(tmp_path):
    srv, port, mgr = _mk(tmp_path)
    try:
        wd = tmp_path / "proj"
        wd.mkdir()
        ws = mgr.open_workspace(str(wd))
        status, data = _get(
            port, f"/api/v1/workspaces/{ws['id']}/tasks/deadbeef/dag-ledger")
        assert status == 404, data
    finally:
        srv.stop()


def test_manager_replan_rejects_bad_fragments(tmp_path):
    srv, port, mgr = _mk(tmp_path)
    try:
        ws, run_id = _submit_wait(mgr, tmp_path)
        status, data = _post(
            port,
            f"/api/v1/workspaces/{ws['id']}/tasks/{run_id}/dag-ledger/replan",
            {"fragments": [{"domain": "execute"}]})
        assert status == 422, data
    finally:
        srv.stop()


def test_manager_dag_ledger_historical_after_restart(tmp_path):
    from wuxing.dag_ledger import initial_revision, save_ledger

    srv, port, mgr = _mk(tmp_path)
    try:
        wd = tmp_path / "proj"
        wd.mkdir()
        ws = mgr.open_workspace(str(wd))
        led = initial_revision(
            [{"fragment_id": "F-1", "domain": "execute", "deps": [],
              "deliverables": ["a.py"], "text": "写 a"}],
            owner="cli", task_id="fp-hist")
        path = wd / ".wuxing" / "runs" / "abc123" / "dag_ledger.json"
        save_ledger(path, led)
        status, data = _get(
            port, f"/api/v1/workspaces/{ws['id']}/tasks/abc123/dag-ledger")
        assert status == 200, data
        dto = json.loads(data)
        assert dto["available"] is True and dto["live"] is False
        assert dto["current"]["fragments"][0]["fragment_id"] == "F-1"
    finally:
        srv.stop()


def test_manager_dag_ledger_live_true_for_active_engine(tmp_path):
    srv, port, mgr = _mk(tmp_path)
    try:
        ws, run_id = _submit_wait(mgr, tmp_path)
        status, data = _get(
            port, f"/api/v1/workspaces/{ws['id']}/tasks/{run_id}/dag-ledger")
        assert status == 200, data
        assert json.loads(data)["live"] is True
    finally:
        srv.stop()
