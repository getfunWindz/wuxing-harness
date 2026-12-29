"""Rust 迁移 Phase 1：工具层差分对照（Rust wuxing-tools vs Python 工具/守卫）。

用法：python -m scripts.tools_parity
退出码：0 全部一致；1 有差异（逐条打印）。

切片 1：read_file/write_file/glob；切片 2：grep/todo_write；
切片 3：sandbox/danger_guard/permissions/outside_write/shell + bash/run_tests；
切片 4：ask_user/session_search/code_mode；切片 5：skill 面 + web_policy；
切片 6：MCP stdio 客户端 + 策略面（协议夹具 server）；切片 8：web_fetch（WinHTTP + HTML→文本）。
"""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURE_FILES = {
    "a.txt": "line1\nline2\nline3\nline4\n",
    "src/main.py": "print('hi')\n",
    "src/util.py": "def f():\n    return 1\n",
    "docs/readme.md": "# doc\n",
    "node_modules/pkg/index.js": "console.log(1)\n",
    ".git/config": "[core]\n",
    "reply_cache.json": "{}",
    ".wuxing/state.json": "{}",
    "test_sample.py": (
        "import unittest\n\n\nclass T(unittest.TestCase):\n"
        "    def test_ok(self):\n        self.assertTrue(True)\n"
    ),
    "hello.txt": "你好\nline2\n",
    ".wuxing/conversation-1.jsonl": (
        '{"round": 1, "user_text": "做站点", "summary": "done",'
        ' "reply": "站点已完成，缓存 75%"}\n'
        '{"round": 2, "user_text": "改颜色", "reply": "已改为主色青碧"}\n'
        '{"round": 3, "user_text": "缓存又满了", "reply": "已清理"}\n'
    ),
    ".wuxing/trace.jsonl": '{"event":"secret"}\n',
    "user-skills/demo/SKILL.md": (
        "---\nname: demo\ndescription: 演示技能\n---\n正文\n"
    ),
    "user-skills/demo/references/guide.md": "GUIDE-CONTENT",
    "user-skills/demo/scripts/helper.py": "print(1)\n",
    "user-skills/big/SKILL.md": (
        "---\nname: big\ndescription: 大技能\n---\n" + "A" * 20000
    ),
    "user-skills/model-off/SKILL.md": (
        "---\nname: model-off\ndescription: off\nmodel_invocable: false\n---\nx\n"
    ),
    "user-skills/broken/SKILL.md": "no frontmatter\n",
    "user-skills/alpha-tool/SKILL.md": (
        "---\nname: alpha-tool\ndescription: Alpha demo tool\n---\nbody\n"
    ),
    "user-skills/beta-tool/SKILL.md": (
        "---\nname: beta-tool\ndescription: Beta demo\n---\nbody\n"
    ),
    "user-skills/dup/SKILL.md": "---\nname: dup\ndescription: 既有\n---\nx\n",
    ".agents/skills/proj-skill/SKILL.md": (
        "---\nname: proj-skill\ndescription: Project only\n---\nbody\n"
    ),
}

PURE_CALLS = {"sandbox", "danger_guard", "permissions", "outside_write", "shell",
              "web_policy"}

CONTAINER_TEMPLATE = "docker run --network none -v {workdir}:/ws {cmd_b64}"
BAD_CONTAINER_TEMPLATE = "nosuchruntime_xyz {workdir} {cmd_b64}"

CALLS = [
    # --- 切片 1：read_file / write_file / glob ---
    {"id": 1, "call": "read_file", "args": {"path": "a.txt"}},
    {"id": 2, "call": "read_file", "args": {"path": "missing.txt"}},
    {"id": 3, "call": "read_file", "args": {"path": "src"}},
    {"id": 4, "call": "read_file", "args": {"path": "../escape.txt"}},
    {"id": 5, "call": "read_file", "args": {"path": ".wuxing/state.json"}},
    {"id": 6, "call": "read_file", "args": {"path": "reply_cache.json"}},
    {"id": 7, "call": "read_file",
     "args": {"path": "a.txt", "offset": 2, "limit": 2}},
    {"id": 8, "call": "read_file",
     "args": {"path": "a.txt", "offset": 99, "limit": 2}},
    {"id": 9, "call": "write_file",
     "args": {"path": "out/new.txt", "content": "hello\n"}},
    {"id": 10, "call": "write_file",
     "args": {"path": "../evil.txt", "content": "x"}},
    {"id": 11, "call": "read_file", "args": {"path": "out/new.txt"}},
    {"id": 12, "call": "glob", "args": {"pattern": "**/*.py"}},
    {"id": 13, "call": "glob", "args": {"pattern": "*.md"}},
    {"id": 14, "call": "glob", "args": {"pattern": "src/*.py"}},
    {"id": 15, "call": "glob", "args": {"pattern": "nope*"}},
    # --- 切片 2：grep / todo_write ---
    {"id": 16, "call": "grep", "args": {"pattern": "line2"}},
    {"id": 17, "call": "grep", "args": {"pattern": "line[23]"}},
    {"id": 18, "call": "grep",
     "args": {"pattern": "^print", "include": "*.py"}},
    {"id": 19, "call": "grep", "args": {"pattern": "DEF F"}},
    {"id": 20, "call": "grep",
     "args": {"pattern": "DEF F", "case_insensitive": True}},
    {"id": 21, "call": "grep", "args": {"pattern": "line1|line3"}},
    {"id": 22, "call": "grep", "args": {"pattern": "line\\d"}},
    {"id": 23, "call": "grep",
     "args": {"pattern": "line", "max_results": 2}},
    {"id": 24, "call": "grep", "args": {"pattern": "nothing-here"}},
    {"id": 25, "call": "todo_write", "args": {"items": [
        {"content": "读文件", "status": "completed"},
        {"content": "写报告", "status": "in_progress"}]}},
    {"id": 26, "call": "todo_write", "args": {"items": []}},
    {"id": 27, "call": "todo_write", "args": {"items": [
        {"content": "x", "status": "done"}]}},
    {"id": 28, "call": "todo_write", "args": {"items": [
        {"content": "  ", "status": "pending"}]}},
    {"id": 29, "call": "todo_write",
     "args": {"items": [{"content": "x", "status": "pending"}] * 21}},
    {"id": 30, "call": "todo_write", "args": {"items": [
        {"content": "y" * 201, "status": "pending"}]}},
    # --- 切片 3：sandbox 策略 ---
    {"id": 31, "call": "sandbox",
     "args": {"op": "policy_line", "enabled": True, "workdir": "C:/ws"}},
    {"id": 32, "call": "sandbox",
     "args": {"op": "policy_line", "enabled": False, "workdir": "C:/ws"}},
    {"id": 33, "call": "sandbox",
     "args": {"op": "policy_line", "enabled": True, "workdir": "C:/ws",
              "mode": "container", "template": CONTAINER_TEMPLATE}},
    {"id": 34, "call": "sandbox",
     "args": {"op": "describe", "enabled": True, "mode": "native"}},
    {"id": 35, "call": "sandbox",
     "args": {"op": "describe", "enabled": False, "mode": "native"}},
    {"id": 36, "call": "sandbox",
     "args": {"op": "describe", "enabled": True, "mode": "container"}},
    {"id": 37, "call": "sandbox", "args": {"op": "validate", "template": ""}},
    {"id": 38, "call": "sandbox",
     "args": {"op": "validate", "template": "docker run {cmd_b64}"}},
    {"id": 39, "call": "sandbox",
     "args": {"op": "validate", "template": "docker run {workdir}"}},
    {"id": 40, "call": "sandbox",
     "args": {"op": "render", "template": "echo {workdir} {cmd_b64} {cmd}",
              "workdir": "C:/ws", "command": "echo hi"}},
    {"id": 41, "call": "sandbox",
     "args": {"op": "template_hash", "template": CONTAINER_TEMPLATE}},
]

