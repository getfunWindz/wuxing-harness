# wuxing-demo-extension-wasm（WUXING WASM 扩展示例 / 对照 fixture）

B4 扩展 API（WASM 组件 + wasmtime 宿主）的示例扩展包，也是 `crates/wuxing-ext` 宿主测试的
语义对照 fixture（对应 Python 示例 `docs/examples/extensions/wuxing-demo-extension`）。

> 说明：Python 后端默认（Phase 6 前）仍走 Python 扩展示例；本目录是 **Rust 执行层（B4）** 的
> WASM 示例（B4 ADR §6：示例扩展在宿主落地时改写为 WASM 对照 fixture）。两者语义对照：
> 提示词段（execute 域）+ 只读工具 `demo_text_stats`（行/词/字符统计，经 `fs.read` 能力）+ 
> `TaskDone` 只读钩子（写 `extension_log` trace）。

## 包布局

| 文件 | 作用 |
|---|---|
| `extension.toml` | manifest：`name` / `version` / `api_version`（`wuxing:extension@1`）/ `description` / `[capabilities]` |
| `extension.wasm` | WASM 组件（guest 导出 `api-version` / `register` / `dispatch`；import `wuxing:extension/log@1.0.0` + `wuxing:extension/fs-read@1.0.0`） |

- 能力声明：`fs_read_roots = ["data"]`（只读根为包内 `data/`；组件实际 import `fs-read` 与声明对拍一致）。
- guest 源码：`crates/wuxing-ext/tests/fixtures/guests/demo/`（构建脚本 `python -m scripts.build_ext_fixtures`
  → 产物写 `crates/wuxing-ext/tests/fixtures/wasm/demo.wasm`，本目录 `extension.wasm` 与之相同）。

## 安装位置（Rust 后端宿主根顺序）

`~/.wuxing/extensions/<name>/` → `<workspace>/.wuxing/extensions/<name>/` → `extension_dirs`
（目录名 = 扩展名；按目录名排序；preset `extensions.enable/disable` 通配；`isolated` 零加载）。

## 注册面

- 提示词段：`已加载 wuxing-demo-extension：文本类统计请优先调用 demo_text_stats 工具。`（domains `["execute"]`）。
- 工具：`demo_text_stats(path)`（权限 `{"read": true}`，domains `["execute"]`）→ `{"path","lines","words","chars"}`；
  越界/超 1 MiB/非 UTF-8 → `{"error": ...}`。
- 钩子：`TaskDone`（只读观察 → `extension_log`）、`ToolCallRequested`（`demo_text_stats` → allow + `updated_input.path`；
  `ask_tool`/`deny_tool` → ask）、`UserPromptSubmit`（`additional_context`）。
- 命令：`demo-cmd`（参数 `path: str` 必填；`n: int` 默认 2；`loud: bool` 默认 false；`scale: float` 默认 1.0）。

## 红线（宿主强制，不信任 guest）

`tool_call` 合并 deny>ask>allow；allow 不绕守卫/权限；无 ambient authority（未声明能力不导入也不提供）；
超时（epoch）→ `tool-call` deny / 只读钩子跳过 / 工具与命令 error 可见；错误 trace 可见。
