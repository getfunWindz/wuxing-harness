/** 设置视图模型（P2-S3 纯函数层——可单测；DOM 装配由视图/E2E 覆盖）。 */
import type { ConfigDto } from "../../protocol/generated.ts";
import { t } from "../i18n.ts";

/** 字段标签（i18n 优先；缺键回退参数名——B5 全量中文化）。 */
export function fieldLabel(name: string): string {
  const key = `settings.field.${name}.label`;
  const label = t(key);
  return label === key ? name : label;
}

/** 配置来源 → 本地化键（U10；未知来源回退「默认」）。 */
export function fieldSourceKey(source: string): string {
  if (source === "user") return "settings.field.sourceUser";
  if (source === "workspace") return "settings.field.sourceWorkspace";
  return "settings.field.sourceDefault";
}

/** 字段说明（i18n；缺键 → 空串——不造假）。 */
export function fieldDesc(name: string): string {
  const key = `settings.field.${name}.desc`;
  const desc = t(key);
  return desc === key ? "" : desc;
}

export interface SettingsSection {
  readonly id: string;
  readonly titleKey: string;
}

/** 分区导航（模型与供应商 + 机制调优 + 外观与语言）。 */
export const SETTINGS_SECTIONS: readonly SettingsSection[] = [
  { id: "model", titleKey: "settings.section.model" },
  { id: "modes", titleKey: "settings.section.modes" },
  { id: "assembly", titleKey: "settings.section.assembly" },
  { id: "prompts", titleKey: "settings.section.prompts" },
  { id: "interaction", titleKey: "settings.section.interaction" },
  { id: "mechanism", titleKey: "settings.section.mechanism" },
  { id: "appearance", titleKey: "settings.section.appearance" },
  { id: "workspace", titleKey: "settings.section.workspace" },
  { id: "data", titleKey: "settings.section.data" },
  { id: "decisions", titleKey: "settings.section.decisions" },
  { id: "about", titleKey: "settings.section.about" },
];

/** 模型区字段（默认模型 = provider/model 引用；域路由 = 同清单选择）。 */
export const MODEL_FIELDS: readonly string[] = [
  "llm", "router", "llm_max_retries", "llm_timeout",
];

/** 机制调优字段白名单（17 项 + 沙箱开关——与旧壳 GROUPS 对齐）。 */
export const MECHANISM_FIELDS: readonly string[] = [
  "max_parallel_units", "max_parallel_tools",
  "tool_concurrency_soft", "tool_concurrency_hard", "tool_throttle_delay_ms",
  "fsc_enabled", "fsc_retention_rounds", "fsc_max_reuse", "fsc_fallback_digest",
  "fsc_audit_ratio", "fsc_switch_ratio", "cache_similar_threshold",
  "use_real_shape", "brain_enabled", "skill_evolution_enabled",
  "progress_heartbeat_enabled", "confirm_threshold", "sandbox_enabled",
  "sandbox_mode", "sandbox_container_template",
  "permission_profile", "content_trust_sanitize",
  "context_golden_pct", "context_managed_pct",
  // 上下文注入机制（2026-11-14 最后一轮：全部可在设置中心发现/自定义）
  "transcript_enabled", "transcript_shadow",
  "transcript_llm_summary_enabled", "transcript_llm_summary_shadow",
  "unit_summary_enabled",
  "projection_enabled", "projection_shadow",
  "plan_memo_enabled", "plan_barrier_enabled", "prefix_store_enabled",
  "context_budget_tokens", "auto_trim_enabled", "auto_compact_llm_enabled",
];

/** 模式分区字段（双模式批 1——默认模式 / 选择器显隐 / 纯净自动确认）。 */
export const MODES_FIELDS: readonly string[] = [
  "mode_default", "mode_picker_enabled", "minimal_pure_auto_confirm",
  "speed_tier", "auto_tier",
];

/** 兼容别名只在配置解析层保留，不在设置下拉出现（2026-11-23 档位 v2）。 */
const HIDDEN_OPTIONS: Readonly<Record<string, readonly string[]>> = {
  speed_tier: ["standard", "audit"],
};

/** 下拉可见选项（过滤兼容别名；未知字段原样返回）。 */
export function visibleOptions(name: string,
                               options: readonly string[]): readonly string[] {
  const hidden = HIDDEN_OPTIONS[name];
  return hidden === undefined ? options : options.filter((v) => !hidden.includes(v));
}

