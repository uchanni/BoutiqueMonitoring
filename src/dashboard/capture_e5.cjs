// Record one run from the project root. The browser only reads the deployed Collector.
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {parseArgs} = require('node:util');
const {values} = parseArgs({options:{
  url:{type:'string'},run:{type:'string'},node:{type:'string'},stage:{type:'string',default:'all'},
  'timeout-s':{type:'string',default:'600'}
}});
const stages = ['normal','suspected','recovered'];
const timeout = Number(values['timeout-s'])*1000;
if (!values.url || !values.node || !/^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(values.run || '') ||
    !['all',...stages].includes(values.stage) || !Number.isFinite(timeout) || timeout<=0) {
  throw Error('node src/dashboard/capture_e5.cjs --url ORIGIN --run RUN_ID --node NODE --stage all|normal|suspected|recovered [--timeout-s 600]');
}
const url = new URL('/resources',values.url);
url.searchParams.set('node',values.node);
const directory = path.join('evidence/dashboard',values.run);
const metadataFile = stage => path.join(directory,stage+'.json');
const readStage = stage => JSON.parse(fs.readFileSync(metadataFile(stage),'utf8'));
const hash = bytes => createHash('sha256').update(bytes).digest('hex');

function playwright() {
  try { return require('playwright'); }
  catch (error) {
    const bundled=path.join(require('node:os').homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
    if (!fs.existsSync(bundled)) throw error;
    return require(bundled);
  }
}
function findScene(stage,state,normal,suspected) {
  if (!Array.isArray(state?.nodes) || !Array.isArray(state?.events)) return;
  const target=state.nodes.find(n=>n.node_id===values.node);
  const controls=state.nodes.filter(n=>n.node_id!==values.node && n.status==='HEALTHY' && n.last_heartbeat_at);
  if (!target?.last_heartbeat_at || controls.length<2) return;
  if (normal && normal.target.node_id!==target.node_id) return;
  const previous = suspected ?? normal;
  if (previous && !previous.controls.every(n=>controls.some(c=>c.node_id===n.node_id &&
      Date.parse(c.last_heartbeat_at)>Date.parse(n.last_heartbeat_at)))) return;
  const events=state.events.filter(e=>e.node_id===values.node && e.rule_version==='heartbeat-v1');
  let event=null;
  if (stage==='normal') {
    if (target.status!=='HEALTHY' || events.some(e=>!e.recovered_at)) return;
  } else if (stage==='suspected') {
    event=events.find(e=>!e.recovered_at && !normal.prior_ids.includes(e.event_id) &&
      Date.parse(e.opened_at)>=Date.parse(normal.capture_started_at));
    if (target.status!=='SUSPECTED' || !event) return;
  } else {
    event=events.find(e=>e.event_id===suspected.event.event_id && e.opened_at===suspected.event.opened_at && e.recovered_at);
    if (target.status!=='HEALTHY' || !event) return;
  }
  if (event && (event.severity!=='WARNING' || !event.last_heartbeat_at || !Array.isArray(event.affected_services))) return;
  return {target,controls,event,prior_ids:events.map(e=>e.event_id)};
}
async function matchesDisplay(page,scene,resources) {
  if (!Array.isArray(resources?.resources)) return false;
  return page.evaluate(({scene,resources,node})=>{
    const get=id=>document.getElementById(id);
    if (get('nodeError').textContent || get('latestError').textContent || get('target').textContent!==node) return false;
    const cards=[...get('nodes').querySelectorAll('button')];
    if (![scene.target,...scene.controls].every(n=>cards.some(b=>b.dataset.value===n.node_id &&
        b.dataset.status===n.status && b.dataset.heartbeat===n.last_heartbeat_at))) return false;
    const pods=resources.resources.filter(r=>r.scope==='pod' && r.node_id===node);
    const displayed=[...get('lastPlacement').querySelectorAll('[data-uid]')];
    if (displayed.length!==pods.length || !pods.every(p=>displayed.some(row=>row.dataset.uid===p.pod_uid &&
        row.textContent.includes(p.pod_name) && row.textContent.includes(p.service_id)))) return false;
    if (get('nodeStatus').dataset.status!==scene.target.status) return false;
    const event=scene.event;
    if (!event) return true;
    const row=[...get('nodeEvents').children].find(r=>r.dataset.eventId===event.event_id);
    if (!row || row.dataset.opened!==event.opened_at || row.dataset.recovered!==(event.recovered_at ?? '') ||
        row.dataset.lastHeartbeat!==event.last_heartbeat_at) return false;
    const uids=[...row.querySelectorAll('[data-uid]')].map(el=>el.dataset.uid);
    if (!event.affected_services.every(p=>uids.includes(p.pod_uid))) return false;
    const bounds=row.getBoundingClientRect(), panel=row.parentElement.getBoundingClientRect();
    return bounds.top>=Math.max(0,panel.top) && bounds.top+20<=Math.min(innerHeight,panel.bottom);
  },{scene,resources,node:values.node});
}
async function main() {
  fs.mkdirSync(directory,{recursive:true});
  const browser=await playwright().chromium.launch({channel:'chrome',headless:true});
  try {
    const viewport={width:1440,height:900};
    const page=await browser.newPage({viewport,timezoneId:'UTC'});
    let state=null, latest=null;
    page.on('response',async res=>{
      if (res.url()===new URL('/api/v1/node-state',url).href) {
        try { state=res.ok()?await res.json():null; } catch { state=null; }
      } else if (res.url()===new URL('/api/v1/resources/latest',url).href) {
        try { latest=res.ok()?await res.json():null; } catch { latest=null; }
      }
    });
    const doc=await page.goto(url.href);
    if (!doc.ok()) throw Error('Resource dashboard HTTP '+doc.status());
    const servedHash=hash(await doc.body());
    for (const stage of values.stage==='all'?stages:[values.stage]) {
      const file=path.join(directory,stage+'.png');
      if (fs.existsSync(file)||fs.existsSync(metadataFile(stage))) throw Error('Stage already captured: '+stage);
      const normal=stage==='normal'?null:readStage('normal');
      const suspected=stage==='recovered'?readStage('suspected'):null;
      const deadline=Date.now()+timeout;
      for (;;) {
        if (Date.now()>=deadline) throw Error('Timed out waiting for '+stage+' on '+values.node);
        await page.waitForTimeout(200);
        const stateSnapshot=state, resourceSnapshot=latest;
        const scene=findScene(stage,stateSnapshot,normal,suspected);
        if (!scene || !await matchesDisplay(page,scene,resourceSnapshot)) continue;
        if (stage==='normal' && !resourceSnapshot.resources.some(row=>row.node_id===values.node)) continue;
        const before=await page.locator('main').innerText();
        const start=new Date().toISOString(), png=await page.screenshot(), end=new Date().toISOString();
        if (stateSnapshot!==state || resourceSnapshot!==latest || before!==await page.locator('main').innerText()) continue;
        const record={run_id:values.run,stage,source:'live',url:url.href,viewport,browser:browser.version(),
          capture_started_at:start,captured_at:end,served_html_sha256:servedHash,sha256:hash(png),
          ...scene,node_state:stateSnapshot,resources_latest:resourceSnapshot};
        fs.writeFileSync(metadataFile(stage),JSON.stringify(record,null,2)+'\n',{flag:'wx'});
        fs.writeFileSync(file+'.tmp',png,{flag:'wx'}); fs.renameSync(file+'.tmp',file);
        console.log(stage,end,scene.target.status,scene.event?.event_id??'no open event',file);
        break;
      }
    }
  } finally { await browser.close(); }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
