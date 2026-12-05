const { writeFile } = require("node:fs/promises");

const pages = [
  { slug: "zz1000-pb", index: "中证1000", field: "pb_aggregate", code: "000852" },
  { slug: "zz1000-ttm-lyr", index: "中证1000", field: "pe_aggregate_ttm", code: "000852" },
  { slug: "zz500-pb", index: "中证500", field: "pb_aggregate", code: "000905" },
  { slug: "zz500-ttm-lyr", index: "中证500", field: "pe_aggregate_ttm", code: "000905" },
];

async function readPage(browser, spec, expectedDate) {
  const page = await browser.newPage({ locale: "zh-CN" });
  try {
    const url = "https://legulegu.com/stockdata/" + spec.slug;
    const response = await page.goto(url, { waitUntil: "domcontentloaded", timeout: 22000 });
    const status = response?.status() ?? 0;
    if (status !== 200 || page.url() !== url) {
      throw new Error("unexpected HTTP or destination (" + status + ")");
    }

    const isPB = spec.field === "pb_aggregate";
    const title = spec.index + (isPB ? "市净率走势图" : "市盈率走势图");
    await page.getByRole("heading", { name: title, exact: true }).waitFor({ timeout: 8000 });
    const dateWidget = page.locator(".data-view-head-updated-time").filter({ visible: true });
    const date = (await dateWidget.innerText({ timeout: 8000 })).trim();
    if (date !== expectedDate) throw new Error("visible date " + date + " instead of " + expectedDate);

    const metric = isPB ? "市净率" : "滚动市盈率";
    if (!isPB) await page.getByRole("button", { name: metric, exact: true }).click({ timeout: 8000 });
    const header = page.getByRole("columnheader", { name: metric, exact: true });
    const table = page.getByRole("table").filter({ has: header, visible: true });
    await table.waitFor({ timeout: 8000 });

    const headers = (await table.getByRole("columnheader").allTextContents()).map((label) => label.trim());
    const row = table.getByRole("row").filter({
      has: page.getByRole("cell", { name: /^当前值\s*\|\s*百分位$/ }),
    });
    const cells = row.getByRole("cell");
    if (await row.count() !== 1 || await cells.count() !== headers.length ||
        headers.filter((label) => label === metric).length !== 1) {
      throw new Error("visible aggregate table or column is ambiguous");
    }
    const cell = (await cells.nth(headers.indexOf(metric)).innerText()).normalize("NFKC").trim();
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
  if (!["preflight:2026-12-04", "scheduled:2026-12-07"].includes(mode + ":" + expectedDate)) {
    throw new Error("unknown shadow mode/date");
  }
  const start = new Date().toISOString();
  if (mode === "scheduled" && (start < "2026-12-07T11:30:00.000Z" || start >= "2026-12-07T11:50:00.000Z")) {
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
        const observation = await readPage(browser, spec, expectedDate);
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
  if (mode === "scheduled" && finish >= "2026-12-07T11:50:00.000Z") {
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
