
import json, os, runpy, socket, sys


class _Api:
    def __init__(self):
        self._sock = socket.create_connection(
            ("127.0.0.1", int(os.environ["WUXING_CODE_PORT"])), timeout=30)
        self._f = self._sock.makefile("rw", encoding="utf-8")
        self._token = os.environ["WUXING_CODE_TOKEN"]
        self._tools = json.loads(os.environ["WUXING_CODE_TOOLS"])
        self._n = 0

    def call(self, name, args=None):
        if name not in self._tools:
            raise PermissionError("tool not allowed in code mode: %s" % name)
        self._n += 1
        self._f.write(json.dumps(
            {"token": self._token, "id": self._n, "tool": name,
             "args": args or {}}, ensure_ascii=False) + "\n")
        self._f.flush()
        line = self._f.readline()
        if not line:
            raise RuntimeError("code mode: engine connection closed")
        resp = json.loads(line)
        if resp.get("status") == "ok":
            return resp.get("content", "")
        raise RuntimeError("%s: %s" % (resp.get("status"), resp.get("error")))


_api = _Api()


def _mk(name):
    def _fn(**kwargs):
        return _api.call(name, kwargs)
    _fn.__name__ = name
    return _fn


_g = {n: _mk(n) for n in _api._tools}


def _denied(name):
    def _fn(**kwargs):
        raise PermissionError("tool not allowed in code mode: %s" % name)
    _fn.__name__ = name
    return _fn


for _n in json.loads(os.environ.get("WUXING_CODE_SUBSET", "[]")):
    if _n not in _g:
        _g[_n] = _denied(_n)
_g["tool"] = _api.call
runpy.run_path(sys.argv[1], run_name="__main__", init_globals=_g)
