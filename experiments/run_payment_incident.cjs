// One real scale-down/up cycle of boutique/paymentservice in the dedicated E5 cluster.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {execFile} = require('node:child_process');
const {promisify,parseArgs} = require('node:util');
const {setTimeout:delay} = require('node:timers/promises');
const {browserModule,readView,checkView,htmlPath,viewport,digest} = require('./verify_overview.cjs');
const {matchPanels,sampleProof} = require('./verify_incidents.cjs');
const {matchCharts} = require('./verify_service_trends.cjs');
const run = promisify(execFile);
const service = 'paymentservice';
const summaryPath = '/api/v1/services/summary';
const trendPath = '/api/v1/services/paymentservice/trends';
const now = () => new Date().toISOString();
const {values:options} = parseArgs({options:{
  context:{type:'string'},kubeconfig:{type:'string'},url:{type:'string'},out:{type:'string'},
  feed:{type:'string',default:'availability'},
}});
assert.ok(['all','availability'].includes(options.feed));
const filter = options.feed === 'all' ? '' : 'availability';
const incidentPath = '/api/v1/incidents' + (filter ? '?kind=availability' : '');
assert.equal(options.context,'e5-boutique','the designated E5 context is required');
assert.ok(options.kubeconfig && options.out && options.url,'provide --kubeconfig --context --url --out');
const origin = new URL(options.url);
assert.equal(origin.hostname,'127.0.0.1');
const record = {context:options.context,namespace:'boutique',deployment:service,url:origin.origin,
  viewport,incident_feed:options.feed,scenes:{},actions:[],started_at:now(),clock_sources:{action_and_capture:'browser host',event:'Collector VM'}};
