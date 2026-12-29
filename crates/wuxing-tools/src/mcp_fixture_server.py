"""MCP stdio 协议夹具 server（纯标准库）——Rust/Python 客户端差分对照用。

用法：python -u mcp_fixture_server.py [--bad-version]
行帧：每行一个 JSON-RPC 2.0 对象（MCP stdio 传输规范）。
"""
import json
import os
import sys
import time

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")

TOOLS = [
    {
        "name": "echo",
        "description": "回声工具",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {"name": "multi", "description": "多段内容", "inputSchema": {"type": "object"}},
    {"name": "boom", "description": "错误结果", "inputSchema": {"type": "object"}},
    {"name": "slow", "description": "慢工具", "inputSchema": {"type": "object"}},
    {
        "name": "getenv",
        "description": "读环境变量",
        "inputSchema": {
            "type": "object",
            "properties": {"key": {"type": "string"}},
        },
    },
]


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    bad_version = "--bad-version" in sys.argv[1:]
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        mid = msg.get("id")
        if mid is None:
            continue  # 通知（notifications/initialized 等）
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "initialize":
            version = (
                "1999-01-01"
                if bad_version
                else params.get("protocolVersion", "2025-11-25")
            )
            send(
                {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {
                        "protocolVersion": version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "wuxing-fixture", "version": "1.0.0"},
                    },
                }
            )
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            if name == "echo":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {
                            "content": [
                                {
                                    "type": "text",
                                    "text": "echo: " + str(args.get("text", "")),
                                }
                            ]
                        },
                    }
                )
            elif name == "multi":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {
                            "content": [
                                {"type": "text", "text": "part1"},
                                {"type": "text", "text": "part2"},
                            ]
                        },
                    }
                )
            elif name == "boom":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {
                            "isError": True,
                            "content": [{"type": "text", "text": "boom: failed"}],
                        },
                    }
                )
            elif name == "slow":
                time.sleep(5)
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {"content": [{"type": "text", "text": "late"}]},
                    }
                )
            elif name == "getenv":
                key = str(args.get("key", ""))
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {
                            "content": [
                                {
                                    "type": "text",
                                    "text": "env:%s=%s" % (key, os.environ.get(key, "")),
                                }
                            ]
                        },
                    }
                )
            else:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "error": {"code": -32602, "message": "Unknown tool: " + str(name)},
                    }
                )
        else:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "error": {
                        "code": -32601,
                        "message": "Method not found: " + str(method),
                    },
                }
            )


if __name__ == "__main__":
    main()