_DANGER_CASES = [
    ("rm -rf /", "workspace-write"),
    ("rm -rf C:/Windows", "workspace-write"),
    ("rm tmp.txt", "workspace-write"),
    ("rm -rf build/", "workspace-write"),
    ("rm -rf src/old.py", "workspace-write"),
    ("sudo apt install x", "workspace-write"),
    ("format C: /q", "workspace-write"),
    ("shutdown /s /t 0", "workspace-write"),
    ("shutdown -h now", "workspace-write"),
    ("reg delete HKLM\\Software\\Foo /f", "workspace-write"),
    ("mkfs.ext4 /dev/sda1", "workspace-write"),
    ("dd if=/dev/zero of=/dev/sda bs=1M", "workspace-write"),
    ("echo shutdown later", "workspace-write"),
    ("git commit -m 'fix reboot handling'", "workspace-write"),
    ("del /q C:\\Users", "workspace-write"),
    ("del /s /q x", "workspace-write"),
    ("rd /s /q x", "workspace-write"),
    ("Remove-Item -Recurse -Force x", "workspace-write"),
    ("rm -rf ~", "workspace-write"),
    ("rm -rf ..", "workspace-write"),
    ("cd .. && rm x", "workspace-write"),
    ("rm -rf ..", "full-access"),
    ("sudo ls", "full-access"),
    ("echo rm /x", "workspace-write"),
]

for _i, (_cmd, _profile) in enumerate(_DANGER_CASES, start=42):
    CALLS.append({"id": _i, "call": "danger_guard",
                  "args": {"command": _cmd, "profile": _profile}})

_PERM_TOOLS = [
    {"name": "read_file", "permission": {"read": True}},
    {"name": "bash", "permission": {"execute": True}},
    {"name": "write_file", "permission": {"write": True}},
    {"name": "delegate", "permission": {"read": True}},
    {"name": "grep", "permission": {"read": True, "network": False}},
]
for _i, (_profile, _tools) in enumerate([
    ("read-only", _PERM_TOOLS),
    ("workspace-write", _PERM_TOOLS),
    ("full-access", _PERM_TOOLS),
    ("read-only", [
        {"name": "nothing", "permission": {}},
        {"name": "read_and_net", "permission": {"read": True, "network": True}},
        {"name": "rd", "permission": {"read": True, "destructive": False}},
    ]),
], start=67):
    CALLS.append({"id": _i, "call": "permissions",
                  "args": {"profile": _profile, "tools": _tools}})

_OUTSIDE_CASES = [
    "echo hi > out.txt",
    "echo hi > ../escape.txt",
    "printf x >> ../log.txt",
    "echo x > /dev/null",
    "echo x > NUL",
    'echo hi > "../quoted x.txt"',
    "echo a && echo b > ../x.txt",
    "echo 'a > /outside'",
    'echo "b > /tmp/xx"',
    "echo x>../nospace.txt",
    "echo hi > out.txt 2>&1",
    "echo x > $TEMP/x.txt",
    "cp a.txt ../y.txt",
    "mkdir ../newdir",
    'Set-Content -Path "../x.txt" -Value hi',
    "mkdir sub && touch sub/a.txt",
]
for _i, _cmd in enumerate(_OUTSIDE_CASES, start=71):
    CALLS.append({"id": _i, "call": "outside_write", "args": {"command": _cmd}})

for _i, _choice in enumerate(["", "cmd", "git-bash", "powershell", "wsl",
                              "no-such-shell-xyz"], start=87):
    CALLS.append({"id": _i, "call": "shell", "args": {"choice": _choice}})

CALLS += [
    # --- 切片 3：bash / run_tests ---
    {"id": 93, "call": "bash",
     "args": {"command": "echo hello-wuxing", "timeout": 10}},
    {"id": 94, "call": "bash",
     "args": {"command": "printf 'a\\nb\\n'", "timeout": 10}},
    {"id": 95, "call": "bash",
     "args": {"command": "echo oops 1>&2; exit 2", "timeout": 10}},
    {"id": 96, "call": "bash", "args": {"command": "exit 3", "timeout": 10}},
    {"id": 97, "call": "bash",
     "args": {"command": "echo hi > ../escape.txt", "timeout": 10}},
    {"id": 98, "call": "bash",
     "args": {"command": "python -c \"print('x'*25000)\"", "timeout": 30}},
    {"id": 99, "call": "bash",
     "args": {"command": "python -c \"import time; time.sleep(5)\"",
              "timeout": 1}},
    {"id": 100, "call": "bash",
     "args": {"command": "echo hi", "timeout": 10,
              "sandbox_mode": "container",
              "container_template": BAD_CONTAINER_TEMPLATE}},
    {"id": 101, "call": "run_tests", "args": {"command": "rm -rf /"}},
    {"id": 102, "call": "run_tests",
     "args": {"command": "python -c 'print(1)'"}},
    {"id": 103, "call": "run_tests",
     "args": {"command": "python -m pytest && echo done"}},
    {"id": 104, "call": "run_tests",
     "args": {"command": "python -m pytest | tee out.txt"}},
    {"id": 105, "call": "run_tests",
     "args": {"command": "python -m pytest > out.txt"}},
    {"id": 106, "call": "run_tests",
     "args": {"command": "python -m pytest -q -p no:cacheprovider test_sample.py",
              "timeout": 60}},
    {"id": 107, "call": "run_tests",
     "args": {"command": "python -m unittest discover -s . -p test_*.py",
              "timeout": 60}},
]

