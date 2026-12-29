"""生成 `crates/wuxing-tools/src/html_entities.rs`（HTML 命名实体表 + 数字字符引用无效表）。

来源（Python SSOT，`wuxing/tools/web_tool.py` 的 `html.parser` 同源）：
- `html.entities.html5`（命名实体表）
- `html._invalid_charrefs`（数字引用特殊映射 0x00..0x9f）
- `html._invalid_codepoints`（非法码点 → 删除）

用法：
  python -m scripts.gen_html_entities_rs            # 写文件
  python -m scripts.gen_html_entities_rs --check    # 比对磁盘（不一致 → 退出码 1）
"""
from __future__ import annotations

import html
import html.entities
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = REPO_ROOT / "crates" / "wuxing-tools" / "src" / "html_entities.rs"


def _rust_str(s: str) -> str:
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif 0x20 <= o < 0x7F:
            out.append(ch)
        else:
            out.append(f"\\u{{{o:X}}}")
    out.append('"')
    return "".join(out)


def render() -> str:
    lines: list[str] = [
        "//! 生成物（禁手改）：`python -m scripts.gen_html_entities_rs` 从 Python 生成。",
        (
            "//! 来源：`html.entities.html5` / `html._invalid_charrefs` /"
            " `html._invalid_codepoints`。"
        ),
        "",
        f"/// 命名实体表（{len(html.entities.html5)} 条，按键字节序排序）。",
        "pub static HTML5: &[(&str, &str)] = &[",
    ]
    for key, value in sorted(html.entities.html5.items()):
        lines.append(f"    ({_rust_str(key)}, {_rust_str(value)}),")
    lines.append("];")
    lines.append("")
    lines.append(
        f"/// 数字字符引用特殊映射（{len(html._invalid_charrefs)} 条，按码点排序）。"
    )
    lines.append("pub static INVALID_CHARREFS: &[(u32, &str)] = &[")
    for num, value in sorted(html._invalid_charrefs.items()):
        lines.append(f"    ({num}, {_rust_str(value)}),")
    lines.append("];")
    lines.append("")
    lines.append(
        f"/// 非法码点（{len(html._invalid_codepoints)} 条，删除；按码点排序）。"
    )
    lines.append("pub static INVALID_CODEPOINTS: &[u32] = &[")
    items = sorted(html._invalid_codepoints)
    for i in range(0, len(items), 12):
        chunk = ", ".join(str(x) for x in items[i:i + 12])
        lines.append(f"    {chunk},")
    lines.append("];")
    lines.append("")
    lines.append(
        """/// 命名实体查找（精确 key；二分）。
pub fn lookup(name: &str) -> Option<&'static str> {
    HTML5
        .binary_search_by(|(k, _)| k.as_bytes().cmp(name.as_bytes()))
        .ok()
        .map(|i| HTML5[i].1)
}

/// 数字引用特殊映射（u64 输入：超大数字按 None → 调用方走 >0x10FFFF 分支）。
pub fn invalid_charref(num: u64) -> Option<&'static str> {
    let n = u32::try_from(num).ok()?;
    INVALID_CHARREFS
        .binary_search_by_key(&n, |(k, _)| *k)
        .ok()
        .map(|i| INVALID_CHARREFS[i].1)
}

/// 非法码点判定（二分）。
pub fn is_invalid_codepoint(num: u32) -> bool {
    INVALID_CODEPOINTS.binary_search(&num).is_ok()
}
"""
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    content = render()
    if "--check" in args:
        if not OUT.is_file():
            print(f"[html-entities] 缺少生成物：{OUT}")
            return 1
        current = OUT.read_text(encoding="utf-8")
        if current != content:
            print("[html-entities] 生成物与 Python 源不一致——请重跑生成器")
            return 1
        print(f"[html-entities] 一致（{len(html.entities.html5)} 命名实体）")
        return 0
    OUT.write_text(content, encoding="utf-8")
    print(f"[html-entities] 已生成 {OUT}（{len(html.entities.html5)} 命名实体）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
