// Read-only observer; stage files appear atomically after their metadata is saved.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {parseArgs} = require('node:util');
const {setTimeout:delay} = require('node:timers/promises');
const {browserModule,readView,checkView,htmlPath,digest,viewport} = require('./verify_overview.cjs');
const {matchPanels,sampleProof} = require('./verify_incidents.cjs');
const {matchCharts} = require('./verify_service_trends.cjs');
const {values} = parseArgs({options:{url:{type:'string'},out:{type:'string'}}});
assert.ok(values.url && values.out,'provide --url ORIGIN --out NEW_DIRECTORY');
const origin = new URL('/',values.url).href, node='e5-worker-b', service='paymentservice';
const keys={summary:'services/summary',incidents:'incidents',trends:'services/paymentservice/trends'};
const utc=()=>new Date().toISOString();
const record={url:origin,viewport,node,service,scenes:{},summary_observations:[]};
async function publish(file, data) {
  const dest=path.join(values.out,file);
  await fs.writeFile(dest+'.tmp',data);
  await fs.rename(dest+'.tmp',dest);
}
const save=()=>publish('capture.json',JSON.stringify(record,null,2)+'\n');
const payment=summary=>summary.services.find(r=>r.service_id===service);
const workerIncident=e=>e.kind==='node' && e.target===node && e.rule_version==='heartbeat-v1';
async function run() {
  await fs.mkdir(values.out);
  const browser=await browserModule().chromium.launch({channel:'chrome',headless:true});
  try {
    const page=await browser.newPage({viewport,deviceScaleFactor:1,timezoneId:'Asia/Seoul'});
    page.setDefaultTimeout(2200);
    let loads=0;
    page.on('framenavigated', f=>{if(f===page.mainFrame())loads++;});
    const frames=new Map();
    page.on('response',async res=>{
      const u=new URL(res.url()), key=u.pathname.replace('/api/v1/','');
      if(u.search || !Object.values(keys).includes(key) || !res.ok())return;
      const data=await res.json().catch(()=>null);
      if(!data)return;
      frames.set(key,data);
      if(key===keys.summary){
        const r=payment(data);
        record.summary_observations.push({at:data.generated_at,status:r.status,reason:r.reason,
          event_id:r.event_id,sample:r.sample,counts:data.counts});
      }
    });
    async function read(route) {
      const res=await page.request.get(new URL('/api/v1/'+route,origin).href,{timeout:6500});
      assert.equal(res.status(),200,route);return res.json();
    }
    const doc=await page.goto(origin,{timeout:15000});
    assert.equal(doc.status(),200);
    record.html_sha256=digest(await doc.body());assert.equal(record.html_sha256,digest(await fs.readFile(htmlPath)));
    await page.locator('#trend-service').selectOption(service);
    assert.equal(await page.getByLabel('서비스 중단만').isChecked(),false);
    const prior=new Set();
    async function take(stage) {
      const summary=frames.get(keys.summary),incidents=frames.get(keys.incidents),trends=frames.get(keys.trends);
      assert.ok(summary && incidents && trends);
      const row=payment(summary),baseline=record.scenes.normal, stopped=record.scenes.stopped;
      const finished=stage==='recovered', healthy=stage==='normal'||finished;
      const list=finished?incidents.recent_recovered:incidents.open;
      const event=list.find(e=>workerIncident(e) && (stopped?e.event_id===stopped.event.event_id:!prior.has(e.event_id)));
      if(stage==='normal') assert.ok(!event);
      else {
        assert.ok(event && event.service_ids.includes(service));
        assert.equal(event.severity,'WARNING');
        assert.ok(event.opening.summary.includes('20초') && event.opening.summary.includes(service));
      }
      if(healthy){assert.equal(summary.counts.UP,10);assert.equal(row.status,'UP');}
      if(stage==='payment-impact') {
        assert.equal(row.status,'DOWN');assert.ok(incidents.open.some(e=>e.event_id===row.event_id && e.kind==='availability'));
      }
      const [nodes,state,resources,paths]=await Promise.all(['node-state','payment-state','resources/latest','path-state'].map(read));
      const worker=nodes.nodes.find(n=>n.node_id===node), others=nodes.nodes.filter(n=>n.node_id!==node);
      assert.equal(worker.status,healthy?'HEALTHY':'SUSPECTED');
      assert.deepEqual(others.filter(n=>n.status==='HEALTHY').map(n=>n.node_id).sort(),['e5-server','e5-worker-a']);
      const pods=resources.resources.filter(r=>r.namespace==='boutique'&&r.scope==='pod'&&r.service_id===service);
      const stored=event && nodes.events.find(e=>e.event_id===event.event_id);
      if(healthy) {
        assert.equal(state.status,'UP');assert.ok(row.sample.ready_endpoints>=1);assert.equal(row.sample.probe_result,'success');
        assert.ok(pods.length);
        if(!finished) {assert.equal(pods.length,1);assert.equal(pods[0].node_id,node);}
        for(const id of ['checkoutservice','payment-probe']){
          const p=paths.paths.find(p=>p.source_id===id && p.destination_id===service && p.port===50051 && p.method==='tcp_connect');
          assert.equal(p.status,'NORMAL');assert.equal(p.result,'success');
        }
      }
      if(event) {
        assert.equal(stored.opened_at,event.opened_at);assert.equal(stored.recovered_at,event.recovered_at);
        assert.deepEqual(event.opening.sample_ids,stored.opening_sample_ids);
        assert.ok(stored.affected_services.some(p=>p.pod_uid===baseline.pods[0].pod_uid&&p.service_id===service));
        assert.ok(Date.parse(event.opened_at)-Date.parse(stored.last_heartbeat_at)>=20000);
        if(finished){
          assert.deepEqual(event.opening,stopped.event.opening);assert.ok(!incidents.open.some(e=>e.event_id===event.event_id));
          assert.equal(stored.recovery_sample_ids.length,2);assert.deepEqual(event.recovery.sample_ids,stored.recovery_sample_ids);
        }
      }
      if(stage==='payment-impact') assert.equal(state.status,'DOWN');
      const sample=await read('services/paymentservice/samples/'+row.sample.sample_id);assert.deepEqual(sample,row.sample);
      const overview=await readView(page);checkView(summary,overview,true);
      const panels=await matchPanels(page,incidents,'',true);const charts=await matchCharts(page,trends,service,true);
      const captured_at=utc(), png=await page.screenshot();
      assert.equal(summary,frames.get(keys.summary));assert.equal(incidents,frames.get(keys.incidents));assert.equal(trends,frames.get(keys.trends));
      assert.equal(loads,1);
      const scene={captured_at,summary,incidents,trends,overview,panels,charts,worker,controls:others,pods,
        event:event??null,node_event:stored??null,payment_state:state,payment_sample:sample,paths:paths.paths,png_sha256:digest(png)};
      if(stage==='normal'){
        for(const e of nodes.events) prior.add(e.event_id);
        scene.prior_node_ids=[...prior];
      }else if(stage!=='payment-impact'){
        const group=finished?'recovered':'open',dialog=page.locator('#incident-detail');
        await page.locator('#incident-'+group+' .incident-more').click();
        try{
          const item=dialog.locator('[data-event-id="'+event.event_id+'"]');
          await item.scrollIntoViewIfNeeded();const text=await item.innerText();
          for(const s of [event.event_id,event.opening.summary,node,service])assert.ok(text.includes(s));
          if(finished)assert.ok(text.includes(event.recovery.summary));
          const detail=await page.screenshot();scene.detail={text,png_sha256:digest(detail)};
          await publish(stage+'-detail.png',detail);
        }finally{await dialog.locator('form button').click();}
      }
      record.scenes[stage]=scene;
      await save();await publish(stage+'.png',png);console.log(stage,captured_at,row.status);
    }
    for(const milestone of ['normal','stopped','recovered']) {
      const end=Date.now()+(milestone==='normal'?90000:1200000);
      while(!record.scenes[milestone]){
        let stage=milestone;
        if(milestone==='recovered'&&!record.scenes['payment-impact']){
          const s=frames.get(keys.summary),feed=frames.get(keys.incidents);
          if(s && payment(s).status==='DOWN' && feed.open.some(e=>workerIncident(e)))stage='payment-impact';
        }
        try{await take(stage);}
        catch(e){if(Date.now()>=end)throw e;await delay(500);}
      }
    }
    const first=record.scenes.normal,last=record.scenes.recovered;
    record.page_loads=loads;
    const query=new URLSearchParams({node_id:node,start:record.scenes.stopped.node_event.opening_heartbeat.observed_at,
      end:last.summary.generated_at});
    record.heartbeat_history=(await read('node-history?'+query)).heartbeats;
    const before=new Set(first.payment_state.events.map(e=>e.event_id));
    record.payment_proofs=[];
    const avail=await read('incidents?kind=availability');
    for(const e of avail.recent_recovered.filter(e=>e.target===service&&!before.has(e.event_id))){
      record.payment_proofs.push({event:e,samples:await sampleProof(page,origin,e)});
    }
    record.completed_at=utc();await save();
  }catch(e){record.error=e.message;await save();throw e;}
  finally{await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
