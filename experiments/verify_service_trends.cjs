// Run from the repo root with --synthetic or --url ORIGIN --out NEW_DIRECTORY.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {parseArgs} = require('node:util');
const {emptyIncidents, browserModule, fixture, trendFixture, readView, checkView, until, htmlPath, viewport, digest} = require('./verify_overview.cjs');
const metrics = ['cpu_cores', 'memory_mib', 'p95_ms', 'timeout_count'];
const api = '/api/v1/services/summary';
const endpoint = id => '/api/v1/services/' + id + '/trends';
function checkContract(data, id) {
  assert.equal(data.service_id, id);
  assert.equal(data.bucket_seconds, 60);
  assert.equal(data.buckets.length, 15);
  assert.equal(data.buckets[0].start, data.window_start);
  assert.equal(data.buckets[14].end, data.window_end);
  for (const [i, bucket] of data.buckets.entries()) {
    if (i) assert.equal(bucket.start, data.buckets[i - 1].end);
    assert.equal(Date.parse(bucket.end) - Date.parse(bucket.start), 60000);
    assert.ok(Number.isInteger(bucket.attempt_count) && bucket.attempt_count >= 0);
    for (const metric of metrics) {
      assert.ok(bucket[metric] === null || (Number.isFinite(bucket[metric]) && bucket[metric] >= 0), metric);
    }
    if (bucket.attempt_count === 0) {
      assert.equal(bucket.p95_ms, null);
      assert.equal(bucket.timeout_count, null);
    } else {
      assert.ok(Number.isInteger(bucket.timeout_count) && bucket.timeout_count <= bucket.attempt_count);
      if (bucket.timeout_count === bucket.attempt_count) assert.equal(bucket.p95_ms, null);
    }
  }
}
async function live(page, origin, out) {
  const route = new URL('/', origin);
  const frames = new Map();
  page.on('response', async response => {
    const key = new URL(response.url()).pathname;
    if (key !== api && !key.endsWith('/trends')) return;
    if (!response.ok() || response.request().method() !== 'GET') return;
    const data = await response.json().catch(() => null);
    if (data) frames.set(key, {data, url:response.url(), read_at:new Date().toISOString()});
  });
  const document = await page.goto(route.href);
  assert.equal(document.status(), 200);
  const htmlSha = digest(await document.body());
  assert.equal(htmlSha, digest(await fs.readFile(htmlPath)), 'deployed HTML differs from the workspace');
  await page.evaluate(() => document.fonts.ready);
  const scene = id => until(async () => {
    const summary = frames.get(api), trends = frames.get(endpoint(id));
    assert.ok(summary && trends, 'waiting for ' + id);
    const overview = await readView(page);
    checkView(summary.data, overview, true);
    const charts = await matchCharts(page, trends.data, id, true);
    assert.equal(summary, frames.get(api));
    assert.equal(trends, frames.get(endpoint(id)));
    return {summary, trends, overview, charts};
  });
  const initialId = await currentService(page);
  const initial = await scene(initialId);
  const id = initialId === 'paymentservice' ? 'frontend' : 'paymentservice';
  await selectService(page, id);
  const selected = await scene(id);
  const capture = await until(async () => {
    const frame = await scene(id);
    assert.ok(Date.parse(frame.trends.data.window_end) > Date.parse(selected.trends.data.window_end), 'waiting for automatic update');
    const captured_at = new Date().toISOString();
    const png = await page.screenshot({fullPage:false});
    assert.deepEqual(frame, await scene(id), 'dashboard updated during capture');
    return {captured_at,png,frame};
  }, 25000);
  const data = {source:'live E5 cluster', url:route.href, viewport, browser:page.context().browser().version(),
    captured_at:capture.captured_at, overview_sha256:htmlSha, png_sha256:digest(capture.png),
    initial, selected, captured:capture.frame};
  await fs.mkdir(path.dirname(out), {recursive:true});
  const staging = await fs.mkdtemp(path.join(path.dirname(out), '.trends-'));
  try {
    await fs.writeFile(path.join(staging, 'trends.png'), capture.png);
    await fs.writeFile(path.join(staging, 'capture.json'), JSON.stringify(data, null, 2) + '\n');
    await fs.rename(staging, out);
  } finally {
    await fs.rm(staging, {recursive:true, force:true});
  }
  console.log(JSON.stringify({source:data.source, initial:initialId, selected:id,
    counts:capture.frame.summary.data.counts, window_end:capture.frame.trends.data.window_end, out}));
}
async function synthetic(page) {
  const summary = fixture(['UP','UP','WARN','DOWN','UNKNOWN','UP','WARN','UNKNOWN','UP','UNKNOWN']);
  const html = await fs.readFile(htmlPath);
  const fixedStart = Date.now() - 900000;
  const dataFor = id => trendFixture(id, fixedStart);
  let heldId, held, holdPending, release, failing;
  await page.route('**/*', async route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname === '/') return route.fulfill({contentType:'text/html; charset=UTF-8',body:html});
    if (pathname === '/api/v1/incidents') return route.fulfill({json:emptyIncidents()});
    if (pathname === api) return route.fulfill({json:summary});
    const match = pathname.match(/^\/api\/v1\/services\/([a-z]+)\/trends$/);
    if (!match) return route.abort();
    const id = match[1];
    if (id === heldId && !held) {
      held = true;
      holdPending = new Promise(resolve => { release = resolve; });
      await holdPending;
    }
    if (id === failing) return route.fulfill({status:503, json:{detail:'fixture unavailable'}});
    return route.fulfill({json:dataFor(id)});
  });
  await page.goto('http://trends.test/');
  const first = await currentService(page);
  const match = (id, desktop = true) => until(() => matchCharts(page, dataFor(id), id, desktop));
  await match(first);
  await page.locator('#trend-values').click();
  const detail = await page.locator('#trend-detail tbody tr').evaluateAll(rows => rows.map(row =>
    Array.from(row.cells).slice(1).map(cell => cell.innerText)));
  assert.deepEqual(detail, dataFor(first).buckets.map(bucket =>
    [...metrics, 'attempt_count'].map(key => String(bucket[key] ?? '—'))));
  await page.locator('#trend-detail button').click();
  heldId = first === 'cartservice' ? 'adservice' : 'cartservice';
  const last = first === 'checkoutservice' ? 'emailservice' : 'checkoutservice';
  await page.getByRole('button', {name:heldId + ' 추이 선택', exact:true}).click();
  await until(() => assert.equal(held,true));
  await selectService(page, last);
  try { await match(last); } finally { release(); }
  await page.waitForLoadState('networkidle');
  await match(last);
  failing = 'shippingservice';
  await selectService(page, failing);
  await until(() => checkFailedCharts(page));
  checkView(summary, await readView(page), true);
  failing = null;
  await match('shippingservice');
  await page.setViewportSize({width:360, height:800});
  await match('shippingservice', false);
  await page.getByRole('button',{name:'emailservice 추이 선택',exact:true}).click();
  await match('emailservice', false);
  const mobileSelector = await page.locator('#trend-service').boundingBox();
  assert.ok(mobileSelector.y >= 0 && mobileSelector.y + mobileSelector.height <= 800);
  checkView(summary, await readView(page), false);
  console.log(JSON.stringify({source:'synthetic', first, delayed:heldId, last, recovered:'shippingservice',
    mobile_width:360, checked_metrics:metrics, buckets:15}));
}
async function main() {
  const {values} = parseArgs({options:{synthetic:{type:'boolean'}, url:{type:'string'}, out:{type:'string'}}});
  assert.ok(values.synthetic ? !values.url : values.url && values.out, 'choose --synthetic or --url ORIGIN --out NEW_DIRECTORY');
  const browser = await browserModule().chromium.launch({channel:'chrome', headless:true});
  try {
    const page = await browser.newPage({viewport, deviceScaleFactor:1, timezoneId:'Asia/Seoul'});
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    if (values.synthetic) await synthetic(page);
    else await live(page, values.url, values.out);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
}
const units = {cpu_cores:'cores', memory_mib:'MiB', p95_ms:'ms', timeout_count:'건'};
async function currentService(page) {
  return page.locator('#trend-service').inputValue();
}
async function selectService(page, id) {
  await page.locator('#trend-service').selectOption(id);
}
async function matchCharts(page, data, id, desktop) {
  checkContract(data, id);
  const view = await page.evaluate(() => {
    const section = document.querySelector('#trends');
    const figures = Array.from(section.querySelectorAll('figure'), figure => {
      const rect = figure.getBoundingClientRect();
      const bins = Array.from(figure.querySelectorAll('.bin'), bin => {
        const value = bin.dataset.value;
        const height = bin.querySelector('i')?.getBoundingClientRect().height ?? 0;
        return {value:value === '' ? null : Number(value), height, title:bin.title};
      });
      return {metric:figure.dataset.metric, caption:figure.querySelector('figcaption strong').innerText,
        current:figure.querySelector('figcaption span').innerText,
        bounds:{top:rect.top,bottom:rect.bottom,left:rect.left,right:rect.right},
        plot_height:figure.querySelector('.bin')?.getBoundingClientRect().height ?? 0, bins};
    });
    return {service:document.querySelector('#trend-service').value, phase:section.dataset.phase,
      pressed:Array.from(document.querySelectorAll('.pick[aria-pressed="true"]'), button => button.innerText),
      window:document.querySelector('#trend-window').innerText, charts:figures,
      width:innerWidth,height:innerHeight,scrollWidth:document.documentElement.scrollWidth};
  });
  assert.equal(view.service, id);
  assert.deepEqual(view.pressed, [id]);
  assert.equal(view.phase, 'ready');
  const hhmmss = iso => new Date(iso).toISOString().slice(11,19);
  assert.ok(view.window.includes(hhmmss(data.window_start)) && view.window.includes(hhmmss(data.window_end)));
  assert.equal(view.width, view.scrollWidth);
  assert.deepEqual(view.charts.map(chart => chart.metric).sort(), [...metrics].sort());
  for (const {metric, bounds, caption, bins, current, plot_height} of view.charts) {
    assert.ok(caption.includes(units[metric]));
    assert.ok(bounds.right > bounds.left && bounds.left >= 0 && bounds.right <= view.width, metric);
    assert.ok(bounds.bottom > bounds.top && (!desktop || (bounds.top >= 0 && bounds.bottom <= view.height)), metric);
    assert.deepEqual(bins.map(bin => bin.value), data.buckets.map(bucket => bucket[metric]));
    const maximum = Math.max(...bins.map(bin => bin.value ?? 0));
    const last = data.buckets.at(-1)[metric];
    const formatted = last === null ? '—' : new Intl.NumberFormat('ko-KR',{maximumSignificantDigits:4}).format(last);
    assert.ok(current.endsWith(formatted), 'wrong most recent value for ' + metric);
    for (const [i, bin] of bins.entries()) {
      if (bin.value > 0) {
        const expectedHeight = Math.max(1, plot_height * bin.value / maximum);
        assert.ok(Math.abs(bin.height - expectedHeight) < 1, metric + ': bar height differs from value');
      }
      assert.equal(bin.height > 0, bin.value !== null, metric + ': null must be blank; zero must be visible');
      assert.ok(bin.title.includes(hhmmss(data.buckets[i].start)));
      assert.ok(bin.title.includes(bin.value === null ? '값 없음' : bin.value + ' ' + units[metric]));
    }
  }
  return view;
}
async function checkFailedCharts(page) {
  assert.match(await page.locator('#trend-window').innerText(), /조회 실패/);
  assert.equal(await page.locator('#trend-charts .bin').count(), 0);
  assert.ok(await page.locator('#trend-values').isDisabled());
}

module.exports = {matchCharts};
if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
