"""配置 schema（P11：字段声明单源——DSH schemastery 的轻量 Python 版）。

FIELD_SPECS：引擎配置字段声明（名称 → {type, default, enum?, desc}）。
validate_config(data)：load 时校验（早报——构造前失败）。
gen_schema()：生成 JSON Schema（$schema IDE 体验）。
"""
import re
from dataclasses import dataclass
from typing import Any

from wuxing.credentials import REF_RE as _CREDENTIAL_REF_RE
from wuxing.sandbox import validate_container_template

# LLM provider 合法类型（factory 支持）
VALID_PROVIDER_TYPES = ("deepseek", "openai", "anthropic", "responses", "mock")

# providers 注册表（R3-1）：供应商 id 唯一；type 不含 mock（无供应商语义）
PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
PROVIDER_TYPES = tuple(t for t in VALID_PROVIDER_TYPES if t != "mock")

# MCP 服务器名契约（R3-2/M1：工具命名 mcp__<server>__<tool>）
_MCP_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

@dataclass
class FieldSpec:
    name: str
    type: str                      # "int"|"float"|"bool"|"str"|"tuple"|"dict"
    default: Any = None
    enum: tuple | None = None      # 合法值集（如 provider 类型）
    desc: str = ""
    scope: str = "next"            # 生效范围：now（即时）/ next（下个任务）/ restart（需重启）
    item_type: str = ""            # list 项校验：""（仅类型）/ "mcp"（MCP 条目契约）/ "str"（非空字符串）

