/* 思考链滚动 / 折叠卡片空间 E2E（2026-12-08）：
   长思考任务 → 终态阶段卡自动收起（.stage-body 无残留高度）
   → 展开阶段卡 + 思维块 → .think-body 内部可滚动（scrollHeight > clientHeight）。
   前置：cd apps/shell && npm run deploy。 */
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
    args: ["--no-sandbox", "--disable-gpu"], protocolTimeout: 120000,
  });
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 1 });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e.message));
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const waitFor = async (fn, t = 15000) => {
    const end = Date.now() + t;
    while (Date.now() < end) { if (await fn()) return true; await sleep(150); }
    return false;
  };
  const visible = (sel) => page.evaluate((s) => {
    const el = document.querySelector(s);
    if (!el || !el.isConnected) return false;
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return cs.display !== "none" && cs.visibility !== "hidden"
      && r.width > 0 && r.height > 0;
  }, sel);
  const mouseClick = async (selector) => {
    for (let attempt = 0; attempt < 3; attempt += 1) {
      const box = await page.evaluate((s) => {
        const el = document.querySelector(s);
        if (!el) return null;
        el.scrollIntoView({ block: "center" });
        const r = el.getBoundingClientRect();
        const x = Math.round(r.x + r.width / 2);
        const y = Math.round(r.y + r.height / 2);
        const hit = document.elementFromPoint(x, y);
        return { x, y, ok: !!hit && (hit === el || el.contains(hit)) };
      }, selector);
      if (box && box.ok) {
        await sleep(120);
        await page.mouse.move(box.x, box.y);
        await page.mouse.click(box.x, box.y);
        return true;
      }
      await sleep(200);
    }
    return false;
  };
  const submitTask = async (text) => {
    const sel = await page.evaluate(() => {
      const vis = (s) => {
        const el = document.querySelector(s);
        return !!(el && el.offsetParent !== null);
      };
      return vis(".hero-text") ? ".hero-text" : ".cbox textarea";
    });
    await page.click(sel);
    await page.type(sel, text);
    await page.keyboard.press("Enter");
  };

  await page.goto(SHELL_URL, { waitUntil: "domcontentloaded" });
  await waitFor(() => visible('[data-st="hero-onboard"]'), 20000);
  let active = await page.evaluate(() =>
    document.querySelector(".rail-item.active .rail-name")?.textContent || "");
  if (active.trim() === "") {
    await mouseClick(".rail-item");
    await sleep(900);
  }
  await submitTask("长思考演示");
  const stageSeen = await waitFor(async () =>
    await visible('[data-st="stage-card:L-1"]'), 20000);
  // 等终态结果落库（避免与 status→done 的过程组自动收起竞态）
  await waitFor(async () =>
    await visible('[data-st="result-artifacts-count"]'), 15000);
  await sleep(300);
  await waitFor(async () => await page.evaluate(() =>
    !document.querySelector('[data-st="stage-card:L-1"]')?.classList.contains("open")), 10000);
  // 先展开轮次过程折叠（阶段卡在其内部；收起时被裁切）
  const processOpen0 = await page.evaluate(() =>
    document.querySelector('[data-st="process"]')?.classList.contains("open") === true);
  const processOpened = processOpen0
    ? true : await mouseClick('[data-st="process-summary"]');
  const processOpen = await waitFor(async () => await page.evaluate(() =>
    document.querySelector('[data-st="process"]')?.classList.contains("open") === true), 5000);
  await sleep(300);

  const closed = await page.evaluate(() => {
    const root = document.querySelector('[data-st="stage-card:L-1"]');
    const body = root?.querySelector(".stage-body");
    const rb = root?.getBoundingClientRect();
    const bb = body?.getBoundingClientRect();
    return {
      open: root?.classList.contains("open") === true,
      rootH: rb ? Math.round(rb.height) : null,
      stageBodyH: bb ? Math.round(bb.height) : null,
    };
  });
  check("终态阶段卡收起且无 padding 残影",
    stageSeen && !closed.open && closed.stageBodyH !== null
    && closed.stageBodyH <= 2,
    JSON.stringify({ stageSeen, ...closed }));

  const stageOpen0 = await page.evaluate(() =>
    document.querySelector('[data-st="stage-card:L-1"]')?.classList.contains("open") === true);
  const stageOpened = stageOpen0
    ? true : await mouseClick('[data-st="stage:L-1"]');
  const stageOpen = await waitFor(async () => await page.evaluate(() =>
    document.querySelector('[data-st="stage-card:L-1"]')?.classList.contains("open") === true), 5000);
  const thinkOpen0 = await page.evaluate(() =>
    document.querySelector('[data-st="think:L-1"]')?.classList.contains("open") === true);
  const thinkOpened = thinkOpen0
    ? true : await mouseClick('[data-st="think:L-1"] .think-head');
  const thinkOpen = await waitFor(async () => await page.evaluate(() =>
    document.querySelector('[data-st="think:L-1"]')?.classList.contains("open") === true), 5000);
  await sleep(300);   // 等 fold grid-rows 过渡结束
  const scroll = await page.evaluate(() => {
    const body = document.querySelector('[data-st="think:L-1"] .think-body');
    if (!body) return null;
    const cs = getComputedStyle(body);
    return {
      scrollHeight: body.scrollHeight,
      clientHeight: body.clientHeight,
      overflowY: cs.overflowY,
      maxHeight: cs.maxHeight,
    };
  });
  check("思考链展开后内部可滚动（wheel/滚动条）",
    processOpened && processOpen && stageOpened && stageOpen
    && thinkOpened && thinkOpen
    && scroll !== null && scroll.clientHeight > 0
    && scroll.scrollHeight > scroll.clientHeight
    && (scroll.overflowY === "auto" || scroll.overflowY === "scroll"),
    JSON.stringify({ processOpen0, processOpened, processOpen,
                     stageOpen0, stageOpened, stageOpen,
                     thinkOpen0, thinkOpened, thinkOpen, scroll }));

  check("无 pageerror", pageErrors.length === 0, pageErrors.join("; "));
  const failed = results.filter((r) => !r.pass);
  console.log(`\n== 思考链滚动/折叠：${results.length - failed.length}/${results.length} PASS ==`);
  await browser.close();
  process.exit(failed.length === 0 ? 0 : 1);
})().catch((err) => { console.error("FATAL", err.message); process.exit(2); });
