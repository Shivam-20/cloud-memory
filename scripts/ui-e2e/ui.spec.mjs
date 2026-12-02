import { test, expect } from "@playwright/test";

const USER = process.env.MEMORY_ADMIN_USERNAME || "admin";
const PASS = process.env.MEMORY_ADMIN_PASSWORD || "";
const TABS = [
  "dashboard",
  "configure",
  "memories",
  "tokens",
  "audit",
  "skill",
  "help",
];
const MOBILE = { width: 408, height: 800 };
const DESKTOP = { width: 1080, height: 800 };
const OVERFLOW_WIDTHS = [360, 408, 480, 640, 720, 768, 820, 1024, 1280, 1440];

async function signIn(page) {
  await page.goto("/");
  const signOut = page.getByRole("button", { name: "Sign out" });
  if (await signOut.isVisible().catch(() => false)) return;
  const cta = page.locator("#landing-signin");
  if (await cta.isVisible()) await cta.click();
  await page.locator("#login-username").fill(USER);
  await page.locator("#login-password").fill(PASS);
  await page.locator("#login-submit").click();
  await expect(signOut).toBeVisible({ timeout: 20_000 });
}

async function openTab(page, tab, mobile) {
  const panel = page.locator(`#tab-${tab}`);
  const more = page.locator("#tabs-more");
  const useMore =
    Boolean(mobile) &&
    (tab === "skill" || tab === "help") &&
    (await more.isVisible().catch(() => false));
  if (useMore) {
    await more.click();
    await page.locator(`#tabs-more-menu [data-tab="${tab}"]`).click();
  } else {
    await page.locator(`nav.tabs [data-tab="${tab}"]`).click();
  }
  await expect(panel).toHaveClass(/panel--active/);
}

async function layoutAudit(page, extra = {}) {
  return page.evaluate((extraSelectors) => {
    const vw = window.innerWidth;
    const slack = 2;
    const issues = [];

    const isHidden = (el) => {
      let n = el;
      while (n && n.nodeType === 1) {
        if (n.hidden || n.getAttribute("aria-hidden") === "true") return true;
        if (n.classList?.contains("hidden")) return true;
        const cs = getComputedStyle(n);
        if (cs.display === "none" || cs.visibility === "hidden") return true;
        n = n.parentElement;
      }
      return false;
    };

    const inScrollX = (el) => {
      let n = el.parentElement;
      while (n && n !== document.documentElement) {
        const cs = getComputedStyle(n);
        if (/(auto|scroll)/.test(cs.overflowX)) return true;
        n = n.parentElement;
      }
      return false;
    };

    const html = document.documentElement;
    if (html.scrollWidth > vw + slack) {
      issues.push({
        kind: "html-overflow",
        scrollWidth: html.scrollWidth,
        vw,
      });
    }
    const main = document.querySelector("#main-content");
    if (main && main.scrollWidth > main.clientWidth + slack) {
      issues.push({
        kind: "main-overflow",
        scrollWidth: main.scrollWidth,
        clientWidth: main.clientWidth,
      });
    }

    const offenders = [];
    const scope =
      document.querySelector(".panel--active") || document.body;
    const chrome = [
      document.querySelector("header.app-header"),
      document.querySelector("nav.tabs"),
    ].filter(Boolean);
    const nodes = [...scope.querySelectorAll("*"), ...chrome.flatMap((n) => [n, ...n.querySelectorAll("*")])];
    for (const el of nodes) {
      if (isHidden(el) || inScrollX(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) continue;
      if (el.classList?.contains("skip-link")) continue;
      if (r.left < -100 && r.right < 0) continue;
      if (r.right <= vw + slack && r.left >= -slack) continue;
      const cls = typeof el.className === "string" ? el.className : "";
      offenders.push({
        kind: "el-overflow",
        id: el.id || "",
        cls: cls.slice(0, 80),
        tag: el.tagName.toLowerCase(),
        left: Math.round(r.left),
        right: Math.round(r.right),
        w: Math.round(r.width),
      });
    }
    issues.push(...offenders.slice(0, 12));

    const metrics = {};
    for (const [name, sel] of Object.entries(extraSelectors)) {
      const el = document.querySelector(sel);
      if (!el) {
        metrics[name] = null;
        continue;
      }
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      metrics[name] = {
        w: Math.round(r.width),
        h: Math.round(r.height),
        display: cs.display,
        hidden: el.hidden,
        visible: cs.display !== "none" && cs.visibility !== "hidden",
      };
    }

    const toolbar = document.querySelector(
      ".panel--active header, .panel--active .memv-top, .panel--active .audv-toolbar, .panel--active .users-page__header"
    );
    if (toolbar) {
      const nodes = [...toolbar.querySelectorAll("button, a, input, select")];
      const boxes = nodes
        .map((el) => ({ el, r: el.getBoundingClientRect() }))
        .filter(({ r }) => r.width > 2 && r.height > 2);
      for (let i = 0; i < boxes.length; i++) {
        for (let j = i + 1; j < boxes.length; j++) {
          const a = boxes[i].r;
          const b = boxes[j].r;
          const overlap = !(
            a.right <= b.left + 1 ||
            a.left >= b.right - 1 ||
            a.bottom <= b.top + 1 ||
            a.top >= b.bottom - 1
          );
          if (overlap) {
            issues.push({
              kind: "overlap",
              a: boxes[i].el.id || boxes[i].el.className,
              b: boxes[j].el.id || boxes[j].el.className,
            });
          }
        }
      }
    }
    return { issues, metrics, vw, title: document.title };
  }, extra);
}

function collectConsole(page) {
  const errors = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });
  page.on("pageerror", (err) => errors.push(String(err)));
  return errors;
}