FIELD_SPECS = [
    FieldSpec("max_loop_rounds", "int", 6, desc="执行单元轮数基线（到达→机械评分+自评，不失败）"),
    FieldSpec("max_loop_rounds_hard", "int", 12, desc="轮数安全上限（唯一硬停——真测裁决 W2）"),
    FieldSpec("max_unit_budget_hard", "int", 12, desc="调用安全上限（唯一硬停——同上）"),
    FieldSpec("fragment_max_attempts", "int", 2, desc="同碎片最大尝试次数（含首次；达上限后只调度未尝试碎片并留痕）"),
    FieldSpec("max_unit_budget", "int", 5, desc="执行单元 LLM 调用预算（L4 真跑：3 轮不足——探索+产出+声明需≥4）"),
    FieldSpec("provider_retry_max", "int", 1, desc="provider 类失败的自动重试次数（0=关闭；S1-A）"),
    FieldSpec("provider_retry_backoff_s", "float", 15.0, desc="自动重试前固定等待秒数（S1-A）"),
    FieldSpec("default_artifact_dir", "str", "artifacts"),
    FieldSpec("default_domains", "tuple", ("plan", "execute", "verify", "user")),
    FieldSpec("confirm_threshold", "float", 0.0, desc="0=全自动 1=全确认"),
    FieldSpec("confirm_threshold_difficulty", "float", 0.5),
    FieldSpec("max_parallel_units", "int", 8, desc="碎片并行度（目标 8/硬上限 10——用户裁决）"),
    FieldSpec("continuous_scheduling_enabled", "bool", False,
              desc="连续调度：依赖完成即派发下游（默认 off，A/B 后切）"),
    FieldSpec("speed_tier", "str", "fast",
              enum=("fast", "normal", "max", "standard", "audit"),
              desc="速度档位：fast/normal/max；standard→normal、audit→max 为兼容别名（默认 fast）"),
    FieldSpec("auto_tier", "bool", True,
              desc="自动档位决策（默认开：fast 覆盖不了自动升 normal；shadow 只记录 would_be_max）"),
    FieldSpec("auto_trim_target_ratio", "float", 0.9,
              desc="auto-trim 滞回目标比例（默认 0.9；0=旧公式；>0 时 target=min(trigger, trigger*ratio)）"),
    FieldSpec("dag_ledger_enabled", "bool", False,
              desc="DAG 修订账本（owner/claim/replan；默认 off）"),
    FieldSpec("dag_ledger_consume_enabled", "bool", False,
              desc="后续 run 消费账本最新 revision（默认 off）"),
    FieldSpec("prompt_language", "str", "zh",
              enum=("zh", "en"),
              desc="内置注入语言（默认 zh；en=英文 Phase 1，A/B 后再切，标记/摘要保持中文）"),
    FieldSpec("response_language", "str", "auto",
              enum=("auto", "zh", "en"),
              desc="回复语言（auto=用户语言；仅英文注入时注入该行）"),
    FieldSpec("response_language_line", "bool", True,
              desc="是否注入回复语言行（默认开；仅英文注入时生效）"),
    FieldSpec("concise_output_enabled", "bool", False,
              desc="英文简洁输出约束（system 尾部固定行；默认 off，A/B 后切）"),
    FieldSpec("simple_task_fast_path_enabled", "bool", False,
              desc="简单任务快速路径：跳过冗余 plan（fast 档开启；默认 off）"),
    FieldSpec("simple_task_skip_verify_enabled", "bool", False,
              desc="简单任务连同 verify 一起跳过（默认 off；A/B 后再挂 fast）"),
    FieldSpec("max_parallel_tools", "int", 8,
              desc="单碎片工具批量并发上限（目标 8/硬上限 10——工具层防失控）"),
    FieldSpec("domain_router_enabled", "bool", False,
              desc="确定性四域路由（Phase 1；默认关，先 shadow 对照关键词路由）"),
    FieldSpec("domain_router_shadow", "bool", True,
              desc="域路由 shadow：只记录新旧差异，不改变路由"),
    FieldSpec("domain_router_prior_weight", "float", 0.25,
              desc="LLM domain_dist 作为先验的权重上限（≤0.5）"),
    FieldSpec("domain_router_margin", "float", 0.08,
              desc="四域路由 margin：低于该差值回退机械分"),
    FieldSpec("weighted_scheduling_enabled", "bool", False,
              desc="加权调度（Phase 1；默认关，先 shadow 观测派发序）"),
    FieldSpec("weighted_scheduling_shadow", "bool", True,
              desc="加权调度 shadow：只记录建议派发序，不改变实际派发"),
    FieldSpec("tool_concurrency_soft", "int", 0,
              desc="分级放行软阈值（0=自动 64=8×8 目标——缓速起点）"),
    FieldSpec("tool_concurrency_hard", "int", 0,
              desc="分级放行硬阈值（0=自动 100=10×10 硬限——阻止起点）"),
    FieldSpec("tool_throttle_delay_ms", "int", 25,
              desc="缓速档每次获取前的节流延迟（毫秒）"),
    FieldSpec("tool_search_enabled", "bool", True,
              desc="ToolSearch 延迟加载（E3-3）：MCP 工具超阈值时不进提示词工具表——模型经 tool_search 检索调用"),
    FieldSpec("tool_search_threshold", "int", 20,
              desc="延迟阈值：MCP 工具数超过该值才启用延迟（默认 20）"),
    FieldSpec("mcp_always_load", "tuple", (),
              desc="永不延迟的 MCP server 名清单（豁免——始终直接披露）"),
    FieldSpec("cleanup_enabled", "bool", True,
              desc="运行时产物清理（E3-5/CU10）：sessions/reports 双上限、最旧先删；只清 .wuxing 内部，绝不触碰用户交付物"),
    FieldSpec("cleanup_interval_s", "int", 3600,
              desc="清理节流间隔（秒）：任务收口后至多每该间隔执行一次"),
    FieldSpec("cleanup_sessions_max", "int", 300,
              desc="会话档案（.wuxing/sessions）文件数上限（超限最旧先删）"),
    FieldSpec("cleanup_reports_max", "int", 300,
              desc="报告归档（.wuxing/reports）文件数上限（超限最旧先删）"),
    FieldSpec("web_fetch_enabled", "bool", False,
              desc="WebFetch 工具（E2-5）：默认关；启用即引擎级网络授权（与容器 network 相互独立——网络默断场景建议保持关闭）"),
    FieldSpec("web_fetch_domains_allow", "list", [], item_type="str",
              desc="web_fetch 域名白名单（非空=仅允许这些域名/子域；空=不额外限制）"),
    FieldSpec("web_fetch_domains_deny", "list", [], item_type="str",
              desc="web_fetch 域名黑名单（deny 优先；私网/回环/链路本地始终硬拒）"),
    FieldSpec("browser_enabled", "bool", False,
              desc="内置浏览器（O2-2）：默认关；启用即授权浏览器工具面（回环走动态授权：占用探测→确认门→条目；非安全边界）"),
    FieldSpec("browser_domains_allow", "list", [], item_type="str",
              desc="内置浏览器公网域名白名单（非空=仅允许这些域名/子域；回环不适用——动态授权）"),
    FieldSpec("browser_domains_deny", "list", [], item_type="str",
              desc="内置浏览器域名黑名单（deny 优先；私网/链路本地始终硬拒）"),
    FieldSpec("shell_allow_hosts", "list", [], item_type="str",
              desc="壳服务远程 Host 白名单（额外主机名/IP——环回默认始终允许；serve 启动时读取）"),
    FieldSpec("shell_allow_origins", "list", [], item_type="str",
              desc="壳服务远程 Origin 白名单（完整 origin，如 https://wuxing.example.com）"),
    FieldSpec("browser_evaluate_enabled", "bool", False,
              desc="browser_evaluate 显式档（O2-2 P3）：默认关；需与 browser_enabled 双开才注册（脚本执行面——SEC 复核见设计 §11.1）"),
    FieldSpec("browser_identity_mode", "str", "memory",
              desc="浏览器身份档（O2-2 §11.5-①）：memory=按工作区内存态（退出即清——默认）/ persist=按工作区持久（跨重启；设置「数据与维护→浏览器身份」）/ storage-state=登录态档（§11.5-③ Playwright 格式文件只读注入）"),
    FieldSpec("browser_lan_allow", "list", [], item_type="str",
              desc="内置浏览器 LAN 白名单（CIDR；仅 RFC1918/ULA 子网可入；默认空=私网硬拒；首访逐地址确认——§11.5-③）"),
    FieldSpec("browser_storage_state_path", "str", "",
              desc="storage-state 登录态档文件路径（Playwright 格式 JSON；只读；值不入日志/模型；≤2MB——§11.5-③）"),
    FieldSpec("code_mode_enabled", "bool", False,
              desc="A4 Code Mode（脚本执行通道）开关（默认关；脚本内调用受白名单+守卫链约束）"),
    FieldSpec("code_mode_timeout_s", "float", 120.0,
              desc="run_script 子进程超时（秒；超时杀进程树）"),
    FieldSpec("code_mode_max_calls", "int", 64,
              desc="单次脚本内工具调用上限（超限 loud 拒绝）"),
    FieldSpec("code_mode_output_max_chars", "int", 20000,
              desc="脚本 stdout 回传上限（超限截断+全文落盘 .wuxing/code/）"),
    FieldSpec("code_mode_tools", "tuple",
              ("read_file", "grep", "glob", "read_dependency",
               "write_file", "write_artifact", "bash"),
              desc="脚本内可调用工具子集（再与单元白名单取交集；run_script/ask_user/delegate 恒禁）"),
    FieldSpec("use_real_shape", "bool", True,
              desc="真实形状化（默认开）：用【默认模型】拆分任务 DAG（与域级路由无关）；无凭据自动降级 mock 并在报告提示，可在设置关闭"),
    FieldSpec("llm", "str", "mock", enum=VALID_PROVIDER_TYPES,
             desc="模型规格：供应商:模型名（示例 deepseek:deepseek-v4-flash）"),
    FieldSpec("providers", "dict", {},
              desc="供应商注册表：id → {type, base_url?, credential_ref?, "
                   "display_name?, models?[{{id, display_name?, context_window?, "
                   "max_tokens?, temperature?, reasoning_effort?}}]}"),
    FieldSpec("router", "dict", {}, desc="域级模型路由（域 → 模型规格；未指定的域用 _default）"),
    FieldSpec("default_tools", "tuple", ("write_artifact", "read_dependency",
                                          "read_file", "write_file", "bash", "grep", "glob",
                                          "session_search", "load_skill"),
              desc="全局工具白名单（引擎级工具不受过滤）"),
    FieldSpec("llm_max_retries", "int", 4, desc="请求失败时的重试上限（供应商级）"),
    FieldSpec("llm_timeout", "float", 180.0, desc="单次请求超时（秒）——思考型模型长调用需适当放宽"),
    FieldSpec("brain_enabled", "bool", False, desc="智脑（默认关——验证收益后启用）"),
    FieldSpec("brain_max_cases", "int", 500),
    FieldSpec("cache_similar_threshold", "float", 0.75,
              desc="R3 语义缓存相似阈值（0=关闭；0.75 微漂移命中/真变体不误判）"),
    FieldSpec("fsc_enabled", "bool", True,
              desc="FSC 碎片会话延续（跨轮工作流键匹配复用——默认开，可自主关闭）"),
    FieldSpec("skill_evolution_enabled", "bool", True,
              desc="技能自进化（高效任务自评审→沉淀 SKILL.md——默认开）"),
    FieldSpec("skill_load_max_chars", "int", 12000,
              desc="load_skill 默认字符预算（P2-A A6；超限截断并提示 offset/limit）"),
    FieldSpec("skill_index_max_chars", "int", 8000,
              desc="技能索引总字符预算（P2-A A7；超限只列 top-N 并提示 search_skills）"),
    FieldSpec("progress_heartbeat_enabled", "bool", True,
              desc="进度心跳（模型自报进度→progress 事件——无固定定时器）"),
    FieldSpec("mode_default", "str", "minimal-standard",
              enum=("minimal-pure", "minimal-standard", "theroad"),
              desc="双模式默认（会话创建时固定；仅空白可切——缓存前缀纪律；旧值 wayfinder 兼容读）"),
    FieldSpec("execution_backend", "str", "python",
              enum=("python", "rust"),
              desc="执行后端（Phase 0 骨架：python 默认；rust 预留——未实现时 fail-visible）"),
    FieldSpec("mode_picker_enabled", "bool", True,
              desc="输入区模式选择器显隐（关闭后新会话一律用默认模式）"),
    FieldSpec("assembly_preset", "str", "standard",
              desc="装配预设名（E2-4 组合树；会话 sidecar 可覆盖；见 wuxing.presets）"),
    FieldSpec("minimal_pure_tools", "tuple",
              ("bash", "read_file", "write_file", "write_artifact", "read_dependency"),
              desc="极简·纯净核心工具集（与域白名单取交集）"),
    FieldSpec("minimal_pure_auto_confirm", "bool", True,
              desc="极简·纯净不打断（auto_confirm；danger_guard 拦截保留）"),
    FieldSpec("ui_theme", "str", "ink", enum=("ink", "plain"),
              desc="界面主题：ink=水墨（默认）/ plain=纯白；壳读取后切换素材与品牌墨迹"),
    FieldSpec("fsc_retention_rounds", "int", 0,
              desc="FSC 会话年龄上限（0=不按年龄淘汰；取消硬上限——2026-11-15 用户裁决）"),
    FieldSpec("fsc_round_scope", "bool", False,
              desc="FSC-L1 同轮 scope（默认 off；主 transcript 就绪后开）"),
    FieldSpec("fsc_stale_rounds", "int", 4,
              desc="超过该轮龄标记 stale（注入陈旧提示；不硬淘汰）"),
    FieldSpec("fsc_max_session_chars", "int", 65536,
              desc="FSC 单会话字符上限（超限不再复用）"),
    FieldSpec("fsc_max_reuse", "int", 3, desc="FSC 单会话复用次数上限"),
    FieldSpec("fsc_total_char_budget", "int", 262144, desc="FSC 池总字符预算"),
    FieldSpec("fsc_connected_enabled", "bool", False,
              desc="FSC-L2 跨键只读连通层（默认关；先 shadow/A-B）"),
    FieldSpec("fsc_connected_max_sources", "int", 2,
              desc="单单元 L2 digest 最多来源数"),
    FieldSpec("fsc_connected_digest_chars", "int", 4000,
              desc="单单元 L2 digest 字符上限"),
    FieldSpec("fsc_connected_closure_enabled", "bool", False,
              desc="FSC-L2 读取 closure 节点（默认 off；digest-only，需显式开启）"),
    FieldSpec("fsc_connected_min_score", "float", 0.60,
              desc="L2 digest 最低相似分"),
    FieldSpec("fsc_connected_prefix_score", "float", 0.85,
              desc="L2 prefix 最低相似分（仅同域/无 L1）"),
    FieldSpec("fsc_connected_cross_domain_digest", "bool", True,
              desc="允许跨域 digest（prefix 始终仅同域）"),
    FieldSpec("fsc_connected_locked_digest", "bool", True,
              desc="L1 锁定源只读 digest（不取走；prefix 始终禁用）"),
    FieldSpec("fsc_connected_scope", "str", "conversation",
              desc="L2 scope（conversation=默认隔离；workspace=显式跨会话只读）"),
    FieldSpec("reply_cache_scope", "str", "conversation",
              desc="ReplyCache scope（conversation=默认；workspace=显式共享）"),
    FieldSpec("provider_cache_scope", "str", "conversation",
              desc="Provider 缓存键 scope（conversation=默认；workspace=仅性能共享）"),
    FieldSpec("arbiter_enabled", "bool", False,
              desc="Jev 切割仲裁总开关（默认关；无 key 不启用）"),
    FieldSpec("arbiter_provider", "str", "typesafe",
              desc="仲裁 provider（当前仅 typesafe）"),
    FieldSpec("arbiter_base_url", "str", "https://api.typesafe.ai/v1"),
    FieldSpec("arbiter_model", "str", "jev-1.14.0",
              desc="固定版本 ID，不用 alias（阈值按版本标定）"),
    FieldSpec("arbiter_api_key_env", "str", "TYPESAFE_API_KEY",
              desc="API key 环境变量名（不落 config/日志）"),
    FieldSpec("arbiter_timeout_ms", "int", 3000),
    FieldSpec("arbiter_max_calls_per_task", "int", 2),
    FieldSpec("arbiter_max_input_tokens_per_task", "int", 60000),
    FieldSpec("arbiter_shadow", "bool", True,
              desc="影子模式：只记录决策，不应用"),
    FieldSpec("arbiter_choice_points", "tuple", ("segment",),
              desc="允许的裁决点（当前仅 segment）"),
    FieldSpec("arbiter_merge_high", "float", 0.7,
              desc="p>=high 判定合并"),
    FieldSpec("arbiter_merge_low", "float", 0.3,
              desc="p<=low 判定保持边界"),
    FieldSpec("arbiter_journal", "bool", True,
              desc="决策日志（可重放；必须）"),
    FieldSpec("fsc_fallback_digest", "bool", True,
              desc="低匹配回退：上一轮全部碎片上下文压缩 → 本轮前缀注入"),
    FieldSpec("fsc_digest_max_chars", "int", 7000,
              desc="跨轮碎片摘要字符上限（低匹配回退；2026-09-23 放宽 2000→7000）"),
    FieldSpec("conversation_max_chars", "int", 10000,
              desc="会话历史段字符上限（B 模式；2026-09-23 放宽 4000→10000）"),
    FieldSpec("task_reply_enabled", "bool", True,
              desc="pi 式总体回复（默认开）：终端任务后由模型生成一条面向用户的总体回复消息"),
    FieldSpec("task_reply_max_chars", "int", 800,
              desc="总体回复字符上限（超出截断）"),
    FieldSpec("context_budget_tokens", "int", 0,
              desc="上下文窗口预算（估算 token；0=关闭；会话级可覆盖）"),
    FieldSpec("session_transcript_enabled", "bool", True,
              desc="会话级主 transcript（Q8=B：新机制默认开；逐轮冻结 + 两级压缩）"),
    FieldSpec("context_pipeline_enabled", "bool", False,
              desc="T1 路径 ContextPipeline 固定层装配（默认 off；旧/新等价后才评估开启）"),
    FieldSpec("context_pipeline_budget_tokens", "int", 0,
              desc="ContextPipeline 固定层总预算（估算 token；0=不限；仅 T1 路径生效）"),
    FieldSpec("context_pipeline_layer_caps", "dict", {},
              desc="ContextPipeline 按层 token cap（层名 → 估算 token；空=不限；仅 T1 路径）"),
    FieldSpec("closure_enabled", "bool", False,
              desc="任务收口双写（旁路 closure JSON + T1 叙述；默认 off）"),
    FieldSpec("session_transcript_summary_reply_chars", "int", 240,
              desc="T1 单元摘要结论字符上限（速度批次；默认 240）"),
    FieldSpec("session_transcript_tool_refs", "int", 3,
              desc="T1 单元摘要工具引用条数上限（默认 3）"),
    FieldSpec("session_transcript_max_chars", "int", 0,
              desc="T1 投影字符上限（0=完整历史；>0 仅调试用尾部截断，不作为压缩机制）"),
    FieldSpec("t1_unit_header_policy", "str", "non_ok",
              desc="T1 unit header 策略（non_ok=仅失败/verify；all=全部；off=不给；默认 non_ok）"),
    FieldSpec("t1_raw_labels", "bool", True,
              desc="T1 raw 消息轻量标签（[上轮助手]/[工具结果]；默认开）"),
    FieldSpec("fsc_l1_supplement_policy", "str", "folded_related",
              desc="L1 补充策略（folded_related=祖先+同域；folded_ancestors；folded_all；off）"),
    FieldSpec("fsc_supplement_max_chars", "int", 8000,
              desc="L1/L2 补充块总预算（字符；单条 4000）"),
    FieldSpec("fsc_l1_scoring_enabled", "bool", False,
              desc="L1 折叠补充相关性打分（默认关；关=按 seq 最旧优先）"),
    FieldSpec("fsc_l1_supplement_single_chars", "int", 2000,
              desc="L1 单条补充字符上限（打分档）"),
    FieldSpec("fsc_l1_supplement_budget_ratio", "float", 0.30,
              desc="L1 补充总量 = min(max_chars, ratio×折叠字符；折叠<2000 不套比例)"),
    FieldSpec("fsc_l1_min_score", "float", 0.45, desc="L1 最低注入分"),
    FieldSpec("fsc_l1_dup_jaccard", "float", 0.60,
              desc="与 checkpoint 摘要的 5-shingle 去重阈值"),
    FieldSpec("fsc_l1_recency_tau", "int", 10, desc="时效半衰尺度（轮）"),
    FieldSpec("fsc_l1_scoring_weights", "dict", {},
              desc="覆盖打分权重（键同 relevance.DEFAULT_WEIGHTS）"),
    FieldSpec("relevance_idf_enabled", "bool", True,
              desc="词法信号使用局部 IDF 加权"),
    FieldSpec("shared_scoring_enabled", "bool", True,
              desc="SharedContext 打分选择（默认开；关=插入序头截断）"),
    FieldSpec("shared_max_chars", "int", 2048,
              desc="共享经验段预算（字符；打分档过小会挤掉 pinned）"),
    FieldSpec("artifact_index_scoring_enabled", "bool", True,
              desc="artifact_index 打分排序（默认开；关=最新优先）"),
    FieldSpec("session_transcript_checkpoint_enabled", "bool", True,
              desc="T1 单检查点折叠（默认开；随 T1 off 不生效）"),
    FieldSpec("session_transcript_checkpoint_chars", "int", 60000,
              desc="T1 checkpoint 字符阈值（legacy char 模式；生产由 token/窗口驱动，见 A5）"),
    FieldSpec("session_transcript_checkpoint_keep_chars", "int", 20000,
              desc="T1 checkpoint 保留最近字符数（legacy char 模式；生产 keep≈20k tokens）"),
    FieldSpec("t1_round_compress_threshold_tokens", "int", 50000,
              desc="T1 当前轮局部压缩阈值（token；常开无开关；数值可调且 >0）"),
    FieldSpec("t1_global_compress_ratio", "float", 0.70,
              desc="T1 全局 T2 压缩阈值：单次调用总上下文/模型窗口 ≥ 该比例"),
    FieldSpec("t1_compress_keep_tokens", "int", 16384,
              desc="T1 压缩保留最近 token 数（当前轮/T2 全局共用）"),
    FieldSpec("completion_gate_enabled", "bool", True,
              desc="完成真实性门（默认开）：execute 任务自动补终态目标验收，"
                   "目标产物缺失/自述失败不得 done"),
    FieldSpec("external_artifact_tracking_enabled", "bool", True,
              desc="bash/run_tests/code_mode 产出的新文件登记 manifest（默认开）"),
    FieldSpec("workspace_hygiene_enabled", "bool", True,
              desc="工作区卫生扫描（默认开，只报告：%VAR% 字面路径/系统缓存拷贝/大二进制垃圾）"),
    FieldSpec("workspace_hygiene_block", "bool", False,
              desc="工作区卫生命中时开跑前阻断（默认 off；用户裁决后才开）"),
    FieldSpec("verify_acceptance_enabled", "bool", False,
              desc="verify 机械验收门槛（产物存在 + 可选测试运行；默认 off）"),
    FieldSpec("verify_acceptance_stop_rounds", "int", 2,
              desc="verify 连续无新证据轮数达到即早停（unproven；默认 2）"),
    FieldSpec("precheck_gate_enabled", "bool", True,
              desc="前置 verify 失败时阻断下游执行（G3；关闭则回到执行后验收）"),
    FieldSpec("transcript_enabled", "bool", True,
              desc="持续 transcript 写入（默认开——2026-11-11 用户裁决；与 projection 默认开配套）"),
    FieldSpec("transcript_shadow", "bool", False,
              desc="影子投影观测（默认关；只写 projection_shadow trace，不改变消息）"),
    FieldSpec("transcript_llm_summary_enabled", "bool", True,
              desc="LLM 摘要应用档（默认开）：超预算时用 LLM 摘要替换机械摘要进入投影；失败/空响应自动机械兜底；可回滚 false"),
    FieldSpec("unit_summary_enabled", "bool", True,
              desc="阶段思维摘要（默认开）：单元结束时用 LLM 概括该阶段思考，供壳折叠卡头；失败回退机械摘要"),
    FieldSpec("transcript_llm_summary_shadow", "bool", False,
              desc="LLM 摘要影子观测（4B-3，默认关）：超预算时生成 LLM 摘要并写 trace，不替换输入/不写 summary 条目"),
    FieldSpec("projection_enabled", "bool", True,
              desc="projection 真实装配（默认开；T1 off 路径沿用旧行为；T1 on 需 projection_injection_enabled=True 才注入）"),
    FieldSpec("projection_injection_enabled", "bool", False,
              desc="T1 路径 projection 真实注入（默认关；仅实验/测试显式开启；T1 off 仍由 projection_enabled 控制）"),
    FieldSpec("projection_shadow", "bool", False,
              desc="projection 影子对比（默认关；记录 old vs projected token/层/prefix_fp，不改变消息）"),
    FieldSpec("prefix_store_enabled", "bool", False,
              desc="PrefixSnapshot/PrefixGate 存储（预留；批次 2 接线）"),
    FieldSpec("plan_memo_enabled", "bool", False,
              desc="A0 计划记忆（同 task fingerprint 复用计划；默认关）"),
    FieldSpec("plan_barrier_enabled", "bool", False,
              desc="plan→execute 依赖边（默认关；开启后 execute 依赖 F-plan0）"),
    FieldSpec("auto_trim_enabled", "bool", True,
              desc="自动机械裁剪（默认开）：接近窗口（window − reserve）触发既有确定性裁剪链；关闭 = 现状"),
    FieldSpec("auto_trim_reserve_tokens", "int", 16384,
              desc="自动裁剪触发预留（token）：触发线含 window − reserve 头寸；滞回至 max(window−2×reserve, window/2)"),
    FieldSpec("auto_trim_trigger_ratio", "float", 0.8,
              desc="触发比例上限（DSH 对齐）：触发线 ≤ ratio×window；非法值（不在 (0,1]）→ 自动链禁用"),
    FieldSpec("auto_trim_output_reserve_tokens", "int", 8192,
              desc="输出预留 O（token）：触发线 = min(ratio×window, window−reserve−O) 的输出头寸防护"),
    FieldSpec("auto_compact_llm_enabled", "bool", False,
              desc="LLM 摘要压缩（默认关）：接近窗口时保留最近 keep_recent，旧轮生成持久化摘要（失败降级机械链）"),
    FieldSpec("auto_compact_keep_recent_tokens", "int", 20000,
              desc="LLM 摘要压缩保留最近 token（pi keepRecent 同值）"),
    FieldSpec("context_golden_pct", "float", 0.2,
              desc="黄金期档位阈值（窗口占比 ≤ 该值为黄金期；0<golden<managed≤1）"),
    FieldSpec("context_managed_pct", "float", 0.5,
              desc="严管档位阈值（窗口占比 > 该值为严管——建议开新会话；0<golden<managed≤1）"),
    FieldSpec("design_question_soft_cap", "int", 3,
              desc="循迹设计会话每轮问题软上限（提示词约束——引擎不硬限）"),
    FieldSpec("design_round_cap", "int", 6,
              desc="循迹设计会话总轮数软上限（提示词/壳级约束——引擎不硬限）"),
    FieldSpec("model_context_windows", "dict",
              {"deepseek-flash": 1000000, "deepseek-v4-pro": 1000000},
              desc="模型→上下文窗口表（API 不返回——实测；配置可覆盖）"),
    FieldSpec("default_context_window", "int", 200000, desc="未知模型窗口兜底"),
    FieldSpec("fsc_audit_ratio", "float", 0.6, desc="会话 60% 严格审查阈值（方案 A）"),
    FieldSpec("fsc_switch_ratio", "float", 0.8, desc="会话 80% 切换新会话阈值"),
    FieldSpec("confirm_auto", "bool", False,
              desc="人工介入：False=默认人工确认（interrupt on），True=全自动（CI/headless）"),
    FieldSpec("resources", "dict", {},
              desc="外部资源声明 {name: {type: file|dir|url, path, optional}}——配置生态面"),
    FieldSpec("context_max_chars", "int", 8192,
              desc="工具结果压缩阈值（字符——头尾保留+中间摘要；压缩点不破前缀）"),
    FieldSpec("context_tool_limits", "dict",
              {"read_file": 32768, "read_dependency": 32768, "bash": 16384},
              desc="按工具来源的压缩上限（字符）——未列出工具用 context_max_chars"),
    FieldSpec("sandbox_enabled", "bool", True,
              desc="原生沙箱（R3-2）：工作目录限定于工作区 + 敏感环境变量剥离；"
                   "网络允许；完整性 partial（原生强制能力有限）"),
    FieldSpec("sandbox_mode", "str", "native", enum=("native", "container"),
              desc="沙箱档位（BOX-2）：native=内置（默认）/ container=外置容器"
                   "（需命令模板；失败可见不回退）"),
    FieldSpec("sandbox_container_template", "str", "",
              desc="外置容器命令模板：须含 {workdir} 与 {cmd}/{cmd_b64}（推荐 {cmd_b64}）；"
                   "示例 docker run --rm -i -v {workdir}:/ws -w /ws <image> sh -c {cmd_b64}"),
    FieldSpec("bash_shell_path", "str", "",
              desc="bash 工具 shell 选择：空=自动（Windows git-bash / macOS zsh / Linux bash→sh）；"
                   "关键字 git-bash·wsl·powershell·pwsh·cmd·zsh·bash·sh；或绝对路径自定义"
                   "（kind 按文件名推断；解析失败 loud）"),
    FieldSpec("bash_timeout_s", "float", 120.0,
              desc="bash 工具默认超时（秒；调用方 timeout 参数覆盖，clamp 1..600）"),
    FieldSpec("permission_profile", "str", "workspace-write",
              enum=("read-only", "workspace-write", "full-access"),
              desc="权限剖面（SEC3）：read-only=只读工具集；workspace-write=写入限工作区（默认）；"
                   "full-access=放行工作区外写入（危险命令黑名单与内部数据面保护仍生效）"),
    FieldSpec("content_trust_sanitize", "bool", True,
              desc="不可信内容净化（SEC1）：中和伪边界/隐形字符/高置信注入短语；关闭=仅信封"),
    FieldSpec("mcp_servers", "list", [], item_type="mcp",
              desc="MCP 服务列表：名称 + 启动命令 + 参数 + 权限声明；未声明权限的工具默认拦截"),
    FieldSpec("mcp_project_enabled", "bool", False,
              desc="项目级 MCP 信任开关（仅用户级 ~/.wuxing/config.jsonc 或 env "
                   "WUXING_MCP_PROJECT_ENABLED 生效；工作区设置被忽略）——开启后才加载 "
                   "<ws>/.agents/mcp.json（P2 统一便携根）"),
    FieldSpec("extension_enabled", "bool", True,
              desc="E0-A 扩展机制（默认开）：加载 ~/.wuxing/extensions 与 <工作区>/.wuxing/extensions 的"
                   "自定义工具与事件钩子；扩展=进程内完全信任代码，置 false 整体关闭"),
    FieldSpec("extension_dirs", "list", [], item_type="str",
              desc="附加扩展目录（相对路径按工作区解析；工具经 domains 声明并入域白名单，"
                   "不受 default_tools 粗筛）"),
    FieldSpec("tool_retrieval_threshold", "int", 14,
              desc="工具检索阈值：工具数超过才启用 top-k（0=关闭——小工具集零折腾；"
                   "2026-10-03 Wave-1 工具面扩张后 10→14）"),
    FieldSpec("tool_retrieval_top_k", "int", 8, desc="工具检索 top-k 选择数"),
    FieldSpec("task_context_max_chars", "int", 400,
              desc="任务背景投影阈值（确定性截断——碎片聚焦；0=关闭投影）"),
]

