// Read-only E1 capture. A published stage PNG signals the separate experiment operator.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {parseArgs} = require('node:util');
const {setTimeout: delay} = require('node:timers/promises');
const {browserModule, checkView, readView, htmlPath, viewport, digest} = require('./verify_overview.cjs');
const {matchPanels} = require('./verify_incidents.cjs');
const {matchCharts} = require('./verify_service_trends.cjs');

const service = 'frontend';
const rule = 'cpu-overload-v1';
const endpoints = {
  summary: '/api/v1/services/summary',
  incidents: '/api/v1/incidents',
  trends: '/api/v1/services/frontend/trends',
};
const utc = () => new Date().toISOString();
const isTarget = r => r.namespace === 'boutique' && r.service_id === service && r.container_name === 'server';
const sameContainer = (a, b) => a.pod_uid === b.pod_uid && a.container_started_at === b.container_started_at;
const isCpuIncident = e => e.kind === 'cpu' && e.rule_version === rule && e.service_ids.includes(service);

function stageEvidence(stage, summary, incidents, cpu, scenes, replacement) {
  const frontend = summary.services.find(r => r.service_id === service);
  const active = stage === 'warn';
  assert.equal(frontend.status, active ? 'WARN' : 'UP');
  assert.ok(frontend.sample?.ready_endpoints >= 1 && frontend.sample.probe_result === 'success');
  const containers = cpu.containers.filter(isTarget);
  const events = cpu.events.filter(isTarget);
  if (stage === 'normal') {
    assert.ok(containers.length && containers.every(c => c.status === 'NORMAL' && c.cpu_limit_cores > 0 && Number.isFinite(c.utilization_pct)));
    assert.ok(!events.some(e => !e.recovered_at) && !incidents.open.some(isCpuIncident));
    return {frontend, event:null, prior_ids:events.map(e => e.event_id)};
  }
  const event = (active ? incidents.open : incidents.recent_recovered)[0];
  assert.ok(event && isCpuIncident(event) && event.severity === 'WARNING', 'frontend CPU event must be visible in the leading card');
  const cpuEvent = events.find(e => e.event_id === event.event_id);
  assert.ok(cpuEvent && cpuEvent.rule_version === rule && cpuEvent.opened_at === event.opened_at && cpuEvent.recovered_at === event.recovered_at);
  assert.ok(!scenes.normal.prior_ids.includes(event.event_id));
  assert.ok(Date.parse(event.opened_at) >= Date.parse(scenes.normal.incidents.generated_at));
  if (replacement && stage === 'recovered') {
    const prior = scenes.warn.cpu_event;
    assert.equal(cpuEvent.event_id, prior.event_id);
    assert.equal(cpuEvent.closure_reason, 'pod_replaced');
    assert.ok(!containers.some(c => c.pod_uid === prior.pod_uid));
    const container = containers.find(c => c.pod_uid !== prior.pod_uid && c.status === 'NORMAL');
    assert.ok(container && event.recovery && /교체/.test(event.recovery.summary));
    assert.ok(!incidents.open.some(e => e.event_id === event.event_id));
    return {frontend,event,container,cpu_event:cpuEvent};
  }
  const container = containers.find(c => sameContainer(c, cpuEvent));
  assert.ok(container && scenes.normal.cpu_state.containers.some(c => isTarget(c) && sameContainer(c, container)));
  assert.equal(container.status, active ? 'WARN' : 'NORMAL');
  assert.equal(event.opening.sample_ids.length, 3);
  assert.deepEqual(event.opening.sample_ids, cpuEvent.opening_sample_ids);
  assert.match(event.opening.summary, /80(?:\.0+)?% 이상 3회 연속/);
  if (active) {
    const warning = frontend.warnings.find(w => w.kind === 'cpu' && w.event_id === event.event_id && w.rule_version === rule);
    assert.ok(warning && warning.pod_uid === container.pod_uid && warning.container_name === 'server' && frontend.reason.includes(warning.reason));
    assert.equal(event.recovered_at, null);
  } else {
    assert.equal(event.event_id, scenes.warn.event.event_id);
    assert.equal(event.opened_at, scenes.warn.event.opened_at);
    assert.ok(event.recovered_at && !incidents.open.some(e => e.event_id === event.event_id));
    assert.equal(event.recovery.sample_ids.length, 2);
    assert.deepEqual(event.recovery.sample_ids, cpuEvent.recovery_sample_ids);
    assert.match(event.recovery.summary, /70(?:\.0+)?% 미만 2회 연속/);
  }
  return {frontend, event, container, cpu_event:cpuEvent};
}

