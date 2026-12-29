import pathlib
import re
import subprocess
import sys

SITE = pathlib.Path(__file__).resolve().parents[2] / "site"
ROOT = pathlib.Path(__file__).resolve().parents[2]
PAGES = (
    "index.html",
    "404.html",
    "downloads/index.html",
    "docs/index.html",
    "docs/remote-access.html",
)
# 部署时生成（不进源树，避免与 public/ 副本双写漂移）
BUILT = {"docs/REMOTE_ACCESS.md": ("public/REMOTE_ACCESS.md", "REMOTE_ACCESS.md")}


def test_required_pages_exist():
    for rel in PAGES:
        assert (SITE / rel).is_file(), f"缺页面 {rel}"


def _resolve(rel: str, href: str) -> pathlib.Path:
    path = href.split("#")[0].split("?")[0]
    if path.startswith("/"):
        target = SITE / path.lstrip("/")
    else:
        target = (SITE / rel).parent / path
    if path == "" or path.endswith("/"):
        target = target / "index.html"
    return target


def _is_built(page_rel: str, href: str) -> bool:
    raw = href.split("#")[0].split("?")[0]
    if raw.startswith("/"):
        candidate = raw.lstrip("/")
    else:
        base = pathlib.PurePosixPath(page_rel).parent
        candidate = str(base / raw) if str(base) != "." else raw
    candidate = pathlib.PurePosixPath(candidate).as_posix()
    for built, source in BUILT.items():
        sources = source if isinstance(source, tuple) else (source,)
        if candidate == built and any((ROOT / s).is_file() for s in sources):
            return True
    return False


def test_all_internal_links_resolve():
    problems = []
    for rel in PAGES:
        html = (SITE / rel).read_text(encoding="utf-8")
        for href in re.findall(r'(?:href|src)="([^"]+)"', html):
            if href.startswith(("http://", "https://", "mailto:", "#", "data:")):
                continue
            if not _resolve(rel, href).exists() and not _is_built(rel, href):
                problems.append(f"{rel} -> {href}")
    assert not problems, problems


def test_deploy_script_copies_remote_access_doc():
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/domain/deploy_tencent.py"),
            "--dry-run",
            "--host",
            "example.com",
            "--user",
            "ubuntu",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "REMOTE_ACCESS.md" in result.stdout
    assert "docs/REMOTE_ACCESS.md" in result.stdout


def test_no_external_assets():
    offenders = []
    for rel in PAGES:
        html = (SITE / rel).read_text(encoding="utf-8")
        for url in re.findall(r'src="(https?://[^"]+)"', html):
            host = url.split("/")[2]
            if not host.endswith("getfunwindz.com"):
                offenders.append(f"{rel} -> {url}")
        for url in re.findall(r'<link[^>]+href="(https?://[^"]+)"', html):
            host = url.split("/")[2]
            if not host.endswith("getfunwindz.com"):
                offenders.append(f"{rel} -> {url}")
    assert not offenders, offenders


def test_pages_have_title_and_viewport():
    for rel in PAGES:
        html = (SITE / rel).read_text(encoding="utf-8")
        assert "<title>" in html and 'name="viewport"' in html, rel


def test_site_name_matches_filing_name():
    for rel in PAGES:
        html = (SITE / rel).read_text(encoding="utf-8")
        assert "无形灵感分享" in html, rel


def test_no_cloudflare_pages_or_tunnel_entry_claims():
    forbidden = ("Cloudflare Pages", "本域名提供 Tunnel 入口位", "分发入口")
    for rel in PAGES:
        html = (SITE / rel).read_text(encoding="utf-8")
        for text in forbidden:
            assert text not in html, f"{rel} 仍含：{text}"


def test_headers_file_removed():
    assert not (SITE / "_headers").exists()


def test_nginx_config_covers_tencent_tls_baseline():
    conf = (ROOT / "deploy/nginx/getfunwindz.conf").read_text(encoding="utf-8").lower()
    for key in (
        "content-security-policy",
        "strict-transport-security",
        "x-content-type-options",
        "referrer-policy",
        "permissions-policy",
        "x-frame-options",
    ):
        assert key in conf, key
    assert "ssl_certificate" in conf
    assert "getfunwindz.com" in conf
    assert "www.getfunwindz.com" in conf
    assert "return 301 https://getfunwindz.com" in conf
    assert re.search(r"root\s+/var/www/getfunwindz\.com/site", conf)
    assert "error_page 404 /404.html" in conf
    assert "types { text/plain md; }" in conf


def test_stylesheet_has_dark_mode_and_no_remote_import():
    css = (SITE / "styles.css").read_text(encoding="utf-8")
    assert "prefers-color-scheme" in css
    assert "@import" not in css and "url(http" not in css
