#!/usr/bin/env python3
"""Deploy the static facade site to a Tencent Cloud Lighthouse server.

用法：
  WUXING_DEPLOY_HOST=1.2.3.4 python scripts/domain/deploy_tencent.py
  python scripts/domain/deploy_tencent.py --host 1.2.3.4 --dry-run

环境变量：
  WUXING_DEPLOY_HOST  服务器公网 IP / 主机名
  WUXING_DEPLOY_USER  SSH 用户（默认 ubuntu）
  WUXING_DEPLOY_PATH  远端站点根（默认 /var/www/getfunwindz.com/site）
  WUXING_DEPLOY_KEY   可选：本地私钥路径

不保存、不打印任何密钥内容。依赖系统 ssh/scp（Windows OpenSSH 可用）。
"""

from __future__ import annotations

import argparse
import os
import pathlib
import shlex
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
SITE = "site"
PUBLIC_DOC = (
    "public/REMOTE_ACCESS.md"
    if (ROOT / "public" / "REMOTE_ACCESS.md").is_file()
    else "REMOTE_ACCESS.md"  # 公开树：overlay 文件在根（无 public/ 目录）
)
DEFAULT_USER = "ubuntu"
DEFAULT_REMOTE = "/var/www/getfunwindz.com/site"


def build_commands(
    host: str, user: str, remote: str, key: str | None = None
) -> list[list[str]]:
    """Build the ssh/scp command list; pure function for dry-run tests."""
    remote = remote.rstrip("/") or "/"
    target = f"{user}@{host}"
    ssh = ["ssh"]
    scp = ["scp"]
    if key:
        ssh += ["-i", key]
        scp += ["-i", key]
    remote_docs = f"{remote}/docs"
    return [
        [*ssh, target, f"mkdir -p {shlex.quote(remote_docs)}"],
        [*scp, "-r", f"{SITE}/.", f"{target}:{remote}/"],
        [*scp, PUBLIC_DOC, f"{target}:{remote_docs}/REMOTE_ACCESS.md"],
        [*ssh, target, f"rm -f {shlex.quote(remote + '/_headers')}"],
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("WUXING_DEPLOY_HOST"))
    parser.add_argument(
        "--user", default=os.environ.get("WUXING_DEPLOY_USER", DEFAULT_USER)
    )
    parser.add_argument(
        "--path", default=os.environ.get("WUXING_DEPLOY_PATH", DEFAULT_REMOTE)
    )
    parser.add_argument("--key", default=os.environ.get("WUXING_DEPLOY_KEY"))
    parser.add_argument(
        "--dry-run", action="store_true", help="只打印命令，不执行"
    )
    args = parser.parse_args(argv)

    if not args.host:
        parser.error("缺少 --host 或 WUXING_DEPLOY_HOST")
    if not (ROOT / SITE).is_dir():
        parser.error(f"缺少站点目录：{ROOT / SITE}")
    if not (ROOT / PUBLIC_DOC).is_file():
        parser.error(f"缺少接入文档：{ROOT / PUBLIC_DOC}")

    commands = build_commands(args.host, args.user, args.path, args.key)
    for command in commands:
        print(shlex.join(command))
        if not args.dry_run:
            subprocess.run(command, check=True, cwd=ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
