const { writeFile } = require("node:fs/promises");

const pages = [
  { slug: "zz1000-pb", index: "中证1000", field: "pb_aggregate", code: "000852" },
  { slug: "zz1000-ttm-lyr", index: "中证1000", field: "pe_aggregate_ttm", code: "000852" },
  { slug: "zz500-pb", index: "中证500", field: "pb_aggregate", code: "000905" },
  { slug: "zz500-ttm-lyr", index: "中证500", field: "pe_aggregate_ttm", code: "000905" },
];

function validateDate(date, expectedDate) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) throw new Error("visible date is malformed");
  if (date !== expectedDate) throw new Error("visible date " + date + " instead of " + expectedDate);
}

async function loadDocument(page, url, retryNavigation) {
  const options = { waitUntil: "domcontentloaded", timeout: 22000 };
  try {
    return await page.goto(url, options);
  } catch (error) {
    if (!retryNavigation || error.name !== "TimeoutError") throw error;
    console.log("Retrying a navigation timeout for " + new URL(url).pathname);
    return await page.goto(url, options);
  }
}

async function readPage(browser, spec, expectedDate, retryNavigation = false) {
  const page = await browser.newPage({ locale: "zh-CN" });
  try {
    const url = "https://legulegu.com/stockdata/" + spec.slug;
    const response = await loadDocument(page, url, retryNavigation);
    const status = response?.status() ?? 0;
    if (status !== 200 || page.url() !== url) {
      throw new Error("unexpected HTTP or destination (" + status + ")");
    }

    const isPB = spec.field === "pb_aggregate";
    const title = spec.index + (isPB ? "市净率走势图" : "市盈率走势图");
    const heading = page.getByRole("heading", { name: title, exact: true });
    const region = page.locator(".data-view").filter({ has: heading, visible: true });
    const dateWidget = region.locator(".data-view-head .data-view-head-updated-time").filter({ visible: true });
    const initialDate = (await dateWidget.innerText({ timeout: 8000 })).trim();
    validateDate(initialDate, expectedDate);

    const metric = isPB ? "市净率" : "滚动市盈率";
    if (!isPB) await region.getByRole("button", { name: metric, exact: true }).click({ timeout: 8000 });
    const header = page.getByRole("columnheader", { name: metric, exact: true });
    const table = region.getByRole("table").filter({ has: header, visible: true });
    await table.waitFor({ timeout: 8000 });

    // Read the date, index identity and the rendered table in one DOM evaluation.
    const observed = await table.evaluate((element) => {
      function visible(node) {
        const bounds = node.getBoundingClientRect();
        return bounds.width > 0 && bounds.height > 0 && getComputedStyle(node).visibility === "visible";
      }
      function text(node) {
        return node.innerText.normalize("NFKC").trim();
      }
      const view = element.closest(".data-view");
      const dates = Array.from(view?.querySelectorAll(".data-view-head .data-view-head-updated-time") ?? []).filter(visible).map(text);
      const titles = Array.from(view?.querySelectorAll(".data-view-head h1") ?? []).filter(visible).map(text);
      const rows = Array.from(element.rows ?? [], (row) => Array.from(row.cells).filter(visible));
      const headers = rows.flatMap((cells) => cells.filter((cell) => cell.tagName === "TH")).map(text);
      const values = rows.map((cells) => cells.map(text)).filter(([label]) => /^当前值\s*\|\s*百分位$/.test(label));
      return { dates, titles, headers, values };
    });
    const { dates, titles, headers, values } = observed;
    if (dates.length !== 1 || titles.filter((value) => value === title).length !== 1) {
      throw new Error("visible aggregate date or index identity is ambiguous");
    }
    const [date] = dates;
    validateDate(date, expectedDate);
    if (values.length !== 1 || values[0].length !== headers.length ||
        headers.filter((label) => label === metric).length !== 1) {
      throw new Error("visible aggregate table or column is ambiguous");
    }
    const cell = values[0][headers.indexOf(metric)];
    const match = cell.match(/^((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*\|/);
    const value = match ? Number(match[1].replaceAll(",", "")) : NaN;
    if (!Number.isFinite(value) || value <= 0) throw new Error("non-positive or invalid visible value");
    return { date, value, status };
  } finally {
    await page.close();
  }
}

async function main() {
  const expectedDate = process.env.EXPECTED_DATE;
  const mode = process.env.RUN_MODE;
  const production = ["production", "production-preflight"].includes(mode);
  const knownShadow = ["preflight:2026-12-04", "scheduled:2026-12-07"].includes(mode + ":" + expectedDate);
  if (!(knownShadow || (production && /^\d{4}-\d{2}-\d{2}$/.test(expectedDate)))) {
    throw new Error("unknown shadow mode/date");
  }
  const start = new Date().toISOString();
  const timed = mode === "scheduled" || mode === "production";
  const release = expectedDate + "T11:30:00.000Z";
  const cutoff = expectedDate + "T11:50:00.000Z";
  if (timed && (start < release || start >= cutoff)) {
    throw new Error("browser launch is outside 19:30–19:50 Beijing time");
  }
  if (!process.env.SHADOW_OBSERVATIONS) throw new Error("temporary output path is missing");

  console.log("Browser read started " + start);
  const { chromium } = require("playwright");
  const browser = await chromium.launch();
  const indices = {};
  let failed = false;
  try {
    for (const spec of pages) {
      try {
        const observation = await readPage(browser, spec, expectedDate, production);
        (indices[spec.code] ??= {})[spec.field] = observation.value;
        console.log(spec.slug + ": HTTP " + observation.status + ", " + observation.date + ", " + spec.field + " verified");
      } catch (error) {
        failed = true;
        // Playwright errors can include rendered content. Only emit validation errors or the type.
        const message = /^(unexpected HTTP|visible |ambiguous visible|non-positive)/.test(error.message)
          ? error.message
          : error.name;
        console.log(spec.slug + ": " + message);
      }
    }
  } finally {
    await browser.close();
  }
  if (failed) throw new Error("incomplete four-field shadow observation");

  const finish = new Date().toISOString();
  await writeFile(process.env.SHADOW_OBSERVATIONS, JSON.stringify({
    valuation_date: expectedDate,
    indices,
    browser_started_at: start,
    browser_finished_at: finish,
  }), { flag: "wx", mode: 0o600 });
  console.log("Four visible aggregate values verified " + finish);
  if (timed && finish >= cutoff) {
    throw new Error("four fields completed after the 19:50 Beijing target");
  }
}

module.exports = { pages, readPage };
if (require.main === module) {
  main().catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