CALLS += [
    # --- 切片 4：ask_user / session_search / run_script ---
    {"id": 108, "call": "ask_user", "args": {"questions": [
        {"title": "范围？", "options": ["A", "B"], "multi": False},
        {"title": "第二题", "options": ["X", "Y"]}]}},
    {"id": 109, "call": "ask_user", "args": {"questions": [
        {"title": "  问  ", "options": [" A ", " B "], "multi": True}]}},
    {"id": 110, "call": "ask_user", "args": {"questions": []}},
    {"id": 111, "call": "ask_user", "args": {"questions": [
        {"title": "a", "options": ["A", "B"]},
        {"title": "b", "options": ["A", "B"]},
        {"title": "c", "options": ["A", "B"]},
        {"title": "d", "options": ["A", "B"]}]}},
    {"id": 112, "call": "ask_user", "args": {"questions": [
        {"title": "", "options": ["A", "B"]}]}},
    {"id": 113, "call": "ask_user", "args": {"questions": [
        {"title": "T", "options": ["A"]}]}},
    {"id": 114, "call": "ask_user", "args": {"questions": [
        {"title": "T", "options": ["A", "B"], "multi": "yes"}]}},
    {"id": 115, "call": "ask_user", "args": {"questions": "x"}},
    {"id": 116, "call": "session_search", "args": {"query": "缓存"}},
    {"id": 117, "call": "session_search", "args": {"query": "不存在词"}},
    {"id": 118, "call": "session_search", "args": {"query": "  "}},
    {"id": 119, "call": "session_search",
     "args": {"query": "缓存", "limit": 1}},
    {"id": 120, "call": "run_script", "args": {
        "script": ("data = read_file(path=\"hello.txt\")\n"
                   "write_file(path=\"out.txt\", content=\"N=%d\" % len(data))\n"
                   "print(\"DONE\", len(data))\n"),
        "whitelist": ["read_file", "write_file"],
        "code_mode_tools": ["read_file", "write_file"]}},
    {"id": 121, "call": "run_script", "args": {
        "script": "grep(pattern=\"x\", path=\".\")\nprint(\"NG\")\n",
        "whitelist": ["read_file"],
        "code_mode_tools": ["read_file", "grep"]}},
    {"id": 122, "call": "run_script", "args": {
        "script": ("read_file(path=\"hello.txt\")\n" * 3) + "print(\"END\")\n",
        "whitelist": ["read_file"], "code_mode_tools": ["read_file"],
        "max_calls": 2}},
    {"id": 123, "call": "run_script", "args": {
        "script": "print(\"A\" * 5000)\n", "whitelist": [], "code_mode_tools": [],
        "out_max": 200}},
    {"id": 124, "call": "run_script", "args": {
        "script": "import time\ntime.sleep(20)\n", "whitelist": [],
        "code_mode_tools": [], "default_timeout": 2.0}},
    {"id": 125, "call": "run_script", "args": {
        "script": "   \n", "whitelist": [], "code_mode_tools": []}},
    {"id": 126, "call": "run_script", "args": {
        "script": "print(1)", "whitelist": [], "code_mode_tools": [],
        "sandbox_mode": "container"}},
    {"id": 127, "call": "run_script", "args": {
        "script": "bash(command=\"rm -rf /\")\nprint(\"NG\")\n",
        "whitelist": ["bash"], "code_mode_tools": ["bash"]}},
]

CALLS += [
    # --- 切片 5：skill 面（load / search / install 确认门）---
    {"id": 128, "call": "load_skill", "args": {"skill_name": "demo"}},
    {"id": 129, "call": "load_skill",
     "args": {"skill_name": "demo", "file": "references/guide.md"}},
    {"id": 130, "call": "load_skill",
     "args": {"skill_name": "demo", "file": "../secret.txt"}},
    {"id": 131, "call": "load_skill",
     "args": {"skill_name": "demo", "file": "/etc/passwd"}},
    {"id": 132, "call": "load_skill",
     "args": {"skill_name": "demo", "file": "..\\x.txt"}},
    {"id": 133, "call": "load_skill",
     "args": {"skill_name": "demo", "file": "references/../../x"}},
    {"id": 134, "call": "load_skill",
     "args": {"skill_name": "demo", "file": "references/nope.md"}},
    {"id": 135, "call": "load_skill", "args": {"skill_name": "big"}},
    {"id": 136, "call": "load_skill",
     "args": {"skill_name": "big", "offset": 12000}},
    {"id": 137, "call": "load_skill", "args": {"skill_name": "nope"}},
    {"id": 138, "call": "load_skill", "args": {"skill_name": "model-off"}},
    {"id": 139, "call": "load_skill", "args": {"skill_name": ""}},
    {"id": 140, "call": "load_skill",
     "args": {"skill_name": "demo", "file": "scripts/helper.py"}},
    {"id": 141, "call": "search_skills", "args": {"query": ""}},
    {"id": 142, "call": "search_skills", "args": {"query": "alpha"}},
    {"id": 143, "call": "search_skills", "args": {"query": "demo"}},
    {"id": 144, "call": "search_skills", "args": {"query": "tool"}},
    {"id": 145, "call": "search_skills", "args": {"query": "zzz"}},
    {"id": 146, "call": "search_skills", "args": {"query": "alpha", "limit": 1}},
]

