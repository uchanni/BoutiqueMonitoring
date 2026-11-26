// Read-only browser capture. Published stage PNGs also signal the operator's separate run.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {parseArgs} = require('node:util');
const {setTimeout: delay} = require('node:timers/promises');
const {browserModule,checkView,readView,htmlPath,viewport,digest} = require('./verify_overview.cjs');
const {matchPanels} = require('./verify_incidents.cjs');
const {matchCharts} = require('./verify_service_trends.cjs');
const {values} = parseArgs({options:{url:{type:'string'},out:{type:'string'},experiment:{type:'string',default:'e3'}}});
assert.ok(values.url && values.out, 'use --url COLLECTOR_URL --out NEW_DIRECTORY');
const origin = new URL('/',values.url).href;
assert.ok(['e3','e4'].includes(values.experiment));
const failure=values.experiment==='e4';
const activeStage=failure?'blocked':'delay', rule=failure?'path-failure-v1':'path-latency-v1';
const source='checkoutservice', control='payment-probe', dest='paymentservice';
const targetName = 'checkoutservice → paymentservice:50051 (TCP)';
const api='/api/v1/', summaryPath=api+'services/summary', incidentPath=api+'incidents', trendPath=api+'services/'+source+'/trends';
const utc=()=>new Date().toISOString();
const record={source:'actual E5 browser and read-only Collector GET',url:origin,viewport,experiment:values.experiment,scenes:{}};
async function publish(name, bytes) {
  const file=path.join(values.out,name);
  await fs.writeFile(file+'.tmp',bytes);
  await fs.rename(file+'.tmp',file);
}
const store=()=>publish('capture.json',JSON.stringify(record,null,2)+'\n');
function relevant(row, src) {
  return row.source_id===src && row.destination_id===dest && row.port===50051 && row.method==='tcp_connect';
}
async function main() {
  await fs.mkdir(values.out);
  const browser=await browserModule().chromium.launch({channel:'chrome',headless:true});
  try {
    const page=await browser.newPage({viewport,deviceScaleFactor:1,timezoneId:'Asia/Seoul'});
    page.setDefaultTimeout(2400);
    let navigations=0;
    page.on('framenavigated',f=>{if(f===page.mainFrame()) navigations++;});
    const frames=new Map();
    page.on('response',async res=>{
      const u=new URL(res.url());
      if (u.search || ![summaryPath,incidentPath,trendPath].includes(u.pathname)) return;
      const data=res.ok() && await res.json().catch(()=>null);
      if (data) frames.set(u.pathname,data);
    });
    async function read(endpoint) {
      const res=await page.request.get(new URL(api+endpoint,origin).href,{timeout:5000});
      assert.equal(res.status(),200,endpoint);
      return res.json();
    }
    const doc=await page.goto(origin,{timeout:15000});
    assert.equal(doc.status(),200);
    record.html_sha256=digest(await doc.body());
    assert.equal(record.html_sha256,digest(await fs.readFile(htmlPath)));
    await page.locator('#trend-service').selectOption(source,{timeout:15000});
    assert.equal(await page.getByLabel('서비스 중단만').isChecked(),false);
    const prior=new Set();
    for (const stage of ['normal',activeStage,'recovered']) {
      const end=Date.now()+(stage===activeStage?900000:180000);
      const active=stage===activeStage;
      while(true) {
        try {
          const summary=frames.get(summaryPath), incidents=frames.get(incidentPath), trends=frames.get(trendPath);
          assert.ok(summary && incidents && trends);
          const checkout=summary.services.find(r=>r.service_id===source);
          const payment=summary.services.find(r=>r.service_id===dest);
          assert.equal(checkout.status,active?'WARN':'UP');
          assert.equal(payment.sample.probe_result,'success'); assert.ok(payment.sample.ready_endpoints>=1);
          assert.equal(payment.status,active?'WARN':'UP');
          assert.equal(summary.counts.DOWN,0);
          const items=incidents[stage==='recovered'?'recent_recovered':'open'];
          const event=items.find(e=>e.rule_version===rule && e.target===targetName &&
            (stage==='recovered'?e.event_id===record.scenes[activeStage].event.event_id:!prior.has(e.event_id)));
          if (stage==='normal') assert.ok(!event);
          else {
            assert.ok(event && event.severity===(failure?'CRITICAL':'WARNING'));
            assert.equal(event.opening.sample_ids.length,3);
            assert.ok(event.opening.summary.includes(failure?'TCP 오류 또는 Timeout 3회 연속':'250 ms'));
            if (active) for (const svc of [checkout,payment]) assert.ok(svc.warnings.some(w=>w.event_id===event.event_id));
            else {
              assert.equal(event.recovery.sample_ids.length,2);
              assert.equal(event.opened_at,record.scenes[activeStage].event.opened_at);
              assert.deepEqual(event.opening,record.scenes[activeStage].event.opening);
              assert.ok(!incidents.open.some(e=>e.event_id===event.event_id));
            }
          }
          const overview=await readView(page);checkView(summary,overview,true);
          const panels=await matchPanels(page,incidents,'',true);
          const charts=await matchCharts(page,trends,source,true);
          const [paths,paymentState,availability]=await Promise.all([read('path-state'),read('payment-state'),read('incidents?kind=availability')]);
          assert.ok(!availability.open.some(e=>e.service_ids.includes(dest)));
          if (stage!=='normal') {
            const before=record.scenes.normal.payment_state.events.map(e=>e.event_id);
            assert.ok(paymentState.events.every(e=>before.includes(e.event_id)), 'new payment availability incident');
          }
          assert.equal(paymentState.status,'UP');
          const target=paths.paths.find(p=>relevant(p,source)),reference=paths.paths.find(p=>relevant(p,control));
          assert.equal(reference.status,'NORMAL');assert.equal(reference.result,'success');assert.ok(reference.latency_ms<=250);
          if (failure && active) {
            assert.equal(target.status,'FAILED');assert.ok(['error','timeout'].includes(target.result));assert.equal(target.latency_ms,null);
          } else {
            assert.equal(target.status,active?'WARN':'NORMAL');assert.equal(target.result,'success');
            assert.ok(active?target.latency_ms>250:target.latency_ms<=250);
          }
          const stored=event && paths.events.find(e=>e.event_id===event.event_id && relevant(e,source));
          if (event) {
            assert.equal(stored.opened_at,event.opened_at);assert.equal(stored.recovered_at,event.recovered_at);
            assert.deepEqual(stored.opening_sample_ids,event.opening.sample_ids);
            if (!active) assert.deepEqual(stored.recovery_sample_ids,event.recovery.sample_ids);
          }
          const captured_at=utc(), png=await page.screenshot({timeout:2200});
          assert.equal(frames.get(summaryPath),summary);assert.equal(frames.get(incidentPath),incidents);
          assert.equal(frames.get(trendPath),trends);assert.equal(navigations,1);
          const scene={captured_at,summary,incidents,trends,overview,panels,charts,target,control:reference,
            payment_state:paymentState,availability,event:event??null,path_event:stored??null,path_state_at:paths.window_end,png_sha256:digest(png)};
          if (stage==='normal') {
            for(const e of paths.events) prior.add(e.event_id);
            scene.prior_ids=[...prior];
          } else {
            const group=active?'open':'recovered', dialog=page.locator('#incident-detail');
            await page.locator('#incident-'+group+' .incident-more').click();
            try {
              const row=dialog.locator('[data-event-id="'+event.event_id+'"]');
              await row.scrollIntoViewIfNeeded();
              const text=await row.innerText();
              for(const expected of [event.target,event.opening.summary,event.event_id]) assert.ok(text.includes(expected));
              if (!active) assert.ok(text.includes(event.recovery.summary));
              const detail=await page.screenshot();
              await publish(stage+'-detail.png',detail);
              scene.detail={text,sha256:digest(detail)};
            } finally {await dialog.locator('form button').click();}
          }
          record.scenes[stage]=scene;
          await store();await publish(stage+'.png',png);
          console.log(stage,captured_at,event?.event_id ?? '');
          break;
        } catch(error) {
          if (Date.now()>end) throw error;
          await delay(400);
        }
      }
    }
    const first=record.scenes.normal,last=record.scenes.recovered;
    const query=new URLSearchParams({start:first.target.last_observed_at,end:last.path_state_at});
    record.history={};
    for(const src of [source,control]){
      query.set('source_id',src);
      record.history[src]=(await read('path-history?'+query)).samples.filter(r=>relevant(r,src));
    }
    const event=last.event, raw=record.history[source];
    for(const [phase,n] of [['opening',3],['recovery',2]]) {
      const samples=event[phase].sample_ids.map(id=>raw.find(r=>r.sample_id===id));
      assert.equal(samples.length,n);
      const slots=samples.map(r=>Math.floor(Date.parse(r.observed_at)/5000));
      for (const [i,s] of samples.entries()){
        assert.equal(s.voted,1);assert.equal(slots[i],slots[0]+i);
        if (failure && phase==='opening') {
          assert.ok(['error','timeout'].includes(s.result));assert.equal(s.latency_ms,null);
          assert.ok(event.opening.summary.includes(s.result));
        } else {
          assert.equal(s.result,'success');assert.ok(phase==='opening'?s.latency_ms>250:s.latency_ms<=250);
          assert.ok(event[phase].summary.includes(String(Number(s.latency_ms.toFixed(3)))+' ms'));
        }
      }
    }
    record.page_loads=navigations;record.completed_at=utc();await store();
  } catch(error){ record.error=error.message;await store();throw error;}
  finally {await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
