// From the repo root: node experiments/verify_overview.cjs --synthetic
// Live capture: node experiments/verify_overview.cjs --url http://127.0.0.1:PORT --out evidence/dashboard/overview-live-01
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {parseArgs} = require('node:util');
const {setTimeout: delay} = require('node:timers/promises');

const htmlPath = path.resolve(__dirname, '../src/dashboard/overview.html');
const apiPath = '/api/v1/services/summary';
const viewport = {width: 1440, height: 900};
const states = ['UP', 'WARN', 'DOWN', 'UNKNOWN'];
// Explicit target list from the PRD to detect additions, duplicates, and omissions.
const services = {
  frontend: 80, productcatalogservice: 3550, recommendationservice: 8080, adservice: 9555,
  cartservice: 7070, currencyservice: 7000, checkoutservice: 5050, paymentservice: 50051,
  shippingservice: 50051, emailservice: 5000,
};
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
function totals(statuses) {
  return Object.fromEntries(states.map(state => [state, statuses.filter(value => value === state).length]));
}
function fixture(statuses) {
  const now = new Date().toISOString();
  return {
    generated_at: now, window_start: new Date(Date.now() - 900000).toISOString(), window_end: now,
    counts: totals(statuses),
    services: Object.entries(services).map(([service_id, port], index) => {
      const status = statuses[index];
      const success = status === 'UP' || status === 'WARN';
      const method = service_id === 'frontend' ? 'http' : 'tcp';
      const source_id = 'payment-probe';
      const sample = status === 'UNKNOWN' ? null : {
        sample_id: index + 1, agent_id: 'fixture', boot_id: 'fixture-boot', seq: index + 1,
        source_id, service_id, observed_at: now, received_at: now, ready_endpoints: success ? 1 : 0,
        probe_result: success ? 'success' : 'error', latency_ms: success ? 5 : null,
      };
      return {service_id, method, port, source_id, status, reason: '합성 ' + status, sample,
        last_observed_at: sample?.observed_at ?? null, warnings: [],
        p95_ms: sample?.latency_ms ?? null, attempt_count: sample ? 1 : 0,
        success_count: Number(success), error_count: Number(status === 'DOWN'), timeout_count: 0,
        error_rate: sample ? Number(status === 'DOWN') : null};
    }),
  };
}
function emptyIncidents() {
  return {generated_at:new Date().toISOString(), open_count:0, recovered_count:0, open:[], recent_recovered:[]};
}
function trendFixture(service_id, start = Date.now() - 900000) {
  const offset = Object.keys(services).indexOf(service_id) + 1;
  const iso = index => new Date(start + 60000 * index).toISOString();
  return {service_id, window_start:iso(0), window_end:iso(15), bucket_seconds:60,
    buckets:Array.from({length:15}, (_, i) => {
      const missing = i === 4 || i === 14;
      const cpu = i === 2 ? null : i === 0 ? 0 : (i + offset)/100;
      const memory = i === 3 ? null : i === 1 ? 0 : 50 + i * offset;
      return {start:iso(i), end:iso(i + 1), cpu_cores:missing ? null : cpu,
        memory_mib:missing ? null : memory, p95_ms:missing || i === 8 ? null : i * offset,
        timeout_count:missing ? null : (i === 8 ? 12 : 0), attempt_count:missing ? 0 : 12};
    })};
}
function checkView(summary, view, checkBounds) {
  assert.deepEqual(summary.services.map(row => row.service_id).sort(), Object.keys(services).sort());
  const expected = Object.fromEntries(summary.services.map(row => [row.service_id, row.status]));
  assert.ok(Object.values(expected).every(status => states.includes(status)));
  assert.deepEqual(summary.counts, totals(Object.values(expected)));
  assert.equal(view.counts.length, states.length);
  assert.deepEqual(Object.fromEntries(view.counts.map(row => [row.status, row.count])), summary.counts);
  assert.equal(view.services.length, Object.keys(expected).length);
  assert.deepEqual(Object.fromEntries(view.services.map(row => [row.service_id, row.status])), expected);
  assert.deepEqual(Object.fromEntries(view.services.map(row => [row.service_id, row.observed_at])),
    Object.fromEntries(summary.services.map(row => [row.service_id, row.last_observed_at])));
  const generated = new Date(summary.generated_at).toISOString().replace('T', ' ').replace('Z', '');
  assert.equal(view.updated, '요약 기준 ' + generated + ' UTC');
  assert.equal(view.scrollWidth, view.width, 'horizontal overflow');
  if (checkBounds) {
    assert.equal(view.scrollY, 0);
    for (const {label, bounds} of [...view.counts, ...view.services]) {
      assert.ok(bounds && bounds.left >= 0 && bounds.right <= view.width && bounds.top >= 0 &&
        bounds.bottom <= view.height && bounds.width > 0 && bounds.height > 0, label + ' outside viewport');
    }
  }
}
async function until(check, timeout = 15000) {
  const end = Date.now() + timeout;
  while (true) {
    try { return await check(); }
    catch (err) { if (Date.now() >= end) throw err; }
    await delay(60);
  }
}
function browserModule() {
  try { return require('playwright'); }
  catch (error) {
    if (error.code !== 'MODULE_NOT_FOUND') throw error;
    return require(path.join(require('node:os').homedir(), '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'));
  }
}
async function live(browser, origin, out) {
  assert.ok(out, '--out is required for a live capture');
  const url = new URL('/', origin).href;
  const page = await browser.newPage({viewport, timezoneId: 'Asia/Seoul', deviceScaleFactor: 1});
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  const api = new URL(apiPath, url);
  let generation = 0, latest;
  page.on('response', async response => {
    if (response.url().split('?')[0] !== api.href) return;
    const current = ++generation;
    latest = null;
    if (!response.ok()) return;
    const summary = await response.json().catch(() => null);
    if (summary && generation === current) latest = {summary, http_status: response.status(),
      method: response.request().method(), url: response.url(), read_at: new Date().toISOString()};
  });
  const doc = await page.goto(url);
  assert.equal(doc.status(), 200);
  const htmlHash = digest(await doc.body());
  assert.equal(htmlHash, digest(await fs.readFile(htmlPath)), 'served overview differs from workspace');
  await page.evaluate(() => document.fonts.ready);
  const first = await until(async () => {
    const frame = latest;
    assert.ok(frame, 'waiting for first summary');
    const display = await readView(page);
    checkView(frame.summary, display, true);
    assert.equal(frame, latest);
    return {response:frame, display};
  });
  const captured = await until(async () => {
    const frame = latest;
    assert.ok(frame, 'browser has no summary response');
    assert.equal(frame.method, 'GET');
    assert.ok(Date.parse(frame.summary.generated_at) > Date.parse(first.response.summary.generated_at),
      'waiting for a new summary in the same page');
    const before = await readView(page);
    checkView(frame.summary, before, true);
    const timestamp = new Date().toISOString();
    const png = await page.screenshot({fullPage: false});
    const after = await readView(page);
    assert.equal(frame, latest, 'summary changed during capture');
    assert.deepEqual(before, after, 'dashboard changed during capture');
    return {timestamp, png, frame, after};
  });
  const routes = {};
  for (const [pathname, file] of [['/payment','index.html'], ['/resources','resources.html']]) {
    const link = page.locator('nav a[href="' + pathname + '"]');
    assert.ok(await link.isVisible(), 'missing navigation link ' + pathname);
    const response = await page.request.get(new URL(pathname, url).href);
    assert.equal(response.status(), 200);
    const served = digest(await response.body());
    assert.equal(served, digest(await fs.readFile(path.join(path.dirname(htmlPath), file))), pathname);
    routes[pathname] = {http_status:response.status(), sha256:served};
  }
  assert.deepEqual(errors, []);
  assert.equal(captured.png.readUInt32BE(16), viewport.width);
  assert.equal(captured.png.readUInt32BE(20), viewport.height);
  const metadata = {source: 'deployed E5 cluster, browser GET', page_url: page.url(),
    browser: browser.version(), viewport, captured_at: captured.timestamp,
    clock_sources: {captured_at:'browser host', read_at:'browser host', generated_at:'Collector VM'},
    overview_sha256: htmlHash, png_sha256: digest(captured.png),
    first_observation: first, response: captured.frame, display: captured.after, routes};
  // Publish both files together. Keep existing evidence if this CLI is retried.
  const parent = path.dirname(out);
  await fs.mkdir(parent, {recursive: true});
  const staging = await fs.mkdtemp(path.join(parent, '.overview-'));
  try {
    await fs.writeFile(path.join(staging, 'overview.png'), captured.png);
    await fs.writeFile(path.join(staging, 'capture.json'), JSON.stringify(metadata, null, 2) + '\n');
    await fs.rename(staging, out);
  } finally {
    await fs.rm(staging, {recursive: true, force: true});
  }
  console.log(JSON.stringify({source: metadata.source, captured_at: captured.timestamp,
    counts: captured.frame.summary.counts, services: captured.after.services.length, out}, null, 2));
}
async function main() {
  const {values} = parseArgs({options: {
    synthetic: {type: 'boolean'}, url: {type: 'string'}, out: {type: 'string'},
  }});
  assert.ok(Boolean(values.synthetic) !== Boolean(values.url), 'choose --synthetic or --url ORIGIN --out DIRECTORY');
  const browser = await browserModule().chromium.launch({channel: 'chrome', headless: true});
  try {
    if (values.synthetic) await synthetic(browser);
    else await live(browser, values.url, values.out);
  } finally {
    await browser.close();
  }
}
async function synthetic(browser) {
  const url = 'http://overview.test/';
  const statuses = ['UP', 'UP', 'WARN', 'DOWN', 'UNKNOWN', 'UP', 'WARN', 'UNKNOWN', 'UP', 'UNKNOWN'];
  const page = await browser.newPage({viewport, timezoneId: 'Asia/Seoul'});
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  const html = await fs.readFile(htmlPath);
  const requests = [];
  let next = fixture(statuses.map(() => 'UNKNOWN'));
  let documents = 0;
  await page.route('**/*', async route => {
    const request = route.request();
    const pathname = new URL(request.url()).pathname;
    if (request.isNavigationRequest() && pathname === '/') {
      documents++;
      await route.fulfill({contentType:'text/html; charset=UTF-8', body: html});
    } else if (pathname === '/api/v1/incidents') {
      await route.fulfill({json:emptyIncidents()});
    } else if (pathname === apiPath && request.method() === 'GET') {
      requests.push({at: new Date().toISOString(), status: next ? 200 : 503});
      await route.fulfill({status: next ? 200 : 503, json: next || {detail:'fixture unavailable'}});
    } else if (/^\/api\/v1\/services\/[a-z]+\/trends$/.test(pathname)) {
      await route.fulfill({json:trendFixture(pathname.split('/')[4])});
    } else {
      await route.abort();
    }
  });
  const show = (expected, screenFits) => until(async () => {
    const view = await readView(page);
    checkView(expected, view, screenFits);
    return view;
  });
  await page.goto(url);
  const unknown = await show(next, true);
  next = fixture(statuses);
  const mixed = await show(next, true);
  next = null;
  await until(async () => {
    assert.equal(requests.at(-1)?.status, 503);
    await checkDisconnected(page);
  });
  next = fixture([...statuses].reverse());
  const reconnected = await show(next, true);
  await checkConnected(page);
  await page.setViewportSize({width: 360, height: 800});
  const mobile = await show(next, false);
  assert.equal(mobile.width, 360);
  for (const row of [...mobile.counts, ...mobile.services]) {
    assert.ok(row.bounds.width > 0 && row.bounds.left >= 0 && row.bounds.right <= mobile.width,
      row.label + ' clipped horizontally');
  }
  assert.equal(documents, 1);
  assert.deepEqual(errors, []);
  const countMap = view => Object.fromEntries(view.counts.map(row => [row.status, row.count]));
  console.log(JSON.stringify({source:'synthetic browser fixtures', viewport, mixed:countMap(mixed),
    all_unknown:countMap(unknown), after_reconnection:countMap(reconnected), requests,
    page_loads:documents, mobile_width:mobile.width, mobile_scroll_width:mobile.scrollWidth}, null, 2));
}
async function readView(page) {
  return page.evaluate(() => {
    const items = selector => Array.from(document.querySelectorAll(selector));
    const boundsFor = (...nodes) => {
      for (const el of nodes) {
        if (!el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true})) throw Error('hidden label');
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) throw Error('empty label');
        // A scrollable panel can hide rows even if their boxes are inside the viewport.
        for (let parent = el.parentElement; parent && parent !== document.documentElement; parent = parent.parentElement) {
          const css = getComputedStyle(parent), clip = parent.getBoundingClientRect();
          if ((css.overflowX !== 'visible' && (rect.left < clip.left || rect.right > clip.right)) ||
              (css.overflowY !== 'visible' && (rect.top < clip.top || rect.bottom > clip.bottom))) {
            throw Error('clipped label ' + el.innerText);
          }
        }
      }
      const rects = nodes.map(el => el.getBoundingClientRect());
      const left = Math.min(...rects.map(r => r.left)), top = Math.min(...rects.map(r => r.top));
      const right = Math.max(...rects.map(r => r.right)), bottom = Math.max(...rects.map(r => r.bottom));
      return {left, top, right, bottom, width:right-left, height:bottom-top};
    };
    return {width: innerWidth, height: innerHeight, scrollY, scrollWidth: document.documentElement.scrollWidth,
      updated: document.querySelector('#updated').innerText,
      counts: items('#counts .counter').map(card => {
        const title = card.querySelector('span'), value = card.querySelector('strong');
        const label = title.innerText.trim();
        return {label, status:label.split(' ')[0], count:Number(value.innerText), bounds:boundsFor(title, value)};
      }),
      services: items('#services tr').map(row => {
        const name = row.querySelector('.service-name'), badge = row.querySelector('.pill');
        const label = badge.innerText.trim();
        return {service_id:name.innerText.trim(), status:label.split(' ')[0], label,
          observed_at:row.querySelector('time')?.getAttribute('datetime') || null, bounds:boundsFor(name, badge)};
      })};
  });
}
async function checkDisconnected(page) {
  assert.match(await page.locator('#feedback').innerText(), /조회 실패/);
  assert.match(await page.locator('#updated').innerText(), /마지막 성공/);
  assert.deepEqual(await page.locator('#counts strong').allInnerTexts(), Array(4).fill('—'));
  assert.deepEqual(await page.locator('#services .pill').allInnerTexts(), Array(10).fill('조회 실패'));
}
async function checkConnected(page) {
  assert.equal(await page.locator('#feedback').innerText(), '');
}

module.exports = {emptyIncidents, browserModule, fixture, trendFixture, readView, checkView, until, htmlPath, viewport, digest};
if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