async function main() {
  const {values} = parseArgs({options:{url:{type:'string'}, out:{type:'string'}, replacement:{type:'boolean'}, 'timeout-s':{type:'string',default:'600'}}});
  const timeout = Number(values['timeout-s']) * 1000;
  assert.ok(values.url && values.out && Number.isFinite(timeout) && timeout > 0,
    'use --url COLLECTOR_URL --out NEW_DIRECTORY [--timeout-s 600]');
  const origin = new URL('/', values.url).href;
  await fs.mkdir(path.dirname(values.out), {recursive:true});
  await fs.mkdir(values.out);
  async function publish(name, bytes) {
    const file = path.join(values.out, name);
    await fs.writeFile(file + '.tmp', bytes);
    await fs.rename(file + '.tmp', file);
  }
  const record = {experiment:'E1', source:'browser and read-only Collector GET', url:origin, viewport, scenes:{}};
  const save = () => publish('capture.json', JSON.stringify(record,null,2) + '\n');
  let browser;
  try {
    browser = await browserModule().chromium.launch({channel:'chrome',headless:true});
    record.browser = browser.version();
    const page = await browser.newPage({viewport,deviceScaleFactor:1,timezoneId:'UTC'});
    page.setDefaultTimeout(2500);
    let navigations = 0;
    page.on('framenavigated', frame => { if (frame === page.mainFrame()) navigations++; });
    const frames = new Map();
    page.on('response', async response => {
      const url = new URL(response.url());
      if (url.origin !== new URL(origin).origin || url.search || !Object.values(endpoints).includes(url.pathname)) return;
      const frame = {};
      frames.set(url.pathname, frame);
      if (response.ok()) frame.data = await response.json().catch(() => null);
    });
    const doc = await page.goto(origin, {timeout:15000});
    assert.equal(doc.status(),200);
    record.html_sha256 = digest(await doc.body());
    assert.equal(record.html_sha256, digest(await fs.readFile(htmlPath)), 'served dashboard differs from the working tree');
    await page.locator('#trend-service').selectOption(service, {timeout:15000});
    await page.evaluate(() => document.fonts.ready);

    async function capture(stage) {
      const selected = Object.fromEntries(Object.entries(endpoints).map(([key,url]) => [key, frames.get(url)?.data]));
      const {summary, incidents, trends} = selected;
      assert.ok(summary && incidents && trends);
      // Wait for the matching browser frame before querying the CPU detector directly.
      const frontend = summary.services.find(r => r.service_id === service);
      assert.equal(frontend.status, stage === 'warn' ? 'WARN' : 'UP');
      if (stage !== 'normal') assert.ok(isCpuIncident((stage === 'warn' ? incidents.open : incidents.recent_recovered)[0] ?? {}));
      const response = await page.request.get(new URL('/api/v1/cpu-state',origin).href,{timeout:4500});
      assert.equal(response.status(),200);
      const cpu = await response.json();
      const evidence = stageEvidence(stage,summary,incidents,cpu,record.scenes,values.replacement);
      const overview = await readView(page);
      checkView(summary,overview,true);
      const panels = await matchPanels(page,incidents,'',true);
      const charts = await matchCharts(page,trends,service,true);
      const row = page.locator('#services tr[data-service-id="frontend"]');
      assert.equal(await row.getAttribute('data-status'),frontend.status);
      assert.equal(await row.locator('.reason').innerText(),frontend.reason);
      if (evidence.event) {
        const card = stage === 'warn' ? panels.open : panels.recovered;
        assert.equal(card.fields.event_id,evidence.event.event_id);
        const phase = stage === 'warn' ? 'opening' : 'recovery';
        assert.equal(card.fields[phase],evidence.event[phase].summary);
      }
      const screen = await page.locator('main').innerText();
      const capture_started_at = utc();
      const png = await page.screenshot({timeout:2500});
      const captured_at = utc();
      assert.equal(await page.locator('main').innerText(), screen);
      for (const [key,url] of Object.entries(endpoints)) assert.equal(frames.get(url)?.data, selected[key]);
      assert.equal(navigations,1);
      return {png,scene:{capture_started_at,captured_at,...selected,overview,panels,charts,
        ...evidence,cpu_state:cpu,png_sha256:digest(png)}};
    }

    for (const stage of ['normal','warn','recovered']) {
      const end = Date.now() + timeout;
      let result;
      while (!result) {
        try { result = await capture(stage); }
        catch (error) {
          if (page.isClosed() || Date.now() >= end) throw Error(stage + ': ' + error.message,{cause:error});
          await delay(350);
        }
      }
      record.scenes[stage] = result.scene;
      record.page_loads = navigations;
      if (stage === 'recovered') record.completed_at = utc();
      await save();
      await publish(stage + '.png',result.png);
      console.log(stage,result.scene.captured_at,result.scene.event?.event_id ?? '',path.join(values.out,stage+'.png'));
    }
  } catch (error) {
    record.error = error.message;
    await save();
    throw error;
  } finally { await browser?.close(); }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