_INSTALL_SK = "---\nname: demo-new\ndescription: 演示技能\n---\n正文\n"
_INSTALL_SCRIPTS = {"helper.py": "print(2)\n"}
_INSTALL_HASH = hashlib.sha256(json.dumps(
    {"name": "demo-new", "content": _INSTALL_SK,
     "scripts": _INSTALL_SCRIPTS},
    ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]
_INSTALL_PID = f"ski-{_INSTALL_HASH}-1"

CALLS += [
    {"id": 147, "call": "install_skill",
     "args": {"name": "demo-new", "description": "演示技能", "content": ""}},
    {"id": 148, "call": "install_skill",
     "args": {"name": "Bad", "description": "x", "content": _INSTALL_SK}},
    {"id": 149, "call": "install_skill",
     "args": {"name": "a/b", "description": "x", "content": _INSTALL_SK}},
    {"id": 150, "call": "install_skill",
     "args": {"name": "demo-new", "description": "x", "content": "no fm"}},
    {"id": 151, "call": "install_skill",
     "args": {"name": "other-name", "description": "x", "content": _INSTALL_SK}},
    {"id": 152, "call": "install_skill",
     "args": {"name": "dup", "description": "x",
              "content": "---\nname: dup\ndescription: 既有\n---\ny"}},
    {"id": 153, "call": "install_skill",
     "args": {"name": "demo-new", "description": "演示技能",
              "content": _INSTALL_SK, "scripts": _INSTALL_SCRIPTS}},
    {"id": 154, "call": "install_skill",
     "args": {"name": "demo-new", "description": "演示技能",
              "content": _INSTALL_SK, "scripts": _INSTALL_SCRIPTS}},
    {"id": 155, "call": "install_skill_resolve",
     "args": {"pending_id": "ski-unknown-9", "approved": True}},
    {"id": 156, "call": "install_skill_resolve",
     "args": {"pending_id": _INSTALL_PID, "approved": True}},
    {"id": 157, "call": "install_skill",
     "args": {"name": "demo-new", "description": "演示技能",
              "content": _INSTALL_SK, "scripts": _INSTALL_SCRIPTS}},
    {"id": 158, "call": "read_file",
     "args": {"path": "user-skills/demo-new/SKILL.md"}},
    {"id": 159, "call": "search_skills", "args": {"query": "demo-new"}},
]

for _i, _h in enumerate([
    "127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "8.8.8.8",
    "localhost", "foo.localhost", "example.com", "", "::1", "fe80::1",
    "224.0.0.1", "0.0.0.0", "240.0.0.1", "192.0.2.1",
], start=160):
    CALLS.append({"id": _i, "call": "web_policy",
                  "args": {"op": "is_private_host", "host": _h}})

for _i, (_url, _allow, _deny) in enumerate([
    ("https://example.com/x", [], []),
    ("ftp://x/y", [], []),
    ("https:///x", [], []),
    ("", [], []),
    ("http://127.0.0.1/", [], []),
    ("http://localhost:8000/a", [], []),
    ("https://evil.com/x", [], ["evil.com"]),
    ("https://a.evil.com/x", [], ["evil.com"]),
    ("https://python.org/x", ["python.org"], []),
    ("https://notpython.org/x", ["python.org"], []),
    ("https://user:pw@example.com:8443/x?y=1", [], []),
    ("HTTPS://EXAMPLE.COM/", [], []),
], start=175):
    CALLS.append({"id": _i, "call": "web_policy",
                  "args": {"op": "check_url", "url": _url,
                           "allow": _allow, "deny": _deny}})

for _i, (_host, _allow, _deny) in enumerate([
    ("evil.com", [], ["evil.com"]),
    ("a.evil.com", [], ["evil.com"]),
    ("notevil.com", [], ["evil.com"]),
    ("python.org", ["python.org"], []),
    ("docs.python.org", ["python.org"], []),
    ("notpython.org", ["python.org"], []),
], start=187):
    CALLS.append({"id": _i, "call": "web_policy",
                  "args": {"op": "host_allowed", "host": _host,
                           "allow": _allow, "deny": _deny}})

for _i, _h in enumerate([
    "localhost", "127.0.0.1", "nonexistent-wuxing-test.invalid", "8.8.8.8",
], start=193):
    CALLS.append({"id": _i, "call": "web_policy",
                  "args": {"op": "resolve_private", "host": _h}})

GLOB_IDS = {c["id"] for c in CALLS if c["call"] == "glob"}

# --- 切片 8：web_fetch（WinHTTP 传输 + HTML→文本）---
_WF_HTML = (
    "<html><body><h1>Hi &amp; bye</h1><p>中文 para</p>"
    "<script>x()</script></body></html>"
)
_WF_GBK_HEX = "b2e2cad4"  # “测试”

CALLS += [
    {"id": 241, "call": "web_fetch",
     "args": {"op": "execute", "enabled": False, "url": "https://example.com/"}},
    {"id": 242, "call": "web_fetch",
     "args": {"op": "execute", "enabled": True, "url": ""}},
    {"id": 243, "call": "web_fetch",
     "args": {"op": "execute", "enabled": True, "url": "ftp://x/y"}},
    {"id": 244, "call": "web_fetch",
     "args": {"op": "execute", "enabled": True, "url": "https:///x"}},
    {"id": 245, "call": "web_fetch",
     "args": {"op": "execute", "enabled": True, "url": "http://127.0.0.1/admin"}},
    {"id": 246, "call": "web_fetch",
     "args": {"op": "execute", "enabled": True, "url": "http://localhost:8000/a"}},
    {"id": 247, "call": "web_fetch",
     "args": {"op": "execute", "enabled": True, "url": "https://a.evil.com/x",
              "deny": ["evil.com"]}},
    {"id": 248, "call": "web_fetch",
     "args": {"op": "execute", "enabled": True, "url": "https://example.com/x",
              "allow": ["python.org"]}},
    {"id": 249, "call": "web_fetch",
     "args": {"op": "execute", "enabled": True,
              "url": "http://nonexistent-wuxing-test.invalid/"}},
    {"id": 250, "call": "web_fetch", "args": {"op": "html_to_text", "html": _WF_HTML}},
    {"id": 251, "call": "web_fetch",
     "args": {"op": "html_to_text", "html": "<div>a</div><div>b</div>"}},
    {"id": 252, "call": "web_fetch",
     "args": {"op": "html_to_text", "html": "<ul><li>a</li><li>b</li></ul>"}},
    {"id": 253, "call": "web_fetch",
     "args": {"op": "html_to_text", "html": "a<br>b<br/>c"}},
    {"id": 254, "call": "web_fetch",
     "args": {"op": "html_to_text", "html": "<!-- c -->x<!doctype html>y"}},
    {"id": 255, "call": "web_fetch",
     "args": {"op": "html_to_text",
              "html": "<a title=\"a>b\">x</a> &amp; &notit; &#65; &#x1F600;"}},
    {"id": 256, "call": "web_fetch",
     "args": {"op": "html_to_text", "html": "<style>p{color:red}</style><p>ok</p>"}},
    {"id": 257, "call": "web_fetch",
     "args": {"op": "html_to_text", "html": "1 < 2 &amp;&amp; 3 > 2"}},
    {"id": 258, "call": "web_fetch",
     "args": {"op": "to_text", "body_hex": _WF_HTML.encode("utf-8").hex(),
              "content_type": "text/html; charset=utf-8"}},
    {"id": 259, "call": "web_fetch",
     "args": {"op": "to_text", "body_hex": _WF_GBK_HEX,
              "content_type": "text/plain; charset=gbk"}},
    {"id": 260, "call": "web_fetch",
     "args": {"op": "to_text", "body_hex": b'{"a": 1}'.hex(),
              "content_type": "application/json"}},
    {"id": 261, "call": "web_fetch",
     "args": {"op": "to_text", "body_hex": b"<p>hi</p>".hex(), "content_type": ""}},
    {"id": 262, "call": "web_fetch",
     "args": {"op": "to_text", "body_hex": b"<p>ok</p>".hex(),
              "content_type": "text/html; charset=\"utf-8\""}},
    {"id": 263, "call": "web_fetch", "args": {"op": "http_get", "url": "{HTTP_BASE}/ok"}},
    {"id": 264, "call": "web_fetch", "args": {"op": "http_get", "url": "{HTTP_BASE}/plain"}},
    {"id": 265, "call": "web_fetch", "args": {"op": "http_get", "url": "{HTTP_BASE}/404"}},
    {"id": 266, "call": "web_fetch", "args": {"op": "http_get", "url": "{HTTP_BASE}/redir"}},
    {"id": 267, "call": "web_fetch", "args": {"op": "http_get", "url": "{HTTP_BASE}/bin"}},
]


class _ParityHttpHandler(http.server.BaseHTTPRequestHandler):
    """本地差分夹具 HTTP server（127.0.0.1 随机端口；无重定向追踪）。"""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status, ctype, body: bytes, extra=None):
        self.send_response(status)
        if ctype is not None:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.path == "/ok":
            self._send(200, "text/html; charset=utf-8", _WF_HTML.encode("utf-8"))
        elif self.path == "/plain":
            self._send(200, "text/plain", b"hello plain")
        elif self.path == "/json":
            self._send(200, "application/json", b'{"a": 1}')
        elif self.path == "/bin":
            self._send(200, "application/octet-stream", b"\x00\x01")
        elif self.path == "/404":
            self._send(404, "text/html", b"nope")
        elif self.path == "/redir":
            self._send(302, "text/html", b"", extra={"Location": "/ok"})
        else:
            self._send(404, "text/plain", b"")

# --- 切片 6：MCP stdio 客户端 + 策略面（协议夹具 server）---
_MCP_SRV = "{WS}/mcp_fixture/server.py"
_MCP_ENV_BASE = {
    "API_KEY": "1", "my_token": "2", "Password": "3", "SECRET_X": "4",
    "WUXING_HOME": "5", "wuxing_lower": "6", "PATH": "/bin", "NORMAL": "ok",
}
# Windows os.environ 键名归一化为大写（wuxing_lower → WUXING_LOWER）——
# env_for 对照（经 os.environ）用无该键的副本；scrub_env 纯函数对照仍用全量。
_MCP_ENV_CLEAN = {k: v for k, v in _MCP_ENV_BASE.items() if k != "wuxing_lower"}


