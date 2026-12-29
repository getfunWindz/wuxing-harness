/** Wave3：DAG 重规划模态框（显式 JSON 编辑；独立于流式渲染，避免输入被重建）。 */
import { h, svgIcon } from "../render/dom.ts";
import { ICON_CLOSE } from "./icons.ts";
import { t } from "./i18n.ts";
import { parseDagFragments } from "./view-model.ts";

export interface DagReplanOptions {
  readonly fragments: readonly unknown[];
  readonly owner: string;
  onSubmit(fragments: readonly unknown[], reason: string, owner: string):
    Promise<{ readonly ok: boolean; readonly error?: string }>;
}

export function openDagReplan(host: HTMLElement, opts: DagReplanOptions): void {
  let busy = false;
  const overlay = h("div", {
    class: "modal-overlay",
    attrs: { "data-st": "dag-replan", role: "dialog", "aria-modal": "true",
             "aria-label": t("dag.replanTitle") },
  });
  const editor = h("textarea", {
    class: "st-input dag-editor",
    attrs: { "data-st": "dag-replan-json", rows: "18", spellcheck: "false" },
  }) as HTMLTextAreaElement;
  editor.value = JSON.stringify(opts.fragments, null, 2);
  const reason = h("input", {
    class: "st-input",
    attrs: { type: "text", "data-st": "dag-replan-reason" },
  }) as HTMLInputElement;
  reason.value = "ui_replan";
  const owner = h("input", {
    class: "st-input",
    attrs: { type: "text", "data-st": "dag-replan-owner",
             placeholder: t("dag.ownerHint") },
  }) as HTMLInputElement;
  owner.value = opts.owner;
  const errorLine = h("div", {
    class: "st-err", attrs: { "data-st": "dag-replan-error" }, text: "",
  });
  const submitBtn = h("button", {
    class: "st-btn primary",
    attrs: { type: "button", "data-st": "dag-replan-submit" },
    text: t("dag.submit"),
  }) as HTMLButtonElement;

  function close(): void {
    document.removeEventListener("keydown", onKey);
    overlay.remove();
  }

  function onKey(ev: KeyboardEvent): void {
    if (ev.key === "Escape" && !busy) close();
  }

  async function submit(): Promise<void> {
    if (busy) return;
    const parsed = parseDagFragments(editor.value);
    if (!parsed.ok) {
      errorLine.textContent = t("dag.invalidJson", { msg: parsed.error ?? "" });
      return;
    }
    busy = true;
    submitBtn.disabled = true;
    errorLine.textContent = "";
    const out = await opts.onSubmit(parsed.fragments ?? [], reason.value,
                                   owner.value);
    if (out.ok) {
      close();
      return;
    }
    busy = false;
    submitBtn.disabled = false;
    errorLine.textContent = t("dag.failed", { msg: out.error ?? "" });
  }

  submitBtn.addEventListener("click", () => { void submit(); });
  document.addEventListener("keydown", onKey);
  overlay.appendChild(h("div", { class: "modal-card cmd-args-card" },
    h("div", { class: "modal-head" },
      h("b", { text: t("dag.replanTitle") }),
      h("button", {
        class: "modal-x",
        attrs: { type: "button", "data-st": "dag-replan-close" },
        onClick: () => { if (!busy) close(); },
      }, svgIcon(ICON_CLOSE))),
    h("div", { class: "modal-body" },
      h("div", { class: "cmd-arg-label", text: t("dag.replanHint") }),
      editor,
      h("div", { class: "cmd-arg-label", text: t("dag.reason") }),
      reason,
      h("div", { class: "cmd-arg-label", text: t("dag.owner") }),
      owner,
      errorLine),
    h("div", { class: "cmd-args-foot" },
      h("button", {
        class: "st-btn ghost",
        attrs: { type: "button", "data-st": "dag-replan-cancel" },
        text: t("dag.cancel"),
        onClick: () => { if (!busy) close(); },
      }),
      submitBtn)));
  host.appendChild(overlay);
}