function ignoreConsole(text) {
  return /favicon|Download the React DevTools|net::ERR_BLOCKED/i.test(text);
}

test.describe.configure({ mode: "serial" });

test("desktop: sign in and walk every tab", async ({ page }) => {
  test.skip(!PASS, "MEMORY_ADMIN_PASSWORD is required");
  const errors = collectConsole(page);
  await page.setViewportSize(DESKTOP);
  await signIn(page);

  const more = page.locator("#tabs-more");
  await expect(more).toBeHidden();

  for (const tab of TABS) {
    await openTab(page, tab, false);
    const report = await layoutAudit(page, {
      panel: `#tab-${tab}`,
    });
    expect(report.issues, `${tab} desktop layout`).toEqual([]);
    expect(report.metrics.panel.visible).toBe(true);
  }

  const leftover = errors.filter((t) => !ignoreConsole(t));
  expect(leftover, "console errors").toEqual([]);
});

test("mobile: chrome, overflow, and every tab", async ({ page }) => {
  test.skip(!PASS, "MEMORY_ADMIN_PASSWORD is required");
  const errors = collectConsole(page);
  await page.setViewportSize(MOBILE);
  await signIn(page);

  await expect(page.locator("#tabs-more")).toBeVisible();

  for (const tab of TABS) {
    await openTab(page, tab, true);
    const extra = { panel: `#tab-${tab}` };
    if (tab === "dashboard") {
      extra.dashHero = "#tab-dashboard .dash-hero";
      extra.dashSearch = "#tab-dashboard .dash-search";
    }
    if (tab === "memories") {
      extra.memvTop = "#tab-memories .memv-top";
      extra.memCount = "#tab-memories .memv-count";
      extra.store = "#mem-store-btn";
      extra.filters = "#mem-filters-toggle";
    }
    if (tab === "tokens") {
      extra.usersHeader = "#tab-tokens .users-page__header";
      extra.usersSub = "#tab-tokens .users-page__subtitle";
      extra.peopleTitle = "#tab-tokens #people-register .users-card__lead";
      extra.peopleRow = "#tab-tokens .people-list li";
    }
    if (tab === "audit") {
      extra.auditHead = "#tab-audit .audv-head";
      extra.auditToolbar = "#tab-audit .audv-toolbar";
      extra.auditRow = "#audit-tbody tr:has(td.audv-time)";
      await page.locator("#audit-tbody td.audv-time").first().waitFor({ timeout: 15_000 });
    }
    const report = await layoutAudit(page, extra);
    expect(report.issues, `${tab} mobile layout`).toEqual([]);
    expect(report.metrics.panel.visible).toBe(true);

    if (tab === "dashboard") {
      expect(report.metrics.dashHero.h).toBeLessThanOrEqual(108);
      expect(report.metrics.dashSearch.h).toBeLessThanOrEqual(44);
    }
    if (tab === "memories") {
      expect(report.metrics.memCount.visible).toBe(false);
      expect(report.metrics.memvTop.h).toBeLessThanOrEqual(140);
      expect(report.metrics.store.visible).toBe(true);
      expect(report.metrics.filters.visible).toBe(true);
    }
    if (tab === "tokens") {
      expect(report.metrics.usersSub.visible).toBe(false);
      expect(report.metrics.peopleTitle.visible).toBe(false);
      expect(report.metrics.usersHeader.h).toBeLessThanOrEqual(56);
    }
    if (tab === "audit") {
      expect(report.metrics.auditHead.h).toBeLessThanOrEqual(56);
      if (report.metrics.auditRow) {
        expect(report.metrics.auditRow.h).toBeLessThanOrEqual(64);
      }
    }
  }

  const leftover = errors.filter((t) => !ignoreConsole(t));
  expect(leftover, "console errors").toEqual([]);
});