def _mcp_item(server, extra_args=None, **kw):
    d = {"server": server, "command": "python",
         "args": ["-u", _MCP_SRV] + list(extra_args or [])}
    d.update(kw)
    return d


CALLS += [
    {"id": 197, "call": "mcp", "args": {"op": "validate_name", "name": "echo"}},
    {"id": 198, "call": "mcp", "args": {"op": "validate_name", "name": "bad name"}},
    {"id": 199, "call": "mcp", "args": {"op": "validate_name", "name": ""}},
    {"id": 200, "call": "mcp", "args": {"op": "validate_name", "name": "a" * 33}},
    {"id": 201, "call": "mcp", "args": {"op": "validate_name", "name": "a" * 32}},
    {"id": 202, "call": "mcp", "args": {"op": "validate_name", "name": "中文"}},
    {"id": 203, "call": "mcp",
     "args": {"op": "tool_name", "server": "probe", "tool": "echo"}},
    {"id": 204, "call": "mcp",
     "args": {"op": "tool_name", "server": "bad name", "tool": "echo"}},
    {"id": 205, "call": "mcp", "args": {"op": "transport", "url": ""}},
    {"id": 206, "call": "mcp", "args": {"op": "transport", "url": "http://x"}},
    {"id": 207, "call": "mcp", "args": {"op": "transport", "url": "https://x/y"}},
    {"id": 208, "call": "mcp", "args": {"op": "transport", "url": "cmd"}},
    {"id": 209, "call": "mcp", "args": {"op": "scrub_env", "env": _MCP_ENV_BASE}},
    {"id": 210, "call": "mcp", "args": {"op": "scrub_env", "env": {}}},
    {"id": 211, "call": "mcp",
     "args": {"op": "env_for", "env": _MCP_ENV_CLEAN,
              "declared": {"FOO": "PATH", "MISSING": "NOPE",
                           "LEAK": "API_KEY", "ALLOW": "NORMAL"}}},
    {"id": 212, "call": "mcp",
     "args": {"op": "env_for", "env": {}, "declared": {"FOO": "PATH"}}},
    {"id": 213, "call": "mcp", "args": {"op": "backoff", "attempt": 1}},
    {"id": 214, "call": "mcp", "args": {"op": "backoff", "attempt": 2}},
    {"id": 215, "call": "mcp", "args": {"op": "backoff", "attempt": 3}},
    {"id": 216, "call": "mcp", "args": {"op": "backoff", "attempt": 6}},
    {"id": 217, "call": "mcp", "args": {"op": "backoff", "attempt": 7}},
    {"id": 218, "call": "mcp", "args": {"op": "backoff", "attempt": 20}},
    {"id": 219, "call": "mcp", "args": {"op": "should_unload", "attempt": 9}},
    {"id": 220, "call": "mcp", "args": {"op": "should_unload", "attempt": 10}},
    {"id": 221, "call": "mcp", "args": {"op": "should_unload", "attempt": 0}},
    {"id": 222, "call": "mcp",
     "args": {"op": "budget", "steps": [
         {"op": "failure", "now": 0.0}, {"op": "gate", "now": 0.3},
         {"op": "gate", "now": 0.5}, {"op": "failure", "now": 0.5},
         {"op": "gate", "now": 1.0}, {"op": "gate", "now": 1.5},
         {"op": "success", "now": 0.0}, {"op": "gate", "now": 0.0}]}},
    {"id": 223, "call": "mcp",
     "args": {"op": "budget", "steps": (
         [{"op": "failure", "now": float(i)} for i in range(10)]
         + [{"op": "gate", "now": 100.0}])}},
    {"id": 224, "call": "mcp", "args": {"op": "permission", "declared": {}}},
    {"id": 225, "call": "mcp",
     "args": {"op": "permission", "declared": {"read": True, "bogus": True}}},
    {"id": 226, "call": "mcp",
     "args": {"op": "permission", "declared": {"execute": True}}},
    {"id": 227, "call": "mcp", "args": {"op": "list_tools", **_mcp_item("probe")}},
    {"id": 228, "call": "mcp",
     "args": {"op": "load_tools",
              "configs": [_mcp_item("bad", ["--bad-version"]), _mcp_item("probe")]}},
    {"id": 229, "call": "mcp",
     "args": {"op": "call_tool", **_mcp_item("probe"),
              "tool": "echo", "arguments": {"text": "hi"}}},
    {"id": 230, "call": "mcp",
     "args": {"op": "call_tool", **_mcp_item("probe"),
              "tool": "echo", "arguments": {"text": "yo"}}},
    {"id": 231, "call": "mcp",
     "args": {"op": "call_tool", **_mcp_item("probe"),
              "tool": "multi", "arguments": {}}},
    {"id": 232, "call": "mcp",
     "args": {"op": "call_tool", **_mcp_item("probe"),
              "tool": "boom", "arguments": {}}},
    {"id": 233, "call": "mcp",
     "args": {"op": "call_tool", **_mcp_item("probe"),
              "tool": "nope", "arguments": {}}},
    {"id": 234, "call": "mcp",
     "args": {"op": "call_tool", **_mcp_item("probe"),
              "tool": "echo", "arguments": {"text": "again"}}},
    {"id": 235, "call": "mcp",
     "args": {"op": "call_tool",
              **_mcp_item("probe-env", env={"FOO": "PARITY_PLAIN"}),
              "tool": "getenv", "arguments": {"key": "FOO"}}},
    {"id": 236, "call": "mcp",
     "args": {"op": "call_tool",
              **_mcp_item("probe-env", env={"FOO": "PARITY_PLAIN"}),
              "tool": "getenv", "arguments": {"key": "PARITY_TOKEN"}}},
    {"id": 237, "call": "mcp",
     "args": {"op": "call_tool",
              **_mcp_item("probe-env", env={"FOO": "PARITY_PLAIN"}),
              "tool": "getenv", "arguments": {"key": "WUXING_PARITY_SECRET"}}},
    {"id": 238, "call": "mcp",
     "args": {"op": "call_tool",
              **_mcp_item("probe-env", env={"FOO": "PARITY_PLAIN"}),
              "tool": "getenv", "arguments": {"key": "PARITY_PLAIN"}}},
    {"id": 239, "call": "mcp",
     "args": {"op": "call_tool", **_mcp_item("probe-slow"),
              "tool": "slow", "arguments": {}, "timeout": 0.3}},
    {"id": 240, "call": "mcp", "args": {"op": "stats"}},
]


