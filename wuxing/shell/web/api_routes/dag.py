"""Wave3（2026-12-07）：DAG 修订账本查看/重规划路由。"""
from wuxing.shell.web.server import error_response, json_response

from .base import _guard


def register(server, ctx) -> None:
    manager = ctx.manager

    @_guard
    def h_dag_ledger(req):
        return json_response(manager.dag_ledger(
            req.params["run"], ws_id=req.params["ws"]))

    @_guard
    def h_dag_replan(req):
        body = req.json()
        fragments = body.get("fragments")
        if not isinstance(fragments, list):
            return error_response(422, "invalid", "fragments 需要数组")
        return json_response(manager.replan_dag(
            req.params["run"], fragments,
            reason=str(body.get("reason") or "replan"),
            owner=str(body.get("owner") or ""),
            ws_id=req.params["ws"]))

    server.add_route(
        "GET",
        r"^/api/v1/workspaces/(?P<ws>[0-9a-f]+)/tasks/(?P<run>[0-9a-f]+)"
        r"/dag-ledger$", h_dag_ledger)
    server.add_route(
        "POST",
        r"^/api/v1/workspaces/(?P<ws>[0-9a-f]+)/tasks/(?P<run>[0-9a-f]+)"
        r"/dag-ledger/replan$", h_dag_replan)