test("mobile: memories filters and store modal", async ({ page }) => {
  test.skip(!PASS, "MEMORY_ADMIN_PASSWORD is required");
  await page.setViewportSize(MOBILE);
  await signIn(page);
  await openTab(page, "memories", true);

  await page.locator("#mem-filters-toggle").click();
  await expect(page.locator("#mem-filters")).toBeVisible();
  const report = await layoutAudit(page, { filters: "#mem-filters" });
  expect(report.issues).toEqual([]);

  await page.locator("#mem-store-btn").click();
  await expect(page.locator("#store-modal")).not.toHaveClass(/hidden/);
  await page.locator("#store-modal .modal-header [data-close-modal]").click();
  await expect(page.locator("#store-modal")).toHaveClass(/hidden/);
});

test("mobile: memory detail header stays compact", async ({ page }) => {
  test.skip(!PASS, "MEMORY_ADMIN_PASSWORD is required");
  await page.setViewportSize(MOBILE);
  await signIn(page);
  await openTab(page, "memories", true);
  await page.locator("#mem-list [role='option'], #mem-list .memv-row").first().click();
  await expect(page.locator("#mem-detail-title")).not.toHaveText(/Select a memory|Loading/);
  const report = await layoutAudit(page, {
    head: "#mem-detail-head",
    pills: "#mem-detail-pills",
    meta: "#mem-detail-meta",
    back: "#mem-back",
  });
  expect(report.issues).toEqual([]);
  expect(report.metrics.head.h).toBeLessThanOrEqual(108);
  expect(report.metrics.pills.visible).toBe(true);
  expect(report.metrics.meta.visible).toBe(false);
  await page.locator("#mem-back").click();
});

test("mobile: users people/tokens and audit chips", async ({ page }) => {
  test.skip(!PASS, "MEMORY_ADMIN_PASSWORD is required");
  await page.setViewportSize(MOBILE);
  await signIn(page);
  await openTab(page, "tokens", true);

  await expect(page.locator("#users-view-people")).toBeVisible();
  await page.locator('[data-users-view="tokens"]').click();
  await expect(page.locator("#users-view-tokens")).toBeVisible();
  let report = await layoutAudit(page, {
    tokensView: "#users-view-tokens",
    create: "#tab-tokens .users-card--create",
  });
  expect(report.issues).toEqual([]);

  await page.locator('[data-users-view="people"]').click();
  await openTab(page, "audit", true);
  await page.locator("#audit-tbody tr").first().waitFor({ timeout: 15_000 });
  report = await layoutAudit(page, {
    chips: "#audit-chips",
    row: "#audit-tbody tr",
  });
  expect(report.issues).toEqual([]);
});

test("overflow: every tab at phone tablet and desktop widths", async ({ page }) => {
  test.skip(!PASS, "MEMORY_ADMIN_PASSWORD is required");
  test.setTimeout(180_000);
  await page.setViewportSize({ width: OVERFLOW_WIDTHS[0], height: 800 });
  await signIn(page);

  for (const width of OVERFLOW_WIDTHS) {
    await page.setViewportSize({ width, height: 800 });
    const mobile = width <= 720;
    for (const tab of TABS) {
      await openTab(page, tab, mobile);
      if (tab === "tokens") {
        await page.locator('[data-users-view="tokens"]').click();
        await expect(page.locator("#users-view-tokens")).toBeVisible();
      }
      const report = await layoutAudit(page);
      expect(report.issues, `${tab} @ ${width}px`).toEqual([]);
      if (tab === "dashboard") {
        await expect(page.locator("#dash-charts")).toBeVisible();
        await expect(page.locator("#dash-chart-activity")).toBeVisible();
        const dashReport = await layoutAudit(page, {
          charts: "#dash-charts",
          activity: "#dash-chart-activity",
        });
        expect(dashReport.issues, `dashboard charts @ ${width}px`).toEqual([]);
      }
      if (tab === "tokens") {
        await page.locator('[data-users-view="people"]').click();
      }
    }
    if (mobile) {
      await openTab(page, "memories", true);
      const row = page.locator("#mem-list [role='option'], #mem-list .memv-row").first();
      if (await row.count()) {
        await row.click();
        await expect(page.locator("#mem-detail-title")).not.toHaveText(/Select a memory|Loading/);
        const report = await layoutAudit(page);
        expect(report.issues, `memory detail @ ${width}px`).toEqual([]);
        await page.locator("#mem-back").click();
      }
    }
    await openTab(page, "memories", mobile);
    await page.locator('#mem-view-seg [data-view="graph"]').click();
    await expect(page.locator("#tab-memories .memv")).toHaveClass(/is-graph/);
    const graphReport = await layoutAudit(page, {
      graph: "#mem-graph-pane",
      viewSeg: "#mem-view-seg",
      store: "#mem-store-btn",
    });
    expect(graphReport.issues, `memory graph @ ${width}px`).toEqual([]);
    await page.locator('#mem-view-seg [data-view="list"]').click();
  }
});
