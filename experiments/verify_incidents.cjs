// node experiments/verify_incidents.cjs --synthetic
// node experiments/verify_incidents.cjs --url http://127.0.0.1:PORT --out NEW_DIRECTORY
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {parseArgs} = require('node:util');
const {browserModule, fixture, trendFixture, readView, checkView, until, htmlPath, viewport, digest} = require('./verify_overview.cjs');
const {matchCharts} = require('./verify_service_trends.cjs');
const resource = '/api/v1/incidents';
const summaryPath = '/api/v1/services/summary';
const trendPath = '/api/v1/services/paymentservice/trends';

function checkContract(data, filter) {
  const now = Date.parse(data.generated_at);
  assert.ok(Number.isFinite(now));
  assert.equal(data.open.length, data.open_count);
  assert.ok(Number.isInteger(data.recovered_count) && data.recovered_count >= 0);
  assert.equal(data.recent_recovered.length, Math.min(10, data.recovered_count));
  const seen = new Set();
  for (const [key, time] of [['open','opened_at'],['recent_recovered','recovered_at']]) {
    let previous = Infinity;
    for (const row of data[key]) {
      assert.ok(row.event_id && !seen.has(row.event_id), 'duplicate event: ' + row.event_id);
      seen.add(row.event_id);
      assert.ok(row.target && row.kind && row.rule_version);
      assert.ok(Array.isArray(row.service_ids));
      if (filter) assert.equal(row.kind, filter);
      assert.ok(['CRITICAL','WARNING'].includes(row.severity));
      const stamp = Date.parse(row[time]);
      assert.ok(stamp <= previous && stamp <= now);
      previous = stamp;
      if (key === 'open') {
        assert.equal(row.recovered_at, null);
        assert.equal(row.recovery, null);
      } else {
        assert.ok(stamp >= Date.parse(row.opened_at) && stamp >= now - 7 * 86400000);
        assert.ok(row.recovery);
      }
      for (const phase of [row.opening, ...(row.recovery ? [row.recovery] : [])]) {
        assert.ok(typeof phase.summary === 'string' && phase.summary.trim());
        assert.ok(Array.isArray(phase.sample_ids));
        assert.equal(new Set(phase.sample_ids).size, phase.sample_ids.length);
      }
    }
  }
}
function makeFixtures() {
  const stamp = seconds => new Date(Date.now() - seconds * 1000).toISOString();
  const availability = {event_id:'fixture-av-120', kind:'availability', severity:'CRITICAL', target:'paymentservice',
    service_ids:['paymentservice'], opened_at:stamp(90), recovered_at:null, rule_version:'payment-down-v1',
    opening:{summary:'Ready 0개, TCP 점검 실패 3회 연속',sample_ids:[101,103,105]}, recovery:null};
  const recovered = {...availability, recovered_at:stamp(5),
    recovery:{summary:'Ready 1개, TCP 점검 성공 2회 연속',sample_ids:[108,110]}};
  const other = {event_id:'fixture-node-older', kind:'node', severity:'WARNING',
    target:'fixture-worker-' + 'longhost'.repeat(16), service_ids:['checkoutservice'],
    opened_at:stamp(100), recovered_at:stamp(20), rule_version:'heartbeat-v1',
    opening:{summary:'원표본 결측 · 마지막 유효 Heartbeat 이후 20초',sample_ids:[]},
    recovery:{summary:'유효 Heartbeat 2회 연속',sample_ids:[207,209]}};
  return {availability,recovered,other};
}
function frame(open, recent) {
  return {generated_at:new Date().toISOString(),open_count:open.length,recovered_count:recent.length,
    open, recent_recovered:recent};
}
async function synthetic(page) {
  const {availability,recovered,other} = makeFixtures();
  const summary = fixture(Array(10).fill('UP')), trends = trendFixture('paymentservice');
  const frontend = trendFixture('frontend');
  const html = await fs.readFile(htmlPath);
  let all = frame([availability],[other]);
  let filtered = frame([availability],[]);
  let held, release, holdAll = false, failFiltered = false;
  const requests = [];
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/') return route.fulfill({contentType:'text/html; charset=UTF-8',body:html});
    if (url.pathname === summaryPath) return route.fulfill({json:summary});
    if (url.pathname === trendPath) return route.fulfill({json:trends});
    if (url.pathname === '/api/v1/services/frontend/trends') return route.fulfill({json:frontend});
    if (url.pathname !== resource) return route.abort();
    const kind = url.searchParams.get('kind');
    assert.ok(kind === null || kind === 'availability');
    const body = kind ? filtered : all;
    requests.push(kind ?? 'all');
    if (!kind && holdAll) {
      holdAll = false;
      held = true;
      await new Promise(resolve => { release = resolve; });
    }
    if (kind && failFiltered) return route.fulfill({status:503, json:{detail:'fixture unavailable'}});
    return route.fulfill({json:body});
  });
  await page.goto('http://incidents.test/');
  const show = (data, filter, desktop = true) => until(() => matchPanels(page, data, filter, desktop));
  await show(all, '');
  await checkList(page, 'open', all.open);
  await checkList(page, 'recovered', all.recent_recovered);
  checkView(summary, await readView(page), true);
  await matchCharts(page,trends,'paymentservice',true);
  all = frame([], [recovered,other]);
  filtered = frame([], [recovered]);
  await show(all, '');
  await checkList(page,'recovered',all.recent_recovered);
  await changeFilter(page,'availability');
  await show(filtered, 'availability');
  await page.locator('#trend-service').selectOption('frontend');
  await until(() => matchCharts(page,frontend,'frontend',true));
  await show(filtered,'availability');
  // Hold the previous "all" request while a new filtered request completes.
  holdAll = true;
  await changeFilter(page,'');
  await until(() => assert.ok(held));
  assert.equal(await page.locator('#incidents').getAttribute('data-phase'), 'loading');
  assert.equal(await page.locator('#incidents .incident-entry').count(), 0);
  await changeFilter(page,'availability');
  try { await show(filtered,'availability'); } finally { release(); }
  await page.waitForLoadState('networkidle');
  await show(filtered,'availability');
  failFiltered = true;
  await until(() => checkFailed(page));
  await matchCharts(page,frontend,'frontend',true);
  checkView(summary,await readView(page),true);
  filtered = frame([],[]);
  failFiltered = false;
  await show(filtered, 'availability');
  await changeFilter(page,'');
  await show(all, '');
  await page.setViewportSize({width:360,height:800});
  await show(all,'',false);
  await checkList(page,'recovered',all.recent_recovered);
  console.log(JSON.stringify({source:'synthetic browser',same_event:recovered.event_id,
    recovered_evidence:recovered.recovery, requests, mobile_width:360}));
}
async function changeFilter(page, kind) {
  await page.getByLabel('서비스 중단만').setChecked(kind === 'availability');
}
function displayedFields(entry) {
  return Object.fromEntries(Array.from(entry.querySelectorAll('[data-field]'), el => [
    el.dataset.field, el.tagName === 'TIME' ? {utc:el.dateTime,text:el.innerText} : el.innerText.trim()
  ]));
}
function checkFields(fields, event, detail) {
  for (const key of ['target','severity','event_id']) assert.equal(fields[key], event[key]);
  for (const key of ['opened_at','recovered_at']) {
    if (event[key]) {
      assert.equal(fields[key].utc, event[key]);
      assert.ok(fields[key].text.includes(new Date(event[key]).toISOString().slice(0,19).replace('T',' ')));
    } else assert.equal(fields[key], undefined);
  }
  for (const key of ['opening','recovery']) {
    if (!event[key] || (!detail && event.recovered_at && key === 'opening')) continue;
    assert.equal(fields[key], event[key].summary.trim());
    if (detail) assert.equal(fields[key + '_sample_ids'], event[key].sample_ids.join(', ') || '기록 없음');
  }
}
async function matchPanels(page, data, filter, desktop) {
  checkContract(data, filter);
  assert.equal(await page.locator('#incidents').getAttribute('data-phase'), 'ready');
  assert.equal(await page.getByLabel('서비스 중단만').isChecked(), Boolean(filter));
  assert.equal(await page.locator('#incident-asof time').getAttribute('datetime'), data.generated_at);
  const dimensions = await page.evaluate(() => ({width:innerWidth,height:innerHeight,
    document:document.documentElement.scrollWidth,scrollY}));
  assert.equal(dimensions.width, dimensions.document);
  if (desktop) assert.equal(dimensions.scrollY, 0);
  const panels = {};
  for (const [group,list,count] of [['open',data.open,data.open_count],['recovered',data.recent_recovered,data.recovered_count]]) {
    const panel = page.locator('#incident-' + group);
    assert.equal(await panel.locator('.incident-count').innerText(), count + '건');
    const bounds = await panel.boundingBox();
    assert.ok(bounds.width > 0 && bounds.height > 0 && bounds.x >= 0 && bounds.x+bounds.width <= dimensions.width);
    if (desktop) assert.ok(bounds.y >= 0 && bounds.y+bounds.height <= dimensions.height, group + ' panel outside viewport');
    const entry = panel.locator('.incident-preview article');
    assert.equal(await entry.count(), Number(list.length > 0));
    let fields = null;
    if (list.length) {
      fields = await entry.evaluate(displayedFields);
      checkFields(fields,list[0],false);
      assert.ok(await panel.locator('button').isEnabled());
    } else {
      assert.match(await panel.locator('.incident-empty').innerText(), /없습니다/);
      assert.ok(await panel.locator('button').isDisabled());
    }
    panels[group] = {count,bounds,fields};
  }
  return panels;
}
async function checkList(page, group, events, screenshot) {
  const dialog = page.locator('#incident-detail');
  await page.locator('#incident-' + group + ' .incident-more').click();
  try {
    assert.ok(await dialog.isVisible());
    const entries = dialog.locator('.incident-entry');
    assert.equal(await entries.count(), events.length);
    const rows = [];
    for (const [index,event] of events.entries()) {
      const entry = entries.nth(index);
      const fields = await entry.evaluate(displayedFields);
      checkFields(fields,event,true);
      const text = await entry.innerText();
      for (const value of [event.rule_version, ...event.service_ids]) assert.ok(text.includes(value));
      rows.push(fields);
    }
    const fits = await dialog.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().width <= innerWidth);
    assert.ok(fits, 'horizontal overflow in incident detail');
    return {rows,png:screenshot ? await page.screenshot() : null};
  } finally { await dialog.locator('form button').click(); }
}
async function checkFailed(page) {
  assert.equal(await page.locator('#incidents').getAttribute('data-phase'), 'failed');
  assert.deepEqual(await page.locator('.incident-count').allInnerTexts(), ['—','—']);
  const messages = await page.locator('#incidents .incident-empty').allInnerTexts();
  assert.equal(messages.length,2);
  assert.ok(messages.every(text => text.includes('조회 실패')));
}
async function live(page, origin, out) {
  const url = new URL('/', origin).href;
  const frames = new Map();
  page.on('response', async res => {
    const location = new URL(res.url());
    if (![resource,summaryPath,trendPath].includes(location.pathname) || !res.ok() || res.request().method() !== 'GET') return;
    const data = await res.json().catch(() => null);
    if (data) frames.set(location.pathname + location.search, data);
  });
  const doc = await page.goto(url);
  assert.equal(doc.status(),200);
  const served = digest(await doc.body());
  assert.equal(served,digest(await fs.readFile(htmlPath)));
  await page.evaluate(() => document.fonts.ready);
  async function capture(filter) {
    const key = resource + (filter ? '?kind=availability' : '');
    return until(async () => {
      const incidents = frames.get(key), summary = frames.get(summaryPath), trends = frames.get(trendPath);
      assert.ok(incidents && summary && trends);
      const panels = await matchPanels(page,incidents,filter,true);
      const overview = await readView(page);
      checkView(summary,overview,true);
      const charts = await matchCharts(page,trends,'paymentservice',true);
      const captured_at = new Date().toISOString();
      const png = await page.screenshot();
      assert.equal(incidents, frames.get(key));
      assert.equal(summary, frames.get(summaryPath));
      assert.equal(trends, frames.get(trendPath));
      assert.deepEqual(await matchPanels(page,incidents,filter,true), panels);
      return {png, data:{captured_at, path:key, incidents, summary, trends, panels, overview, charts, png_sha256:digest(png)}};
    });
  }
  const all = await capture('');
  await changeFilter(page,'availability');
  const service = await capture('availability');
  const cases = service.data.incidents.recent_recovered;
  assert.ok(cases.length > 0,'deployment has no recovered availability event to document');
  const details = await checkList(page,'recovered',cases,true);
  const proof = [];
  for (const event of cases) proof.push(await sampleProof(page,url,event));
  const generalEvent = all.data.incidents.recent_recovered[0];
  const nodeProof = generalEvent?.kind === 'node' ? await referenceEvent(page,url,'node-state',generalEvent) : null;
  if (nodeProof) {
    assert.deepEqual(nodeProof.event.opening_sample_ids, generalEvent.opening.sample_ids);
    assert.deepEqual(nodeProof.event.recovery_sample_ids, generalEvent.recovery.sample_ids);
  }
  const metadata = {source:'deployed E5 cluster, browser GET', url, viewport, browser:page.context().browser().version(),
    html_sha256:served, all:all.data, availability:service.data, detail:details.rows,
    detail_png_sha256:digest(details.png), sample_proofs:proof, node_proof:nodeProof};
  await fs.mkdir(path.dirname(out),{recursive:true});
  const staging = await fs.mkdtemp(path.join(path.dirname(out),'.incidents-'));
  try {
    await fs.writeFile(path.join(staging,'all.png'),all.png);
    await fs.writeFile(path.join(staging,'availability.png'),service.png);
    await fs.writeFile(path.join(staging,'availability-detail.png'),details.png);
    await fs.writeFile(path.join(staging,'capture.json'),JSON.stringify(metadata,null,2)+'\n');
    await fs.rename(staging,out);
  } finally { await fs.rm(staging,{recursive:true,force:true}); }
  console.log(JSON.stringify({out,open:all.data.incidents.open_count,recovered:all.data.incidents.recovered_count,
    availability_recovered:service.data.incidents.recovered_count,event_ids:proof.map(row => row.event_id)}));
}
async function referenceEvent(page, origin, api, event) {
  const route = '/api/v1/' + api;
  const response = await page.request.get(new URL(route,origin).href);
  assert.equal(response.status(),200);
  const stored = (await response.json()).events.find(row => row.event_id === event.event_id);
  assert.ok(stored, 'missing original event ' + event.event_id);
  for (const field of ['opened_at','recovered_at','severity']) assert.equal(stored[field],event[field]);
  return {route,event:stored};
}
async function sampleProof(page, origin, event) {
  const service = event.service_ids[0];
  const proof = {service, event_id:event.event_id};
  for (const [phase,expected] of [['opening',3],['recovery',2]]) {
    const refs = event[phase].sample_ids;
    const samples = [];
    for (const id of refs) {
      const route = '/api/v1/services/' + encodeURIComponent(service) + '/samples/' + encodeURIComponent(id);
      const response = await page.request.get(new URL(route,origin).href);
      if (response.status() === 404) {
        assert.ok(event[phase].summary.includes('결측'));
        samples.push({route,http_status:404});
        continue;
      }
      assert.equal(response.status(),200);
      const sample = await response.json();
      assert.equal(sample.sample_id,id);
      assert.equal(sample.service_id,service);
      assert.equal(sample.source_id,'payment-probe');
      assert.equal(sample.voted,1);
      assert.ok(event[phase].summary.includes('Ready ' + sample.ready_endpoints + ' / ' + sample.probe_result));
      if (phase === 'opening') {
        assert.equal(sample.ready_endpoints,0);
        assert.ok(['error','timeout'].includes(sample.probe_result));
      } else {
        assert.ok(sample.ready_endpoints >= 1);
        assert.equal(sample.probe_result,'success');
      }
      samples.push({route,http_status:200,sample});
    }
    const confirmed = samples.filter(r => r.sample);
    if (confirmed.length === expected) {
      const slots = confirmed.map(r => Math.floor(Date.parse(r.sample.observed_at) / 5000));
      assert.ok(slots.every((s,i) => i === 0 || s === slots[i-1]+1));
    } else assert.ok(event[phase].summary.includes('결측'));
    proof[phase] = samples;
  }
  if (service === 'paymentservice') proof.original = await referenceEvent(page,origin,'payment-state',event);
  return proof;
}
async function main() {
  const {values} = parseArgs({options:{synthetic:{type:'boolean'},url:{type:'string'},out:{type:'string'}}});
  assert.ok(values.synthetic ? !values.url : values.url && values.out, 'choose --synthetic or --url ORIGIN --out NEW_DIRECTORY');
  const browser = await browserModule().chromium.launch({channel:'chrome',headless:true});
  try {
    const page = await browser.newPage({viewport,deviceScaleFactor:1,timezoneId:'Asia/Seoul'});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    if (values.synthetic) await synthetic(page);
    else await live(page,values.url,values.out);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
}
module.exports = {matchPanels, sampleProof};
if (require.main === module) main().catch(error => {console.error(error); process.exitCode=1;});
