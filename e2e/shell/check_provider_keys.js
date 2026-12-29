/* 供应商多 API 密钥 E2E（2026-12-08）：
   设置 → 展开 demo-provider → 保存 key1 → 保存 key2 → 切换 key2 → 删除 key1
   → 配置 credential_ref/credential_refs 与凭据状态核验。真实鼠标/键盘。 */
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
  page.on("dialog", (d) => { void d.accept(); });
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
  const click = async (sel) => {
    const handles = await page.$$(sel);
    for (const h of handles) {
      await h.evaluate((el) => el.scrollIntoView({ block: "center" }));
      await sleep(100);
      const box = await h.boundingBox();
      if (!box || box.width <= 0 || box.height <= 0) continue;
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await sleep(60);
      await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
      return true;
    }
    return false;
  };
  const clickExact = async (sel) => {
    try { await page.click(sel); return true; } catch (err) {
      console.log(`WARN clickExact(${sel}) ${err.message}`); return false;
    }
  };
  const typeIn = async (sel, text) => {
    await page.focus(sel);   // 精确聚焦输入框（避免滚动/遮挡导致点击落到相邻输入）
    await page.keyboard.down("Control");
    await page.keyboard.press("KeyA");
    await page.keyboard.up("Control");
    await page.keyboard.press("Backspace");
    await page.keyboard.type(text);
  };
  const config = () => page.evaluate(async () => {
    const r = await fetch("/api/v1/config");
    return r.json();
  });
  const credential = (ref) => page.evaluate(async (name) => {
    const r = await fetch(`/api/v1/credentials/${encodeURIComponent(name)}`);
    return r.json();
  }, ref);

  await page.goto(SHELL_URL, { waitUntil: "domcontentloaded" });
  await waitFor(() => visible('[data-st="hero-onboard"]'), 20000);
  await waitFor(() => visible('[data-st="open-settings"]'), 5000);
  const opened = await click('[data-st="open-settings"]');
  const settingsSeen = await waitFor(async () =>
    await visible(".settings-overlay:not([hidden])"), 10000);
  check("设置打开", opened && settingsSeen, JSON.stringify({ opened, settingsSeen }));

  await click('[data-st="nav:model"]');
  const expanded = await clickExact('[data-st="toggle:demo-provider"]');
  const cardSeen = await waitFor(async () =>
    await visible('[data-st="key:demo-provider"]'), 5000);
  const ready = await waitFor(async () => await page.evaluate(() =>
    document.querySelector('[data-st="save:demo-provider"]')?.disabled !== true), 10000);
  check("供应商卡展开", expanded && cardSeen && ready,
    JSON.stringify({ expanded, cardSeen, ready }));

  // 保存 key1
  await typeIn('[data-st="key:demo-provider"]', "sk-e2e-key-1");
  await clickExact('[data-st="save:demo-provider"]');
  await sleep(1200);
  await waitFor(async () => {
    const c = await config();
    return !!c.values?.providers?.["demo-provider"]?.credential_ref;
  }, 10000);
  let cfg = await config();
  let entry = cfg.values.providers["demo-provider"];
  let cred1 = await credential(entry.credential_ref);
  check("保存 key1：active=DEMO_PROVIDER_API_KEY",
    entry.credential_ref === "DEMO_PROVIDER_API_KEY"
    && entry.credential_refs?.length === 1 && cred1.configured === true,
    JSON.stringify({ entry, cred1 }));

  // 保存 key2（应新增 _2，不覆盖 key1；保存后卡保持展开）
  await waitFor(async () => await visible('[data-st="key:demo-provider"]'), 5000);
  await waitFor(async () => await page.evaluate(() =>
    document.querySelector('[data-st="save:demo-provider"]')?.disabled !== true), 10000);
  await typeIn('[data-st="key:demo-provider"]', "sk-e2e-key-2");
  await clickExact('[data-st="save:demo-provider"]');
  await sleep(1200);
  await waitFor(async () => {
    const c = await config();
    return (c.values?.providers?.["demo-provider"]?.credential_refs ?? []).length === 2;
  }, 10000);
  cfg = await config();
  entry = cfg.values.providers["demo-provider"];
  const cred1b = await credential("DEMO_PROVIDER_API_KEY");
  const cred2 = await credential("DEMO_PROVIDER_API_KEY_2");
  check("保存 key2：新增 _2 且 key1 保留",
    entry.credential_refs?.length === 2
    && entry.credential_ref === "DEMO_PROVIDER_API_KEY"
    && cred1b.configured === true && cred2.configured === true,
    JSON.stringify({ entry, cred1b, cred2 }));

  // 切换使用 key2（卡仍展开）
  await waitFor(async () => await visible('[data-st="key-use:demo-provider:DEMO_PROVIDER_API_KEY_2"]'), 5000);
  await waitFor(async () => await page.evaluate(() =>
    document.querySelector('[data-st="key-use:demo-provider:DEMO_PROVIDER_API_KEY_2"]')?.disabled !== true), 10000);
  const used = await clickExact('[data-st="key-use:demo-provider:DEMO_PROVIDER_API_KEY_2"]');
  await sleep(500);
  await sleep(1500);
  await waitFor(async () => {
    const c = await config();
    return c.values?.providers?.["demo-provider"]?.credential_ref === "DEMO_PROVIDER_API_KEY_2";
  }, 10000);
  cfg = await config();
  entry = cfg.values.providers["demo-provider"];
  check("切换使用 key2", used && entry.credential_ref === "DEMO_PROVIDER_API_KEY_2",
    JSON.stringify({ used, entry }));

  // 删除 key1（卡仍展开）
  await waitFor(async () => await visible('[data-st="key-del:demo-provider:DEMO_PROVIDER_API_KEY"]'), 5000);
  await waitFor(async () => await page.evaluate(() =>
    document.querySelector('[data-st="key-del:demo-provider:DEMO_PROVIDER_API_KEY"]')?.disabled !== true), 10000);
  const deleted = await clickExact('[data-st="key-del:demo-provider:DEMO_PROVIDER_API_KEY"]');
  await waitFor(async () => {
    const c = await config();
    return (c.values?.providers?.["demo-provider"]?.credential_refs ?? []).length === 1;
  }, 10000);
  cfg = await config();
  entry = cfg.values.providers["demo-provider"];
  const gone = await credential("DEMO_PROVIDER_API_KEY");
  check("删除 key1：列表/凭据移除，key2 仍当前",
    deleted && entry.credential_refs?.length === 1
    && entry.credential_ref === "DEMO_PROVIDER_API_KEY_2"
    && gone.configured === false,
    JSON.stringify({ deleted, entry, gone }));

  check("无 pageerror", pageErrors.length === 0, pageErrors.join("; "));
  const failed = results.filter((r) => !r.pass);
  console.log(`\n== 供应商多 API：${results.length - failed.length}/${results.length} PASS ==`);
  await browser.close();
  process.exit(failed.length === 0 ? 0 : 1);
})().catch((err) => { console.error("FATAL", err.message); process.exit(2); });