_SPEC_MAP = {s.name: s for s in FIELD_SPECS}


def _check_providers(value, errors: list):
    """providers 注册表条目校验（R3-1）：id/type/base_url/credential_ref/models。

    条目内未知字段不报错——部署侧字段（如 headers）原样保留（DSH 字段保留语义）。
    """
    if not isinstance(value, dict):
        errors.append("providers: 期望 dict")
        return
    for pid, entry in value.items():
        prefix = f"providers.{pid}"
        if not isinstance(pid, str) or not PROVIDER_ID_RE.match(pid):
            errors.append(f"{prefix}: 非法供应商 id（需 [A-Za-z0-9_-]{{1,32}}）")
        if not isinstance(entry, dict):
            errors.append(f"{prefix}: 期望对象（{{type, base_url?, ...}}）")
            continue
        ptype = entry.get("type")
        if ptype not in PROVIDER_TYPES:
            errors.append(f"{prefix}.type: 非法类型 {ptype!r}（允许 {PROVIDER_TYPES}）")
        base_url = entry.get("base_url")
        if base_url is not None and not (isinstance(base_url, str)
                                        and re.match(r"^https?://", base_url)):
            errors.append(f"{prefix}.base_url: 需 http(s) URL")
        ref = entry.get("credential_ref")
        if ref is not None and not (isinstance(ref, str)
                                    and (ref == "" or _CREDENTIAL_REF_RE.match(ref))):
            errors.append(f"{prefix}.credential_ref: 需环境变量名（或空串=原生认证链）")
        refs = entry.get("credential_refs")
        if refs is not None:
            if not isinstance(refs, list):
                errors.append(f"{prefix}.credential_refs: 需环境变量名数组")
            else:
                for i, item in enumerate(refs):
                    if not (isinstance(item, str) and item
                            and _CREDENTIAL_REF_RE.match(item)):
                        errors.append(
                            f"{prefix}.credential_refs[{i}]: 需环境变量名")
                if len({str(x) for x in refs}) != len(refs):
                    errors.append(f"{prefix}.credential_refs: 不得重复")
                if (isinstance(ref, str) and ref
                        and ref not in refs):
                    errors.append(
                        f"{prefix}.credential_ref: 必须在 credential_refs 内")
        tmo = entry.get("timeout")
        if tmo is not None and (isinstance(tmo, bool)
                                or not isinstance(tmo, (int, float))
                                or float(tmo) <= 0):
            errors.append(f"{prefix}.timeout: 需正数（秒；可选覆盖全局 llm_timeout）")
        name = entry.get("display_name")
        if name is not None and not isinstance(name, str):
            errors.append(f"{prefix}.display_name: 期望字符串")
        models = entry.get("models")
        if models is None:
            continue
        if not isinstance(models, list):
            errors.append(f"{prefix}.models: 期望数组")
            continue
        for i, m in enumerate(models):
            if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"]:
                errors.append(f"{prefix}.models[{i}].id: 必填非空字符串")
                continue
            if m.get("display_name") is not None and not isinstance(m.get("display_name"), str):
                errors.append(f"{prefix}.models[{i}].display_name: 期望字符串")
            for cap in ("context_window", "max_tokens"):
                v = m.get(cap)
                if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
                    errors.append(f"{prefix}.models[{i}].{cap}: 需非负整数")
            temp = m.get("temperature")
            if temp is not None and (isinstance(temp, bool)
                                     or not isinstance(temp, (int, float))
                                     or float(temp) < 0 or float(temp) > 2):
                errors.append(f"{prefix}.models[{i}].temperature: 需 0–2")
            effort = m.get("reasoning_effort")
            allowed = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
            if effort is not None and effort not in allowed:
                errors.append(
                    f"{prefix}.models[{i}].reasoning_effort: 需 {allowed}")


