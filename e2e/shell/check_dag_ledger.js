/* Wave3 DAG 账本 E2E：账本卡（revision/fragments）→ replan（append rev-2）
   → owner 冲突可见（403 错误行）。
   用法：python e2e/shell/restart_fixture.py
        SHELL_URL=http://127.0.0.60:8833/next/ node e2e/shell/check_dag_ledger.js
   前置：cd apps/shell && npm run deploy。
   夹具：任务文本「账本演示」→ FakeEngine 暴露 rev-1（owner=cli）。
   纪律：交互断言用真实鼠标/键盘事件。 */
const puppeteer = require("puppeteer-core");

const EDGE = process.env.EDGE_PATH ||
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const SHELL_URL = process.env.SHELL_URL || "http://127.0.0.60:8833/next/";

const results = [];
function check(name, pass, detail) {
  results.push({ name, pass });
  console.log(`${pass ? "PASS" : "FAIL"}  ${name}${detail ? "  :: " + detail : ""}`);
}

(async () => {
  const browser = await puppeteer.launch({
    executablePath: EDGE, headless: "new",
    args: ["--no-sandbox", "--disable-gpu"],
  });
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 1 });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e.message));

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const waitFor = async (fn, timeoutMs = 15000, stepMs = 150) => {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (await fn()) return true;
      await sleep(stepMs);
    }
    return false;
  };
  const visible = (sel) => page.evaluate((s) => {
    const el = document.querySelector(s);
    if (!el || !el.isConnected) return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }, sel);
  const probeBox = (selector) => page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    el.scrollIntoView({ block: "center" });
    const r = el.getBoundingClientRect();
    const x = Math.round(r.x + r.width / 2), y = Math.round(r.y + r.height / 2);
    const hit = document.elementFromPoint(x, y);
    return {
      x, y,
      ok: !!hit && (hit === el || el.contains(hit)),
      hit: hit ? `${hit.tagName}|${hit.getAttribute("data-st") || ""}` : "null",
      stack: document.elementsFromPoint(x, y).slice(0, 5).map((e) =>
        `${e.tagName}.${e.className && String(e.className).slice(0, 30)}|${e.getAttribute("data-st") || ""}`),
    };
  }, selector);
  const mouseClick = async (selector, timeoutMs = 6000) => {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const box = await probeBox(selector);
      if (box && box.ok) {
        await page.mouse.move(box.x, box.y);
        await sleep(60);
        await page.mouse.click(box.x, box.y);
        return true;
      }
      await sleep(150);
    }
    const box = await probeBox(selector);
    console.log(`WARN mouseClick(${selector}) 未命中：${box ? box.hit : "element-gone"}` +
      (box && box.stack ? ` stack=${JSON.stringify(box.stack)}` : ""));
    return false;
  };
  const clickUntil = async (selector, predicate, attempts = 3, waitMs = 8000) => {
    for (let i = 0; i < attempts; i++) {
      await mouseClick(selector);
      if (await waitFor(predicate, waitMs)) return true;
      if (i < attempts - 1) console.log(`WARN clickUntil(${selector}) 未生效——重试 ${i + 1}`);
    }
    return false;
  };
  const submitTask = async (t) => {
    const sel = await page.evaluate(() => {
      const vis = (s) => { const el = document.querySelector(s); return !!(el && el.offsetParent !== null); };
      return vis(".hero-text") ? ".hero-text" : ".cbox textarea";
    });
    const box = await probeBox(sel);
    if (!box || !box.ok) return false;
    await page.mouse.click(box.x, box.y);
    await page.keyboard.type(t);
    await page.keyboard.press("Enter");
    return waitFor(async () => await page.evaluate(() => {
      const cbox = document.querySelector(".cbox textarea");
      const hero = document.querySelector(".hero-text");
      const el = (cbox && cbox.offsetParent !== null) ? cbox : hero;
      return !el || el.value === "";
    }), 2000);
  };
  const replaceInput = async (selector, value) => {
    const box = await probeBox(selector);
    if (!box || !box.ok) return false;
    await page.mouse.click(box.x, box.y);
    await page.keyboard.down("Control");
    await page.keyboard.press("KeyA");
    await page.keyboard.up("Control");
    await page.keyboard.press("Backspace");
    await page.keyboard.type(value);
    return true;
  };

  await page.goto(SHELL_URL, { waitUntil: "domcontentloaded" });
  await sleep(1800);
  let active = await page.evaluate(() =>
    document.querySelector(".rail-item.active .rail-name")?.textContent || "");
  if (active.trim() === "") {
    await mouseClick(".rail-item");
    await sleep(900);
    active = await page.evaluate(() =>
      document.querySelector(".rail-item.active .rail-name")?.textContent || "");
  }
  check("dag 前置：激活工作区", active.trim() !== "", active || "(无)");

  // 1) 账本演示任务 → 账本卡 + rev-1 + 片段
  const submitted = await submitTask("账本演示");
  const cardSeen = await waitFor(async () =>
    await visible('[data-st="dag-card"]'), 20000);
  const rev1 = await waitFor(async () =>
    await visible('[data-st="dag-rev:1"]'), 10000);
  const fragSeen = await waitFor(async () =>
    await visible('[data-st="dag-frag:F-1"]'), 10000);
  const revText = await page.evaluate(() =>
    document.querySelector('[data-st="dag-rev:1"]')?.textContent || "");
  check("任务完成 → 账本卡（rev-1/fragment/owner）",
    submitted && cardSeen && rev1 && fragSeen
    && revText.includes("cli") && revText.includes("T-1"),
    JSON.stringify({ submitted, cardSeen, rev1, fragSeen, revText }));

  // 2) replan：新片段 JSON → rev-2
  const opened = await mouseClick('[data-st="dag-replan"]');
  const modalSeen = await waitFor(async () =>
    await visible('[data-st="dag-replan"]'), 5000);
  const nextJson = JSON.stringify([{
    fragment_id: "F-2", domain: "execute", deps: [],
    deliverables: ["b.md"], text: "写 b",
  }], null, 2);
  const typed = await replaceInput('[data-st="dag-replan-json"]', nextJson);
  const submittedReplan = await clickUntil('[data-st="dag-replan-submit"]',
    async () => await visible('[data-st="dag-rev:2"]'), 3, 10000);
  const rev2Text = await page.evaluate(() =>
    document.querySelector('[data-st="dag-rev:2"]')?.textContent || "");
  check("replan：模态框 → 提交 → rev-2（append-only）",
    opened && modalSeen && typed && submittedReplan
    && rev2Text.includes("ui_replan"),
    JSON.stringify({ opened, modalSeen, typed, submittedReplan, rev2Text }));

  // 3) owner 冲突：显式他人 → 模态框错误行可见
  const opened2 = await mouseClick('[data-st="dag-replan"]');
  const modal2 = await waitFor(async () =>
    await visible('[data-st="dag-replan"]'), 5000);
  const ownerTyped = await replaceInput('[data-st="dag-replan-owner"]',
                                        "someone-else");
  const errorSeen = await clickUntil('[data-st="dag-replan-submit"]',
    async () => await visible('[data-st="dag-replan-error"]'), 2, 6000);
  const errorText = await page.evaluate(() =>
    document.querySelector('[data-st="dag-replan-error"]')?.textContent || "");
  check("owner 冲突：403 错误行可见（owner 提示）",
    opened2 && modal2 && ownerTyped && errorSeen && errorText.includes("owner"),
    JSON.stringify({ opened2, modal2, ownerTyped, errorSeen, errorText }));
  await mouseClick('[data-st="dag-replan-cancel"]');

  check("无 pageerror", pageErrors.length === 0, pageErrors.join("; "));

  const failed = results.filter((r) => !r.pass);
  console.log(`\n== DAG 账本链：${results.length - failed.length}/${results.length} PASS ==`);
  await browser.close();
  process.exit(failed.length === 0 ? 0 : 1);
})().catch((err) => { console.error("FATAL", err); process.exit(2); });
