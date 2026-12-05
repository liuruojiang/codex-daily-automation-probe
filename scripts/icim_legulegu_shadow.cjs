const { writeFile } = require("node:fs/promises");

const pages = [
  { slug: "zz1000-pb", index: "中证1000", field: "pb_aggregate", code: "000852" },
  { slug: "zz1000-ttm-lyr", index: "中证1000", field: "pe_aggregate_ttm", code: "000852" },
  { slug: "zz500-pb", index: "中证500", field: "pb_aggregate", code: "000905" },
  { slug: "zz500-ttm-lyr", index: "中证500", field: "pe_aggregate_ttm", code: "000905" },
];

function visibleHeadline(spec, text) {
  const label = spec.field === "pb_aggregate" ? "市净率" : /滚动市盈率\s*\(\s*TTM\s*\)/.source;
  const expression = new RegExp(
    /(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日\s*\|?\s*/.source +
    spec.index + /\s*/.source + label +
    /\s*[:：]?\s*([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?![\d.,])/.source,
    "igu",
  );
  const matches = [...text.normalize("NFKC").matchAll(expression)];
  if (!matches.length) return null;

  const observations = matches.map((match) => ({
    date: [match[1], match[2].padStart(2, "0"), match[3].padStart(2, "0")].join("-"),
    value: Number(match[4].replaceAll(",", "")),
  }));
  const first = observations[0];
  if (!observations.every(({ date, value }) => date === first.date && value === first.value)) {
    throw new Error("ambiguous visible index headline");
  }
  if (!Number.isFinite(first.value) || first.value <= 0) {
    throw new Error("non-positive or invalid visible value");
  }
  return first;
}

async function readPage(browser, spec, expectedDate) {
  const page = await browser.newPage({ locale: "zh-CN" });
  try {
    const url = "https://legulegu.com/stockdata/" + spec.slug;
    const response = await page.goto(url, { waitUntil: "domcontentloaded", timeout: 22000 });
    const status = response?.status() ?? 0;
    if (status !== 200 || page.url() !== url) {
      throw new Error("unexpected HTTP or destination (" + status + ")");
    }
    const body = page.locator("body");
    const readHeadline = async () => visibleHeadline(spec, await body.innerText({ timeout: 6000 }));
    let observation = await readHeadline();
    if (!observation && spec.field === "pe_aggregate_ttm") {
      const rollingOption = page.getByText("滚动市盈率", { exact: true }).filter({ visible: true });
      if (await rollingOption.count() === 1) await rollingOption.click({ timeout: 3000 });
    }

    const deadline = Date.now() + 8500;
    while (!observation && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 300));
      observation = await readHeadline();
    }
    if (!observation) throw new Error("visible aggregate headline missing");
    if (observation.date !== expectedDate) {
      throw new Error("visible date " + observation.date + " instead of " + expectedDate);
    }
    return { ...observation, status };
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

module.exports = { pages, visibleHeadline };
if (require.main === module) {
  main().catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