def _check_value(spec: FieldSpec, value, errors: list, prefix: str):
    name = f"{prefix}{spec.name}"
    # 类型检查
    if spec.type == "int" and not isinstance(value, int):
        errors.append(f"{name}: 期望 int，实际 {type(value).__name__}")
    elif spec.type == "float" and not isinstance(value, (int, float)):
        errors.append(f"{name}: 期望 float，实际 {type(value).__name__}")
    elif spec.type == "bool" and not isinstance(value, bool):
        errors.append(f"{name}: 期望 bool，实际 {type(value).__name__}")
    elif spec.type == "str" and not isinstance(value, str):
        errors.append(f"{name}: 期望 str，实际 {type(value).__name__}")
    elif spec.type == "dict" and not isinstance(value, dict):
        errors.append(f"{name}: 期望 dict，实际 {type(value).__name__}")
    elif spec.type == "tuple" and not isinstance(value, (tuple, list)):
        errors.append(f"{name}: 期望 list/tuple，实际 {type(value).__name__}")
    elif spec.type == "list" and not isinstance(value, list):
        errors.append(f"{name}: 期望 list，实际 {type(value).__name__}")
    elif spec.type == "list" and spec.item_type == "mcp":
        # L2-1 + R3-2/M1：MCP 条目校验（serverName 契约 / command|url / 唯一性——早报）
        seen_names = []
        for i, item in enumerate(value):
            if not isinstance(item, dict):
                errors.append(f"{name}[{i}]: 期望对象（{{name, command|url, ...}}）")
                continue
            sname = item.get("name")
            if not isinstance(sname, str) or sname.startswith("_"):
                errors.append(f"{name}[{i}].name: 必填非空字符串")
            elif not _MCP_SERVER_NAME_RE.match(sname):
                errors.append(
                    f"{name}[{i}].name: 需 [A-Za-z0-9_-]{{1,32}}（MCP 服务器名）")
            else:
                seen_names.append(sname)
            command = item.get("command")
            url = item.get("url")
            has_cmd = isinstance(command, str) and bool(command)
            has_url = isinstance(url, str) and url.startswith(("http://", "https://"))
            if not has_cmd and not has_url:
                errors.append(
                    f"{name}[{i}].command: 需 command（stdio）或 url（streamable-http）")
            transport = item.get("transport")
            if transport is not None and transport not in ("stdio", "streamable-http"):
                errors.append(f"{name}[{i}].transport: 需 stdio|streamable-http")
            env = item.get("env")
            if env is not None and (not isinstance(env, dict) or not all(
                    isinstance(k2, str) and k2 and isinstance(v2, str) and v2
                    for k2, v2 in env.items())):
                errors.append(f"{name}[{i}].env: 期望 {{变量名: 环境变量名}}（非空字符串对）")
        dups = sorted({n for n in seen_names if seen_names.count(n) > 1})
        if dups:
            errors.append(f"{name}: 服务器名重复：{dups}（需作用域内唯一）")
    elif spec.type == "list" and spec.item_type == "str":
        # E0-A：字符串列表（如 extension_dirs）——非空字符串项
        for i, item in enumerate(value):
            if not isinstance(item, str) or not item.strip():
                errors.append(f"{name}[{i}]: 期望非空字符串（路径）")
    # 枚举检查（R5-1：provider/model 引用形式跳过——存在性由引擎构造期解析报错）
    if spec.enum and isinstance(value, str) and "/" not in value:
        # llm 字段支持 "type:model" 引用形式 → 只检 type 部分（R5-1）；
        # 其余枚举字段（session_mode/ui_theme/sandbox_mode/permission_profile）
        # 严格相等——"full-access:junk" 不得借 split 通过（C5/E0-4/P3-5）
        if spec.name == "llm" and ":" in value:
            checked = value.split(":", 1)[0]
            if checked not in spec.enum:
                errors.append(
                    f"{name}: 非法 provider 类型 '{checked}'（允许 {spec.enum}）")
        elif value not in spec.enum:
            errors.append(f"{name}: 非法取值 '{value}'（允许 {spec.enum}）")


