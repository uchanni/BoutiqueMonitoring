// Run from the project root with Node 20+, Playwright and Google Chrome.
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {parseArgs} = require('node:util');
// One reader for both path rules, with distinct event identities and scene requirements.
function capturePath(experiment) {
  const failure = experiment === 'e4';
  const incidentStage = failure ? 'failed' : 'warn';
  const version = failure ? 'path-failure-v1' : 'path-latency-v1';
  const {values} = parseArgs({options:{
    url:{type:'string'}, run:{type:'string'}, stage:{type:'string',default:'all'},
    'timeout-s':{type:'string',default:'600'}
  }});
  const stages = ['normal',incidentStage,'recovered'];
  const timeout = Number(values['timeout-s'])*1000;
  if (!values.url || !/^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(values.run || '') ||
      !['all',...stages].includes(values.stage) || !Number.isFinite(timeout) || timeout<=0) {
    throw Error('node src/dashboard/capture_'+experiment+'.cjs --url ORIGIN --run RUN_ID --stage all|normal|'+incidentStage+'|recovered [--timeout-s 600]');
  }
  const origin = new URL('/',values.url).href;
  const dir = path.join('evidence/dashboard',values.run);
  const metadataFile = stage => path.join(dir,stage+'.json');
  const load = stage => JSON.parse(fs.readFileSync(metadataFile(stage),'utf8'));
  const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');

  function playwright() {
    try { return require('playwright'); }
    catch (error) {
      const bundled = path.join(require('node:os').homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
      if (fs.existsSync(bundled)) return require(bundled);
      throw error;
    }
  }
  function pathKey(row,source) {
    return row.source_id===source && row.destination_id==='paymentservice' && row.method==='tcp_connect' && row.port===50051;
  }
  function evidence(stage, state, baseline, incident) {
    if (!Array.isArray(state?.paths) || !Array.isArray(state?.events)) return;
    const target = state.paths.find(row=>pathKey(row,'checkoutservice'));
    const control = state.paths.find(row=>pathKey(row,'payment-probe'));
    const successful = row => row?.result==='success' && Number.isFinite(row.latency_ms);
    const normal = row => successful(row) && row.status==='NORMAL' && row.latency_ms<=250;
    if (!target?.last_observed_at || !control?.last_observed_at || !normal(control)) return;
    const events = state.events.filter(e=>e.source_id==='checkoutservice' && e.destination_id==='paymentservice' &&
      (e.port===undefined || e.port===50051) && (e.method===undefined || e.method==='tcp_connect'));
    const priorIds = events.map(e=>e.event_id);
    if (stage==='normal') {
      if (normal(target) && events.every(e=>e.recovered_at)) return {target,control,event:null,prior_ids:priorIds};
      return;
    }
    const samePod = (a,b)=>!a.source_pod_uid || !b.source_pod_uid || a.source_pod_uid===b.source_pod_uid;
    if (!samePod(target,baseline.target) || !samePod(control,baseline.control)) return;
    const relevant = events.filter(e=>e.rule_version===version ||
      (!failure && !e.rule_version && e.severity==='WARNING'));
    const event = stage===incidentStage ? relevant.find(e=>!e.recovered_at && !baseline.prior_ids.includes(e.event_id) &&
      Date.parse(e.opened_at)>=Date.parse(baseline.capture_started_at)) :
      relevant.find(e=>e.recovered_at && e.event_id===incident.event.event_id && e.opened_at===incident.event.opened_at);
    if (!event || event.severity!==(failure?'CRITICAL':'WARNING')) return;
    if (target.open_event_ids) {
      const openId = target.open_event_ids[version];
      if (stage===incidentStage ? openId!==event.event_id : openId!==undefined) return;
    }
    if (stage===incidentStage) {
      const active = failure
        ? target.status==='FAILED' && ['error','timeout'].includes(target.result) && target.latency_ms===null
        : target.status==='WARN' && successful(target) && target.latency_ms>250;
      if (!active) return;
    } else if (!normal(target)) return;
    return {target,control,event,prior_ids:priorIds};
  }
  async function rendered(page, sample) {
    if (await page.locator('#path-error').textContent()) return false;
    const cards = await page.locator('#path-cards article').evaluateAll(nodes=>nodes.map(n=>({...n.dataset})));
    for (const row of [sample.target,sample.control]) {
      const card = cards.find(c=>c.source===row.source_id);
      if (!card || card.status!==row.status || card.observed!==row.last_observed_at || card.result!==row.result ||
          card.latency!==String(row.latency_ms) || card.p95!==String(row.p95_ms) || card.timeouts!==String(row.timeout_count)) return false;
    }
    if (!sample.event) return true;
    const event = sample.event;
    return page.locator('#path-events article').evaluateAll((nodes,expected)=>nodes.some(node=>{
      const box=node.getBoundingClientRect(), panel=node.parentElement.getBoundingClientRect();
      return node.dataset.eventId===expected.id && node.dataset.recovered===String(expected.closed) &&
        box.top>=Math.max(0,panel.top) && box.bottom<=Math.min(innerHeight,panel.bottom);
    }),{id:event.event_id,closed:Boolean(event.recovered_at)});
  }

  async function main() {
    fs.mkdirSync(dir,{recursive:true});
    const browser = await playwright().chromium.launch({channel:'chrome',headless:true});
    try {
      const viewport={width:1440,height:900};
      const page=await browser.newPage({viewport,timezoneId:'UTC'});
      let state=null;
      let payment=null;
      page.on('response',async res=>{
        if (res.url()===new URL('/api/v1/path-state',origin).href) {
          try { state=res.ok()?await res.json():null; } catch { state=null; }
        } else if (res.url()===new URL('/api/v1/payment-state',origin).href) {
          try { payment=res.ok()?await res.json():null; } catch { payment=null; }
        }
      });
      let doc=await page.goto(new URL('/payment',origin).href);
      if ([404,405].includes(doc.status())) doc=await page.goto(origin);
      if (!doc.ok()) throw Error('Dashboard HTTP '+doc.status());
      if (!await page.locator('#path-cards').count()) throw Error('Payment dashboard unavailable at '+page.url());
      const servedHash=sha256(await doc.body());
      for (const stage of values.stage==='all'?stages:[values.stage]) {
        const pngName=path.join(dir,stage+'.png'), jsonName=metadataFile(stage);
        if (fs.existsSync(pngName) || fs.existsSync(jsonName)) throw Error('Stage already captured: '+stage);
        const baseline=stage==='normal'?null:load('normal');
        const incident=stage==='recovered'?load(incidentStage):null;
        const deadline=Date.now()+timeout;
        while (!fs.existsSync(pngName)) {
          if (Date.now()>=deadline) throw Error('Timed out waiting for '+stage);
          await page.waitForTimeout(200);
          const snapshot=state;
          const sample=evidence(stage,snapshot,baseline,incident);
          if (!sample || !await rendered(page,sample)) continue;
          const before=await page.locator('main').innerText();
          const paymentSnapshot=payment;
          const paymentView=await page.locator('#status').innerText();
          if (failure && (paymentSnapshot?.status!=='UP' || !paymentView.startsWith('UP'))) continue;
          const started=new Date().toISOString();
          const png=await page.screenshot();
          const finished=new Date().toISOString();
          if (state!==snapshot || payment!==paymentSnapshot || before!==await page.locator('main').innerText()) continue;
          const record={run_id:values.run,stage,source:'live',url:page.url(),viewport,browser:browser.version(),
            capture_started_at:started,captured_at:finished,served_html_sha256:servedHash,sha256:sha256(png),
            ...sample,path_state:snapshot,payment_state:paymentSnapshot,payment_view:paymentView};
          fs.writeFileSync(jsonName,JSON.stringify(record,null,2)+'\n',{flag:'wx'});
          fs.writeFileSync(pngName+'.tmp',png,{flag:'wx'}); fs.renameSync(pngName+'.tmp',pngName);
          console.log(stage,finished,sample.event?.event_id??'no open event',pngName);
        }
      }
    } finally { await browser.close(); }
  }
  return main();
}
module.exports = {capturePath};