export type ControlKind = "toggle" | "number" | "text" | "select" | "composite";

/** 字段类型 → 控件种类（schema 驱动渲染的唯一裁决点）。 */
export function controlKind(type: string, hasEnum: boolean): ControlKind {
  if (type === "bool") return "toggle";
  if (type === "int" || type === "float") return "number";
  if (hasEnum) return "select";
  if (type === "dict" || type === "list" || type === "tuple") return "composite";
  return "text";
}

export interface FieldSpecLike {
  readonly name: string;
  readonly type: string;
  readonly enum?: readonly string[] | null;
  readonly default?: unknown;
}

export interface FieldView {
  readonly name: string;
  readonly label: string; // 暂用字段名（i18n 字典迁移随 P2 后续批）
  readonly type: string;
  readonly control: ControlKind;
  readonly value: unknown;
  readonly defaultValue: unknown;
  readonly source: string; // default | user | workspace
  /** 枚举字段的合法值集（select 控件用；双模式 mode_default 为首个使用者）。 */
  readonly options?: readonly string[];
}

export interface ProviderEntryLike {
  readonly type?: string;
  readonly credential_ref?: string;
  readonly credential_refs?: readonly string[];
}

/** 供应商凭据引用派生（与 view.ts refOf 同规则——单源）。
    credential_ref 优先；否则 `${id 大写规范化}_API_KEY`。 */
export function providerCredentialRef(id: string, entry: ProviderEntryLike): string {
  return entry.credential_ref || `${id.toUpperCase().replace(/[^A-Z0-9]+/g, "_")}_API_KEY`;
}

/** 已保存密钥 refs（active 优先；去重；无 refs 时由 active 派生单条）。 */
export function normalizeCredentialRefs(
  id: string, entry: ProviderEntryLike,
): string[] {
  const list: string[] = [];
  for (const ref of entry.credential_refs ?? []) {
    if (typeof ref === "string" && ref.trim() !== "" && !list.includes(ref)) {
      list.push(ref);
    }
  }
  const active = entry.credential_ref ?? "";
  if (active !== "" && !list.includes(active)) list.unshift(active);
  return list;
}

/** 新增密钥的下一个 ref：BASE / BASE_2 / BASE_3…（base 需为合法环境变量名）。 */
export function nextCredentialRef(base: string, used: readonly string[]): string {
  const b = base.trim() || "API_KEY";
  if (!used.includes(b)) return b;
  for (let i = 2; i < 1000; i += 1) {
    const ref = `${b}_${i}`;
    if (!used.includes(ref)) return ref;
  }
  return `${b}_${Date.now()}`;
}

/** 默认模型的凭据引用派生（2026-09-19：形状化用默认模型——非供应商专用）。

    支持 spec 形状："provider/model"（R5-1）· "type:model" · 字典
    {provider|type, credential_ref?/api_key_env?}；无可用引用 → 空数组
    （调用方提示「默认模型不可用」）。 */
export function realShapeCredentialRefs(values: Record<string, unknown> | null | undefined): readonly string[] {
  const refs: string[] = [];
  const push = (ref: unknown): void => {
    if (typeof ref === "string" && ref.trim() !== "" && !refs.includes(ref)) refs.push(ref);
  };
  const providers = (values?.providers as Record<string, ProviderEntryLike> | undefined) ?? {};
  const derived = (typeName: string): string =>
    `${typeName.toUpperCase().replace(/[^A-Z0-9]+/g, "_")}_API_KEY`;
  const spec = values?.llm;
  if (typeof spec === "string") {
    const text = spec.trim();
    if (text === "" || text === "mock") return [];
    if (text.includes("/")) {
      const pid = text.split("/")[0] ?? "";
      const entry = providers[pid];
      if (entry) push(providerCredentialRef(pid, entry));
      else if (entry === undefined && pid !== "") push(derived(pid));
    } else if (text.includes(":")) {
      push(derived(text.split(":")[0] ?? ""));
    }
    return refs;
  }
  if (spec && typeof spec === "object") {
    const s = spec as { provider?: unknown; type?: unknown; credential_ref?: unknown; api_key_env?: unknown };
    const pid = typeof s.provider === "string" ? s.provider : "";
    const entry = pid !== "" ? providers[pid] : undefined;
    if (entry) push(providerCredentialRef(pid, entry));
    push(s.credential_ref);
    push(s.api_key_env);
    if (refs.length === 0 && typeof s.type === "string" && s.type !== "mock") push(derived(s.type));
  }
  return refs;
}