let interrupted = false;
for (const sig of ['SIGINT','SIGTERM','SIGHUP']) process.on(sig,() => {interrupted = true;});
const checkSignal = () => { if (interrupted) throw Error('experiment interrupted'); };
async function kubectl(args) {
  const result = await run('kubectl',['--context',options.context,'--kubeconfig',options.kubeconfig,
    '--request-timeout=8s','-n','boutique',...args],{timeout:11000});
  return result.stdout.trim();
}
async function deployment() {
  const d = JSON.parse(await kubectl(['get','deployment',service,'-o','json']));
  return {name:d.metadata.name,namespace:d.metadata.namespace,uid:d.metadata.uid,resource_version:d.metadata.resourceVersion,
    replicas:d.spec.replicas,ready:d.status.readyReplicas ?? 0,available:d.status.availableReplicas ?? 0,
    generation:d.metadata.generation,observed_generation:d.status.observedGeneration,
    images:d.spec.template.spec.containers.map(c => c.image)};
}
async function action(name, fn) {
  const item = {name,started_at:now()};
  record.actions.push(item);
  try {item.result = await fn(); return item.result;}
  catch (error) {item.error=error.message; throw error;}
  finally {item.finished_at=now();}
}
async function restore(before) {
  let lastError;
  for (let i=0;i<4;i++) {
    try {
      return await action('restore',async () => {
        const current = await deployment();
        assert.equal(current.uid,before.uid);
        if (current.replicas === before.replicas) return 'original replica count already set';
        assert.equal(current.replicas,0,'replica count changed independently');
        return kubectl(['scale','deployment/'+service,'--current-replicas=0','--replicas='+before.replicas]);
      });
    } catch (error) {lastError = error; await delay(900);}
  }
  throw lastError;
}
async function waitFor(fn, ms) {
  const end = Date.now()+ms;
  while (true) {
    checkSignal();
    try {return await fn();}
    catch (error) {if (Date.now()>=end) throw error;}
    await delay(160);
  }
}
async function writeRecord() {
  const tmp = path.join(options.out,'capture.tmp');
  await fs.writeFile(tmp,JSON.stringify(record,null,2)+'\n');
  await fs.rename(tmp,path.join(options.out,'capture.json'));
}
async function main() {
  const before = await deployment();
  assert.equal(before.namespace,'boutique'); assert.equal(before.name,service);
  assert.equal(before.replicas,1); assert.equal(before.ready,before.replicas);
  assert.ok(before.images.some(image => image.includes('/microservices-demo/paymentservice:')));
  await fs.mkdir(options.out); // An existing run directory must never trigger another injection.
  record.before=before;
  const browser = await browserModule().chromium.launch({channel:'chrome',headless:true});
  try {
    const page = await browser.newPage({viewport,deviceScaleFactor:1,timezoneId:'Asia/Seoul'});
    page.setDefaultTimeout(1800); page.setDefaultNavigationTimeout(12000);
    const frames = new Map(), pageErrors=[];
    let pageLoads = 0;
    page.on('framenavigated', f => {if (f === page.mainFrame()) pageLoads++;});
    page.on('pageerror', e => pageErrors.push(e.message));
    page.on('response',async res => {
      const location = new URL(res.url());
      const key = location.pathname + location.search;
      if (![summaryPath,incidentPath,trendPath].includes(key) || res.request().method()!=='GET') return;
      const json = res.ok() && await res.json().catch(() => null);
      if (json) frames.set(key,json);
    });
    const doc=await page.goto(origin.origin+'/');
    assert.equal(doc.status(),200);
    if (filter) await page.getByLabel('서비스 중단만').check();
    record.html_sha256=digest(await doc.body());
    assert.equal(record.html_sha256,digest(await fs.readFile(htmlPath)));
    const paymentState = async () => {
      const res = await page.request.get(origin.origin+'/api/v1/payment-state');
      assert.equal(res.status(),200);
      return res.json();
    };
    record.payment_before=await paymentState();
    assert.equal(record.payment_before.status,'UP');
    const clusterState = JSON.parse(await kubectl(['get','--raw','/api/v1/namespaces/monitoring/services/collector/proxy/api/v1/payment-state']));
    assert.deepEqual(clusterState.events,record.payment_before.events,'forwarded Collector differs from the E5 cluster');

    const priorIds=new Set(record.payment_before.events.map(e => e.event_id));
    async function capture(stage, expected, openEvent=null) {
      const {frame,png} = await waitFor(async () => {
        const summary=frames.get(summaryPath), incidents=frames.get(incidentPath), trends=frames.get(trendPath);
        assert.ok(summary && trends && incidents);
        const payment=summary.services.find(row => row.service_id===service);
        assert.equal(payment.status,expected);
        const open=incidents.open.filter(e => e.kind==='availability' && e.target===service);
        let event=null;
        if (stage==='down') {
          assert.equal(open.length,1);
          event=open[0]; assert.ok(!priorIds.has(event.event_id));
          assert.equal(event.severity,'CRITICAL');
          assert.equal(event.opening.sample_ids.length,3);
          assert.equal(incidents.open[0].event_id,event.event_id,'open payment case must be visible');
          assert.equal(payment.event_id,event.event_id);
        } else {
          assert.equal(open.length,0);
          if (stage==='recovered') {
            const matching=incidents.recent_recovered.filter(e => e.event_id===openEvent.event_id);
            assert.equal(matching.length,1);
            event=matching[0];
            assert.equal(incidents.recent_recovered[0].event_id,event.event_id,'recovered payment case must be visible');
            assert.equal(event.opened_at,openEvent.opened_at);
            assert.deepEqual(event.opening,openEvent.opening);
            assert.equal(event.recovery.sample_ids.length,2);
          }
        }
        const overview=await readView(page); checkView(summary,overview,true);
        const panels=await matchPanels(page,incidents,filter,true);
        const charts=await matchCharts(page,trends,service,true);
        assert.equal(pageLoads,1);
        const captured_at=now();
        const png=await page.screenshot({timeout:2000});
        assert.equal(summary,frames.get(summaryPath)); assert.equal(incidents,frames.get(incidentPath));
        assert.equal(trends,frames.get(trendPath));
        return {png,frame:{captured_at,event,summary,incidents,trends,overview,panels,charts,png_sha256:digest(png)}};
      },stage==='down'?45000:65000);
      await fs.writeFile(path.join(options.out,stage+'.png'),png,{flag:'wx'});
      record.scenes[stage]=frame;
      return frame.event;
    }
    await capture('normal','UP');
    await writeRecord();
    let opened;
    const checked=await deployment(); assert.equal(checked.uid,before.uid);
    assert.equal(checked.ready,before.replicas); assert.equal(checked.replicas,before.replicas);
    checkSignal();
    try {
      await action('scale_down',() => kubectl(['scale','deployment/'+service,'--current-replicas='+before.replicas,
        '--resource-version='+checked.resource_version,'--replicas=0']));
      record.zero=await deployment(); assert.equal(record.zero.replicas,0);
      opened=await capture('down','DOWN');
    } finally {
      await restore(before);
      await action('rollout',() => run('kubectl',['--context',options.context,'--kubeconfig',options.kubeconfig,
        '-n','boutique','rollout','status','deployment/'+service,'--timeout=90s'],{timeout:95000}).then(r=>r.stdout.trim()));
      record.after=await deployment();
      assert.equal(record.after.uid,before.uid); assert.equal(record.after.replicas,before.replicas);
      assert.equal(record.after.ready,before.replicas); assert.equal(record.after.available,before.replicas);
    }
    const recovered=await capture('recovered','UP',opened);
    record.proof=await sampleProof(page,origin,recovered);
    assert.equal(record.proof.opening.filter(p=>p.http_status===200).length,3);
    assert.equal(record.proof.recovery.filter(p=>p.http_status===200).length,2);
    record.payment_after=await paymentState();
    assert.equal(record.payment_after.status,'UP');
    assert.equal(record.payment_after.events.filter(e=>e.event_id===opened.event_id).length,1);
    record.page_loads=pageLoads; assert.equal(pageLoads,1); assert.deepEqual(pageErrors,[]);
    record.completed_at=now();
    console.log(JSON.stringify({event_id:opened.event_id,opened_at:opened.opened_at,recovered_at:recovered.recovered_at,
      final_replicas:record.after.ready,page_loads:pageLoads,out:options.out}));
  } catch (error) {record.error=error.message; throw error;}
  finally {
    await writeRecord();
    await browser.close();
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
