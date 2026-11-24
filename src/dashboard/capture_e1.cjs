// Node 20+, Playwright, and Chrome. Run from the project root.
// node src/dashboard/capture_e1.cjs --url http://127.0.0.1:8000 --run e1-cpu-live-01 --stage all
const fs = require('node:fs');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { parseArgs } = require('node:util');
const { values } = parseArgs({options: {
  url: {type:'string'}, run: {type:'string'}, stage: {type:'string',default:'all'},
  'timeout-s': {type:'string',default:'600'},
}});
const stages = ['normal','warn','recovered'];
if (!values.url || !/^[A-Za-z0-9][A-Za-z0-9_-]*$/.test(values.run || '') ||
    !['all', ...stages].includes(values.stage) || !(Number(values['timeout-s']) > 0)) {
  throw Error('Usage: node src/dashboard/capture_e1.cjs --url ORIGIN --run RUN_ID --stage all|normal|warn|recovered [--timeout-s 600]');
}
const dir = path.join('evidence/dashboard', values.run);
const url = new URL('/resources?service=frontend', values.url).href;
const jsonFile = stage => path.join(dir,stage+'.json');
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const read = stage => JSON.parse(fs.readFileSync(jsonFile(stage),'utf8'));
const isTarget = row => row.namespace === 'boutique' && row.service_id === 'frontend' && row.container_name === 'server';

function loadPlaywright() {
  try { return require('playwright'); }
  catch (error) {
    const bundled = path.join(require('node:os').homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
    if (fs.existsSync(bundled)) return require(bundled);
    throw error;
  }
}
function selectEvidence(stage, state, baseline, warning) {
  if (!state) return;
  const row = state.containers.find(c => isTarget(c) && (!baseline ||
    (c.pod_uid === baseline.container.pod_uid && c.container_started_at === baseline.container.container_started_at)));
  if (!row || !row.cpu_observed_at || !row.container_started_at || !Number.isFinite(row.utilization_pct) || !(row.cpu_limit_cores > 0)) return;
  const events = state.events.filter(e => isTarget(e) && e.pod_uid === row.pod_uid && (!e.container_started_at || e.container_started_at === row.container_started_at));
  const open = events.filter(e => !e.recovered_at);
  if (stage === 'normal' && row.status === 'NORMAL' && !open.length) return {row, events, event:null};
  if (stage === 'warn' && row.status === 'WARN') {
    const event = open.find(e => !baseline.prior_ids.includes(e.event_id) && Date.parse(e.opened_at) >= Date.parse(baseline.capture_started_at));
    if (event) return {row, events, event};
  }
  if (stage === 'recovered' && row.status === 'NORMAL') {
    const event = events.find(e => e.event_id === warning.event.event_id && e.recovered_at);
    if (event) return {row, events, event};
  }
}
async function main() {
  fs.mkdirSync(dir,{recursive:true});
  const browser = await loadPlaywright().chromium.launch({channel:'chrome',headless:true});
  try {
    const viewport = {width:1440,height:900};
    const page = await browser.newPage({viewport,timezoneId:'UTC'});
    let state;
    page.on('response',async r=>{
      if (r.url() === new URL('/api/v1/cpu-state',url).href && r.ok()) {
        try { state = await r.json(); } catch { state = null; }
      }
    });
    const document = await page.goto(url);
    if (!document.ok()) throw Error('Resource dashboard HTTP '+document.status());
    const servedHash = hash(await document.body());
    for (const stage of values.stage === 'all' ? stages : [values.stage]) {
      const pngFile = path.join(dir,stage+'.png');
      if (fs.existsSync(pngFile) || fs.existsSync(jsonFile(stage))) throw Error('Stage already captured: '+stage);
      const baseline = stage === 'normal' ? null : read('normal');
      const warning = stage === 'recovered' ? read('warn') : null;
      const deadline = Date.now() + Number(values['timeout-s'])*1000;
      let captured = false;
      while (Date.now() < deadline && !captured) {
        await page.waitForTimeout(250);
        const snapshot = state;
        const found = selectEvidence(stage,snapshot,baseline,warning);
        if (!found) continue;
        const {row, events, event} = found;
        const section = page.locator('#containerCpu');
        const visible = await section.locator('[data-cpu-container]').evaluateAll(items=>items.map(i=>({...i.dataset,text:i.innerText})));
        const matches = visible.find(i=>i.uid === row.pod_uid && i.cpuContainer === 'server' && i.status === row.status &&
          i.observed === row.cpu_observed_at && i.cores === String(row.cpu_cores) && i.limit === String(row.cpu_limit_cores) &&
          i.pct === String(row.utilization_pct));
        if (!matches || (await page.locator('#cpuError').textContent()) || !(await section.isVisible())) continue;
        if (event) {
          const match = section.locator('[data-event-id]').filter({hasText:event.event_id}).first();
          if (!(await match.count()) || await match.getAttribute('data-recovered') !== String(Boolean(event.recovered_at))) continue;
          const box = await match.boundingBox();
          if (!box || box.y<0 || box.y+box.height>viewport.height) continue;
        }
        const before = await section.innerText();
        const captureStarted = new Date().toISOString();
        const png = await page.screenshot();
        const capturedAt = new Date().toISOString();
        if (before !== await section.innerText() || state !== snapshot) continue;
        const record = {run_id:values.run,stage,source:'live',url,viewport,browser:browser.version(),
          capture_started_at:captureStarted,captured_at:capturedAt,served_html_sha256:servedHash,sha256:hash(png),
          container:row,event,prior_ids:events.map(e=>e.event_id),cpu_state:snapshot};
        fs.writeFileSync(jsonFile(stage),JSON.stringify(record,null,2)+'\n',{flag:'wx'});
        fs.writeFileSync(pngFile+'.tmp',png,{flag:'wx'}); fs.renameSync(pngFile+'.tmp',pngFile);
        console.log(stage,capturedAt,event?.event_id || 'no open event',pngFile);
        captured = true;
      }
      if (!captured) throw Error('Timed out waiting for '+stage+' on '+url);
    }
  } finally { await browser.close(); }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