/** 分区字段视图：白名单顺序 + schema 声明取类型 + 生效值与来源。 */
export function deriveFields(
  sectionId: string,
  schema: readonly FieldSpecLike[],
  config: Pick<ConfigDto, "values" | "sources">,
): FieldView[] {
  const names = sectionId === "model"
    ? MODEL_FIELDS
    : sectionId === "mechanism"
      ? MECHANISM_FIELDS
      : sectionId === "modes"
        ? MODES_FIELDS
        : [];
  const byName = new Map(schema.map((spec) => [spec.name, spec]));
  const out: FieldView[] = [];
  for (const name of names) {
    const spec = byName.get(name);
    if (!spec) continue; // schema 未声明 → 不渲染（防漂移）
    const source = config.sources[name];
    const hasEnum = Array.isArray(spec.enum) && spec.enum.length > 0;
    out.push({
      name,
      label: fieldLabel(name),
      type: spec.type,
      control: controlKind(spec.type, hasEnum),
      value: config.values[name],
      defaultValue: spec.default,
      source: typeof source === "string" ? source : "default",
      ...(hasEnum && spec.enum !== null && spec.enum !== undefined
        ? { options: visibleOptions(name, spec.enum) } : {}),
    });
  }
  return out;
}

/* ---------- 模型预设（2026-11-14） ---------- */

/** 厂商预设（GET /api/v1/model-presets 的 models[id]）。 */
export interface ModelPreset {
  readonly context_window?: number | null;
  readonly max_tokens?: number | null;
  readonly temperature?: number | null;
  readonly reasoning_effort?: string | null;
  readonly max_tokens_field?: string;
  readonly efforts?: readonly string[];
  readonly known?: boolean;
}

const EFFORT_LABEL_KEYS: Record<string, string> = {
  none: "settings.prov.reasoningNone",
  minimal: "settings.prov.reasoningMinimal",
  low: "settings.prov.reasoningLow",
  medium: "settings.prov.reasoningMedium",
  high: "settings.prov.reasoningHigh",
  xhigh: "settings.prov.reasoningXhigh",
  max: "settings.prov.reasoningMax",
};

/** effort 档位 → 本地化标签（未知档位回退原值）。 */
export function effortLabel(level: string): string {
  const key = EFFORT_LABEL_KEYS[level];
  if (key === undefined) return level;
  const text = t(key);
  return text === key ? level : text;
}

const EFFORT_LEVELS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];

/** 与后端 middle_effort 同口径：支持档位中间一档（奇数正中、偶数偏下；off 不计）。 */
export function middleEffort(efforts: readonly string[]): string | null {
  const tiers = efforts.filter((e) => EFFORT_LEVELS.includes(e) && e !== "none");
  if (tiers.length === 0) return null;
  return tiers[Math.floor((tiers.length - 1) / 2)] ?? null;
}

/** 预设摘要（模型行常显）——数字千分位、温度 null 显示「厂商默认」。 */
export function presetSummary(preset: ModelPreset | undefined): string {
  if (preset === undefined || preset.known === false) {
    return t("settings.prov.presetUnknown");
  }
  const num = (value: number | null | undefined): string =>
    value === null || value === undefined
      ? t("settings.prov.presetInherit")
      : value.toLocaleString("en-US");
  const resolvedEffort = preset.reasoning_effort
    ?? middleEffort(preset.efforts ?? []);
  const effort = resolvedEffort === null || resolvedEffort === undefined
    ? t("settings.prov.reasoningUnsupportedShort")
    : effortLabel(resolvedEffort);
  const temp = preset.temperature === null || preset.temperature === undefined
    ? t("settings.prov.temperatureVendorDefault")
    : String(preset.temperature);
  return t("settings.prov.presetSummary", {
    ctx: num(preset.context_window),
    out: num(preset.max_tokens),
    effort,
    temp,
  });
}

/** 模型 id 规范化（与后端 model_presets.normalize_model_id 同口径）。 */
export function normalizeModelId(model: string): string {
  const text = model.trim().toLowerCase();
  const cut = text.lastIndexOf("/");
  return (cut >= 0 ? text.slice(cut + 1) : text).trim();
}

/** 按模型 id 取预设（未识别 → undefined）。 */
export function presetFor(
  presets: Record<string, ModelPreset>,
  id: string,
): ModelPreset | undefined {
  return presets[normalizeModelId(id)];
}