def validate_config(data: dict) -> list:
    """返回错误列表（空 = 合法）。未知字段记为警告级错误（防拼写错）。

    $schema 白名单：JSON Schema 注释字段（IDE 补全引用）——config.example.jsonc 自带字段。
    """
    errors = []
    for key, value in data.items():
        if key == "$schema":
            continue  # IDE 注释字段，非引擎配置
        if key == "router" and isinstance(value, dict):
            # router 嵌套：域值必须是合法 spec（provider/model 引用跳过类型检查）
            if not isinstance(value, dict):
                errors.append("router: 期望 dict")
                continue
            for domain, spec in value.items():
                if isinstance(spec, str):
                    if "/" in spec:
                        continue
                    ptype = spec.split(":", 1)[0] if ":" in spec else spec
                    if ptype not in VALID_PROVIDER_TYPES:
                        errors.append(f"router.{domain}: 非法 provider 类型 '{ptype}'")
                elif isinstance(spec, dict) and "provider" in spec:
                    if not isinstance(spec.get("provider"), str) or not spec["provider"]:
                        errors.append(
                            f"router.{domain}.provider: 需为非空字符串（供应商 id）")
            continue
        if key == "providers":
            _check_providers(value, errors)
            continue
        if key == "mode_default" and value == "wayfinder":
            continue  # 旧值兼容读（批 1 更名：wayfinder → theroad；写侧新值）
        if key in _SPEC_MAP:
            _check_value(_SPEC_MAP[key], value, errors, "")
        else:
            errors.append(f"未知字段: {key}")
    # 交叉校验（批 2）：黄金期阈值对（0 < golden < managed ≤ 1）
    g = data.get("context_golden_pct")
    m = data.get("context_managed_pct")
    if isinstance(g, (int, float)) and isinstance(m, (int, float)) \
            and not isinstance(g, bool) and not isinstance(m, bool) \
            and not (0 < g < m <= 1):
        errors.append(
            "context_golden_pct/context_managed_pct: 需满足 "
            f"0 < 黄金 < 严管 ≤ 1（当前 {g}/{m}）")
    # 交叉校验（真测裁决 W2）：安全上限 ≥ 基线
    for hard_key, base_key in (("max_loop_rounds_hard", "max_loop_rounds"),
                               ("max_unit_budget_hard", "max_unit_budget")):
        hard = data.get(hard_key)
        base = data.get(base_key)
        if isinstance(hard, int) and not isinstance(hard, bool) \
                and isinstance(base, int) and not isinstance(base, bool) \
                and hard < base:
            errors.append(f"{hard_key} 不能小于 {base_key}"
                          f"（{hard} < {base}）")
    # 交叉校验（真测裁决 W4.3）：尝试上限 ≥ 1
    _fma = data.get("fragment_max_attempts")
    if isinstance(_fma, int) and not isinstance(_fma, bool) and _fma < 1:
        errors.append(f"fragment_max_attempts 必须 ≥ 1（当前 {_fma}）")
    # S1-A：自动恢复参数非负（0=关闭重试 / 无需等待）
    _prm = data.get("provider_retry_max")
    if isinstance(_prm, int) and not isinstance(_prm, bool) and _prm < 0:
        errors.append(f"provider_retry_max 必须 ≥ 0（当前 {_prm}）")
    _prb = data.get("provider_retry_backoff_s")
    if isinstance(_prb, (int, float)) and not isinstance(_prb, bool) \
            and float(_prb) < 0:
        errors.append(f"provider_retry_backoff_s 必须 ≥ 0（当前 {_prb}）")
    # G7：自动压缩预留/保留区非负；比例上限合法（E2-2 修订）
    for _key in ("auto_trim_reserve_tokens", "auto_compact_keep_recent_tokens",
                 "auto_trim_output_reserve_tokens"):
        _v = data.get(_key)
        if isinstance(_v, int) and not isinstance(_v, bool) and _v < 0:
            errors.append(f"{_key} 必须 ≥ 0（当前 {_v}）")
    _tr = data.get("auto_trim_trigger_ratio")
    if isinstance(_tr, (int, float)) and not isinstance(_tr, bool) \
            and not (0 < float(_tr) <= 1):
        errors.append(f"auto_trim_trigger_ratio 必须 (0, 1]（当前 {_tr}）")
    # 交叉校验（BOX-2）：container 档必须提供合法模板（loud——不静默回退）
    if data.get("sandbox_mode") == "container":
        _tpl = data.get("sandbox_container_template")
        if not isinstance(_tpl, str) or _tpl.strip() == "":
            errors.append(
                "sandbox_mode=container 需提供 sandbox_container_template"
                "（含 {workdir} 与 {cmd}/{cmd_b64}）")
        else:
            try:
                validate_container_template(_tpl)
            except ValueError as _e:
                errors.append(f"sandbox_container_template: {_e}")
    return errors


def gen_schema() -> dict:
    """生成 JSON Schema（IDE 校验/自动补全——$schema 引用体验）。"""
    properties = {}
    for s in FIELD_SPECS:
        t = {"int": "integer", "float": "number", "bool": "boolean",
             "str": "string", "tuple": "array", "dict": "object",
             "list": "array"}[s.type]
        prop = {"type": t, "description": s.desc}
        if s.enum:
            prop["enum"] = list(s.enum)
        properties[s.name] = prop
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
