// Reuse the release's DOM checks and retain the three browser responses behind the PNG.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');

async function verify(source, url, directory) {
  const lib = name => require(path.resolve(source, 'experiments', name));
  const {browserModule, checkView, readView, viewport, until, digest, htmlPath} = lib('verify_overview.cjs');
  const {matchCharts} = lib('verify_service_trends.cjs');
  const {matchPanels} = lib('verify_incidents.cjs');
  const endpoints = new Map([
    ['/api/v1/services/summary', 'summary'], ['/api/v1/services/paymentservice/trends', 'trends'],
    ['/api/v1/incidents', 'incidents'],
  ]);
  const frames = {}, errors = [];
  let loads = 0;
  const browser = await browserModule().chromium.launch({channel:'chrome', headless:true});
  try {
    const page = await browser.newPage({viewport, deviceScaleFactor:1, timezoneId:'UTC'});
    page.on('pageerror', err => errors.push(err.message));
    page.on('framenavigated', frame => {if (frame === page.mainFrame()) loads++;});
    page.on('response', async res => {
      const u = new URL(res.url()), name = endpoints.get(u.pathname);
      if (!name || u.origin !== new URL(url).origin || u.search) return;
      const frame = {url:res.url(), method:res.request().method(), http_status:res.status()};
      frames[name] = frame;
      if (res.ok()) frame.body = await res.json().catch(() => null);
    });
    const doc = await page.goto(url);
    assert.equal(doc.status(), 200);
    const overviewSha = digest(await doc.body());
    assert.equal(overviewSha, digest(await fs.readFile(htmlPath)));
    await page.evaluate(() => document.fonts.ready);
    async function observe(after) {
      return until(async () => {
        const selected = {...frames};
        for (const name of endpoints.values()) {
          assert.equal(selected[name]?.method, 'GET'); assert.ok(selected[name].body);
        }
        const summary = selected.summary.body;
        assert.deepEqual(summary.counts, {UP:10, WARN:0, DOWN:0, UNKNOWN:0});
        for (const service of summary.services) {
          assert.ok(service.sample.ready_endpoints >= 1 && service.sample.probe_result === 'success');
          if (after) {
            const old = after.responses.summary.body.services.find(r => r.service_id === service.service_id);
            assert.notEqual(service.sample.sample_id, old.sample.sample_id);
            assert.ok(Date.parse(service.last_observed_at) > Date.parse(old.last_observed_at));
          }
        }
        const display = await readView(page);
        checkView(summary, display, true);
        const charts = await matchCharts(page, selected.trends.body, 'paymentservice', true);
        for (const chart of charts.charts) assert.ok(chart.bins.some(b => b.value !== null), chart.metric);
        const panels = await matchPanels(page, selected.incidents.body, '', true);
        assert.equal(selected.incidents.body.open_count, 0);
        const captured_at = new Date().toISOString();
        const png = after && await page.screenshot();
        for (const name of endpoints.values()) assert.equal(frames[name], selected[name]);
        return {captured_at, responses:selected, display, charts, panels, png};
      }, 90000);
    }
    const first = await observe(null);
    const second = await observe(first);
    assert.equal(loads, 1); assert.deepEqual(errors, []);
    const {png, ...last} = second;
    assert.equal(png.readUInt32BE(16), 1440); assert.equal(png.readUInt32BE(20), 900);
    const result = {source:'live kind cluster, same-tab requests and rendered DOM', url, loads,
      browser:browser.version(), viewport, overview_sha256:overviewSha, png_sha256:digest(png),
      first_observation:{captured_at:first.captured_at, summary:first.responses.summary}, last_observation:last};
    await fs.writeFile(path.join(directory,'overview.png'), png);
    await fs.writeFile(path.join(directory,'capture.json'), JSON.stringify(result,null,2)+'\n');
  } finally {await browser.close();}
}
verify(...process.argv.slice(2)).catch(e => {console.error(e); process.exitCode=1;});