def _make_workspace(root: pathlib.Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in FIXTURE_FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    mcp_srv = root / "mcp_fixture" / "server.py"
    mcp_srv.parent.mkdir(parents=True, exist_ok=True)
    mcp_srv.write_text(
        (REPO_ROOT / "crates" / "wuxing-tools" / "src"
         / "mcp_fixture_server.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )


def _row(r) -> dict:
    return {"status": r.status, "content": r.content,
            "error": r.error, "tool_name": r.tool_name}


def _ok_json(tool: str, value) -> dict:
    return {"status": "ok", "content": json.dumps(value, ensure_ascii=False),
            "error": "", "tool_name": tool}


def _py_pure(root: pathlib.Path, call: str, args: dict) -> dict:
    if call == "sandbox":
        from wuxing import sandbox as sbx
        op = str(args.get("op", ""))
        enabled = bool(args.get("enabled", True))
        workdir = str(args.get("workdir", ""))
        mode = str(args.get("mode", "native"))
        template = str(args.get("template", ""))
        if op == "policy_line":
            value = {"line": sbx.policy_line(enabled, workdir, mode=mode,
                                             template=template)}
        elif op == "describe":
            value = {"text": sbx.describe(enabled, mode=mode)}
        elif op == "template_hash":
            value = {"hash": sbx.template_hash(template)}
        elif op == "validate":
            try:
                sbx.validate_container_template(template)
                value = {"ok": True, "error": ""}
            except ValueError as e:
                value = {"ok": False, "error": str(e)}
        elif op == "render":
            try:
                rendered = sbx.render_container_command(
                    template, workdir, str(args.get("command", "")))
                value = {"ok": True, "value": rendered, "error": ""}
            except ValueError as e:
                value = {"ok": False, "value": "", "error": str(e)}
        else:
            return {"status": "error", "content": "",
                    "error": f"unknown sandbox op: {op}", "tool_name": "sandbox"}
        return _ok_json("sandbox", value)
    if call == "danger_guard":
        from wuxing.danger_guard import check_command
        reason = check_command(str(args.get("command", "")),
                               profile=str(args.get("profile",
                                                   "workspace-write")))
        return _ok_json("danger_guard",
                        {"blocked": reason is not None, "reason": reason})
    if call == "permissions":
        from wuxing import permissions

        class _T:
            def __init__(self, name, perm):
                self._name = name
                self._perm = perm

            def name(self):
                return self._name

            def permission(self):
                return dict(self._perm)

        tools = [_T(str(t.get("name", "")), t.get("permission") or {})
                 for t in (args.get("tools") or [])]
        kept = [t.name() for t in permissions.allowed_tools(
            tools, str(args.get("profile", "workspace-write")))]
        return _ok_json("permissions", {"allowed": kept})
    if call == "outside_write":
        from wuxing.outside_write import detect_outside_writes
        hits = detect_outside_writes(str(args.get("command", "")), root)
        return _ok_json("outside_write", {"hits": hits})
    if call == "shell":
        from wuxing import shells
        try:
            sp = shells.resolve_shell(str(args.get("choice", "")))
            value = {"ok": True, "path": sp.path, "kind": sp.kind,
                     "args": list(sp.args)}
        except ValueError as e:
            value = {"ok": False, "error": str(e)}
        return _ok_json("shell", value)
    if call == "web_policy":
        from wuxing import web_policy as wp
        op = str(args.get("op", ""))
        allow = tuple(args.get("allow") or ())
        deny = tuple(args.get("deny") or ())
        if op == "is_private_host":
            value = {"value": wp.is_private_host(str(args.get("host", "")))}
        elif op == "host_allowed":
            value = {"value": wp.host_allowed(
                str(args.get("host", "")), allow=allow, deny=deny)}
        elif op == "check_url":
            try:
                wp.check_url(str(args.get("url", "")), allow=allow, deny=deny)
                value = {"ok": True, "error": ""}
            except ValueError as e:
                value = {"ok": False, "error": str(e)}
        elif op == "resolve_private":
            value = {"value": wp.resolve_private(str(args.get("host", "")))}
        else:
            return {"status": "error", "content": "",
                    "error": f"unknown web_policy op: {op}",
                    "tool_name": "web_policy"}
        return _ok_json("web_policy", value)
    raise KeyError(call)


def _py_run_script(ws, args: dict) -> dict:
    from wuxing.config import EngineConfig
    from wuxing.permissions import apply_tool_policy
    from wuxing.tools.base import ToolRegistry
    from wuxing.tools.bash_tool import BashTool
    from wuxing.tools.code_mode import RunScriptTool
    from wuxing.tools.fs_tools import ReadFileTool, WriteFileTool
    from wuxing.tools.run_tests_tool import RunTestsTool
    from wuxing.tools.search_tools import GlobTool, GrepTool
    from wuxing.tools.todo_tool import TodoWriteTool

    cfg = EngineConfig(
        code_mode_enabled=True,
        code_mode_timeout_s=float(args.get("default_timeout", 120.0)),
        code_mode_max_calls=int(args.get("max_calls", 64)),
        code_mode_output_max_chars=int(args.get("out_max", 20000)),
        code_mode_tools=tuple(args.get("code_mode_tools") or ()),
        sandbox_mode=str(args.get("sandbox_mode", "native")),
    )
    reg = ToolRegistry([
        ReadFileTool(ws), WriteFileTool(ws), GlobTool(ws), GrepTool(ws),
        TodoWriteTool(), BashTool(ws, timeout=30), RunTestsTool(ws, timeout=60),
    ])
    tool = RunScriptTool(ws, cfg)
    reg.register(tool)
    apply_tool_policy(reg, "workspace-write")
    tool.set_context(registry=reg, whitelist=set(args.get("whitelist") or ()))
    return _row(tool.execute(script=str(args.get("script", ""))))


def _mcp_item_cfg(item: dict, root: pathlib.Path):
    from wuxing.tools import mcp_bridge as mb
    raw_args = [str(a).replace("{WS}", str(root))
                for a in (item.get("args") or [])]
    return mb.McpServerConfig(
        name=str(item.get("server", "")),
        command=sys.executable,
        args=raw_args,
        url=item.get("url"),
        env=item.get("env"),
        permissions=item.get("permissions"),
    )


def _py_mcp(root: pathlib.Path, state: dict, args: dict) -> dict:
    """MCP 对照（真实 mcp_bridge API）——纯策略 + 协议夹具客户端。"""
    import asyncio
    from unittest import mock

    from wuxing.tools import mcp_bridge as mb

    op = args.get("op")
    if op == "validate_name":
        try:
            return _ok_json("mcp", {"ok": True,
                                    "value": mb.validate_server_name(args.get("name", ""))})
        except ValueError as e:
            return _ok_json("mcp", {"ok": False, "error": str(e)})
    if op == "tool_name":
        try:
            return _ok_json("mcp", {
                "ok": True,
                "value": mb.mcp_tool_name(args.get("server", ""), args.get("tool", "")),
            })
        except ValueError as e:
            return _ok_json("mcp", {"ok": False, "error": str(e)})
    if op == "transport":
        cfg = mb.McpServerConfig(name="srv", command="x", url=args.get("url"))
        return _ok_json("mcp", {"value": mb.transport_of(cfg)})
    if op == "scrub_env":
        return _ok_json("mcp", {"value": mb.scrub_env(args.get("env") or {})})
    if op == "env_for":
        with mock.patch.dict(os.environ, args.get("env") or {}, clear=True):
            cfg = mb.McpServerConfig(name="srv", command="x",
                                     env=args.get("declared") or None)
            return _ok_json("mcp", {"value": mb._env_for(cfg)})
    if op == "backoff":
        return _ok_json("mcp", {"value": mb.backoff_ms(int(args.get("attempt", 0)))})
    if op == "should_unload":
        return _ok_json("mcp", {
            "value": mb.should_unload(int(args.get("attempt", 0)))})
    if op == "budget":
        b = mb.ReconnectBudget()
        results = []
        for step in args.get("steps") or []:
            sop = step.get("op")
            now = float(step.get("now", 0.0))
            if sop == "failure":
                b.now = (lambda t=now: t)
                results.append(b.on_failure())
            elif sop == "gate":
                b.now = (lambda t=now: t)
                results.append(b.gate())
            elif sop == "success":
                b.on_success()
                results.append(None)
        return _ok_json("mcp", {"results": results, "attempts": b.attempts,
                                "unloaded": b.unloaded, "next_at": b.next_at})
    if op == "permission":
        cfg = mb.McpServerConfig(name="srv", command="x",
                                 permissions=args.get("declared") or None)
        a = mb.McpToolAdapter("srv", "tool", "", {}, cfg)
        return _ok_json("mcp", {"value": a.permission()})
    if op == "list_tools":
        cfg = _mcp_item_cfg(args, root)
        try:
            adapters = asyncio.run(mb._load_one(cfg))
            rows = [{"name": t.name(), "description": t.description(),
                     "input_schema": t.input_schema()} for t in adapters]
            return _ok_json("mcp", {"ok": True, "tools": rows})
        except Exception as e:  # 实测：SDK 失败可能包为 ExceptionGroup
            return _ok_json("mcp", {"ok": False,
                                    "error": f"{type(e).__name__}: {e}"})
    if op == "load_tools":
        cfgs = [_mcp_item_cfg(item, root) for item in args.get("configs") or []]
        adapters = asyncio.run(mb.load_mcp_tools(cfgs))
        rows = [{"name": t.name(), "description": t.description(),
                 "input_schema": t.input_schema()} for t in adapters]
        return _ok_json("mcp", {"tools": rows})
    if op == "call_tool":
        cfg = _mcp_item_cfg(args, root)
        tool = str(args.get("tool", ""))
        arguments = args.get("arguments") or {}
        timeout = float(args.get("timeout", 30.0))
        adapter = mb.McpToolAdapter(cfg.name, tool, "", {}, cfg,
                                    timeout=timeout, pool=state["pool"])
        return _row(adapter.execute(**arguments))
    if op == "stats":
        return _ok_json("mcp", {"value": state["pool"].stats})
    return _ok_json("mcp", {"error": f"unknown mcp op: {op}"})


def _py_web_fetch(root: pathlib.Path, args: dict) -> dict:
    """web_fetch 对照（真实 WebFetchTool / _to_text / _http_get）。"""
    from wuxing.config import EngineConfig
    from wuxing.tools import web_tool as wt
    from wuxing.workspace import Workspace

    op = args.get("op")
    base = os.environ.get("PARITY_HTTP_BASE", "")
    if op == "execute":
        cfg = EngineConfig(
            web_fetch_enabled=bool(args.get("enabled", False)),
            web_fetch_domains_allow=list(args.get("allow") or []),
            web_fetch_domains_deny=list(args.get("deny") or []),
        )
        tool = wt.WebFetchTool(Workspace(root), cfg)
        url = str(args.get("url", "")).replace("{HTTP_BASE}", base)
        return _row(tool.execute(url=url, max_chars=int(args.get("max_chars", 0))))
    if op == "html_to_text":
        html = str(args.get("html", ""))
        value = wt._to_text(html.encode("utf-8"), "text/html; charset=utf-8")
        return _ok_json("web_fetch", {"value": value})
    if op == "to_text":
        body = bytes.fromhex(str(args.get("body_hex", "")))
        value = wt._to_text(body, str(args.get("content_type", "")))
        return _ok_json("web_fetch", {"value": value})
    if op == "http_get":
        url = str(args.get("url", "")).replace("{HTTP_BASE}", base)
        try:
            status, ctype, body, loc = wt._http_get(
                url, float(args.get("timeout", 20.0)))
            return _ok_json("web_fetch", {
                "status": status, "content_type": ctype,
                "body": body.decode("utf-8", "replace"), "location": loc})
        except Exception as e:
            return _ok_json("web_fetch", {"error": f"{type(e).__name__}: {e}"})
    return _ok_json("web_fetch", {"error": f"unknown web_fetch op: {op}"})


def _run_python(root: pathlib.Path) -> dict:
    from wuxing.skills import SkillRegistry
    from wuxing.tools import mcp_bridge as mb
    from wuxing.tools import search_tools
    from wuxing.tools.ask_tool import AskUserTool
    from wuxing.tools.bash_tool import BashTool
    from wuxing.tools.fs_tools import ReadFileTool, WriteFileTool
    from wuxing.tools.run_tests_tool import RunTestsTool
    from wuxing.tools.session_tools import SessionSearchTool
    from wuxing.tools.skill_tool import (
        InstallSkillTool,
        LoadSkillTool,
        SearchSkillsTool,
    )
    from wuxing.tools.todo_tool import TodoWriteTool
    from wuxing.workspace import Workspace

    saved = search_tools.find_ripgrep
    search_tools.find_ripgrep = lambda: None   # 强制纯扫描兜底路径
    state = {"pool": mb.McpConnectionPool()}
    try:
        ws = Workspace(root)
        skill_reg = SkillRegistry(user_dir=ws.root / "user-skills",
                                  project_dir=ws.root / ".agents" / "skills")
        tools = {"read_file": ReadFileTool(ws), "write_file": WriteFileTool(ws),
                 "glob": search_tools.GlobTool(ws),
                 "grep": search_tools.GrepTool(ws),
                 "todo_write": TodoWriteTool(),
                 "ask_user": AskUserTool(),
                 "session_search": SessionSearchTool(ws),
                 "load_skill": LoadSkillTool(skill_reg),
                 "search_skills": SearchSkillsTool(skill_reg),
                 "install_skill": InstallSkillTool(skill_reg)}
        out = {}
        for c in CALLS:
            name, args = c["call"], dict(c.get("args") or {})
            if name in PURE_CALLS:
                out[c["id"]] = _py_pure(root, name, args)
                continue
            if name == "mcp":
                out[c["id"]] = _py_mcp(root, state, args)
                continue
            if name == "web_fetch":
                out[c["id"]] = _py_web_fetch(root, args)
                continue
            if name == "run_script":
                out[c["id"]] = _py_run_script(ws, args)
                continue
            if name == "install_skill_resolve":
                resolved = tools["install_skill"].resolve(
                    str(args.get("pending_id", "")),
                    bool(args.get("approved", False)))
                out[c["id"]] = {
                    "status": "ok",
                    "content": json.dumps(resolved, ensure_ascii=False),
                    "error": "", "tool_name": "install_skill_resolve"}
                continue
            if name in ("bash", "run_tests"):
                kw = {
                    "timeout": float(args.get("default_timeout", 120.0)),
                    "sandbox_enabled": bool(args.get("sandbox_enabled", True)),
                    "sandbox_mode": str(args.get("sandbox_mode", "native")),
                    "container_template": str(args.get("container_template", "")),
                    "shell_path": str(args.get("shell_path", "")),
                }
                tool = BashTool(ws, **kw) if name == "bash" else RunTestsTool(ws, **kw)
                r = tool.execute(command=str(args.get("command", "")),
                                 timeout=args.get("timeout"))
            else:
                r = tools[name].execute(**args)
            out[c["id"]] = _row(r)
        return out
    finally:
        search_tools.find_ripgrep = saved
        try:
            state["pool"].close()
        except Exception:
            pass


def _rust_bin(target_dir: str) -> pathlib.Path:
    exe = "wuxing-tools.exe" if os.name == "nt" else "wuxing-tools"
    return pathlib.Path(target_dir) / "debug" / exe


def _run_rust(root: pathlib.Path, target_dir: str) -> dict:
    exe = _rust_bin(target_dir)
    if not exe.is_file():
        env = dict(os.environ, CARGO_TARGET_DIR=target_dir)
        proc = subprocess.run(
            ["cargo", "build", "--offline", "--manifest-path",
             str(REPO_ROOT / "crates" / "Cargo.toml")],
            capture_output=True, text=True, timeout=600, env=env, check=False)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr[-2000:])
    payload = "\n".join(json.dumps(c, ensure_ascii=False) for c in CALLS) + "\n"
    proc = subprocess.run([str(exe), "--workspace", str(root)],
                          input=payload, capture_output=True, text=True,
                          timeout=300, encoding="utf-8", check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-2000:])
    out = {}
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        out[row["id"]] = {k: row.get(k, "") for k in
                          ("status", "content", "error", "tool_name")}
    return out


def _glob_norm(content: str) -> tuple:
    """glob 内容归一化：正文按行排序（遍历顺序依赖 fs）+ 尾部 limit 提示原样。"""
    if "\n\n[" in content:
        body, hint = content.split("\n\n[", 1)
        return (tuple(sorted(body.splitlines())), hint)
    return (tuple(sorted(content.splitlines())), "")


def _norm_run_script(text: str, root) -> str:
    if root is not None:
        variants = {str(root), str(root).replace("\\", "/"),
                    str(root).replace("/", "\\")}
        try:
            rp = os.path.realpath(str(root))
            variants |= {rp, rp.replace("\\", "/"), rp.replace("/", "\\")}
        except Exception:
            pass
        variants |= {"\\\\?\\" + v for v in list(variants) if v}
        for v in sorted((v for v in variants if v), key=len, reverse=True):
            text = text.replace(v, "<WS>")
    text = text.replace("\\\\?\\", "")
    text = re.sub(r"(\.wuxing[\\/]+code[\\/]+)[^\s\r\n）'\"]*", r"\1<FILE>", text)
    text = re.sub(r"[A-Za-z]:[\\/][^\s\r\n'\"]*?[\\/]ws[\\/]", "<WS>/", text)
    return text


_PATH_CALLS = {"run_script", "load_skill", "search_skills",
               "install_skill", "install_skill_resolve"}


def _norm_content(call_name: str, content: str, root=None) -> str:
    if call_name in ("mcp", "web_fetch"):
        try:
            return json.dumps(json.loads(content), ensure_ascii=False,
                              sort_keys=True)
        except Exception:
            return content
    if call_name in PURE_CALLS:
        try:
            return json.dumps(json.loads(content), ensure_ascii=False,
                              sort_keys=True)
        except Exception:
            return content
    if call_name == "run_tests":
        return re.sub(r"in \d+\.\d+s", "in Xs", content)
    if call_name == "install_skill_resolve":
        try:
            return json.dumps(json.loads(content), ensure_ascii=False,
                              sort_keys=True)
        except Exception:
            return content
    if call_name in _PATH_CALLS:
        return _norm_run_script(content, root)
    return content


def _norm_error(call_name: str, args: dict, error: str, root=None) -> str:
    if call_name == "bash" and (args or {}).get("sandbox_mode") == "container":
        m = re.match(r"^(container: 容器运行时失败（exit \d+）:)(.*)$",
                     error, re.DOTALL)
        if m:
            detail = "nonempty" if m.group(2).strip() else "empty"
            return f"{m.group(1)} detail={detail}"
    if call_name in _PATH_CALLS:
        return _norm_run_script(error, root)
    return error


def compare(py: dict, rs: dict, roots: tuple | None = None) -> list:
    root_py, root_rs = roots if roots else (None, None)
    diffs = []
    for c in CALLS:
        cid = c["id"]
        a, b = py.get(cid) or {}, rs.get(cid) or {}
        name = c["call"]
        args = c.get("args") or {}
        if cid in GLOB_IDS:
            if (a.get("status"), _glob_norm(str(a.get("content", ""))),
                    a.get("error")) != (
                    b.get("status"), _glob_norm(str(b.get("content", ""))),
                    b.get("error")):
                diffs.append({"id": cid, "call": name, "py": a, "rs": b})
            continue
        na = {
            "status": a.get("status"),
            "content": _norm_content(name, str(a.get("content", "")), root_py),
            "error": _norm_error(name, args, str(a.get("error", "")), root_py),
            "tool_name": a.get("tool_name"),
        }
        nb = {
            "status": b.get("status"),
            "content": _norm_content(name, str(b.get("content", "")), root_rs),
            "error": _norm_error(name, args, str(b.get("error", "")), root_rs),
            "tool_name": b.get("tool_name"),
        }
        if na != nb:
            diffs.append({"id": cid, "call": name, "py": a, "rs": b})
    return diffs


def run_parity(target_dir: str | None = None) -> list:
    target = target_dir or os.environ.get(
        "CARGO_TARGET_DIR",
        tempfile.mkdtemp(prefix="wuxing-cargo-target-"))
    with tempfile.TemporaryDirectory(prefix="wuxing-parity-py-") as d1, \
            tempfile.TemporaryDirectory(prefix="wuxing-parity-rs-") as d2:
        root_py, root_rs = pathlib.Path(d1) / "ws", pathlib.Path(d2) / "ws"
        _make_workspace(root_py)
        _make_workspace(root_rs)
        extra_env = {
            "PARITY_PLAIN": "plain",
            "PARITY_TOKEN": "tok",
            "WUXING_PARITY_SECRET": "topsecret",
        }
        saved_env = {k: os.environ.get(k) for k in extra_env}
        os.environ.update(extra_env)
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), _ParityHttpHandler)
        os.environ["PARITY_HTTP_BASE"] = (
            f"http://127.0.0.1:{server.server_address[1]}")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            py = _run_python(root_py)
            rs = _run_rust(root_rs, target)
        finally:
            server.shutdown()
            server.server_close()
            os.environ.pop("PARITY_HTTP_BASE", None)
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return compare(py, rs, roots=(root_py, root_rs))


def main(argv: list[str] | None = None) -> int:
    if shutil.which("cargo") is None:
        print("[parity] cargo 不可用——跳过")
        return 0
    diffs = run_parity()
    if diffs:
        for d in diffs:
            print("[parity] 差异:", json.dumps(d, ensure_ascii=False)[:600])
        print(f"[parity] FAIL：{len(diffs)} 处差异")
        return 1
    print(f"[parity] OK：{len(CALLS)} 个调用一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
