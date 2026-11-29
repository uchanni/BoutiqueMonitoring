// Capture both checkout routes from one live tab, publishing each PNG after its API evidence.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {parseArgs} = require('node:util');
const {setTimeout: wait} = require('node:timers/promises');
const {browserModule, digest, viewport} = require('./verify_overview.cjs');

async function capture(url, out) {
  const browser = await browserModule().chromium.launch({channel:'chrome'});
  try {
    await fs.mkdir(out,{recursive:true});
    await fs.access(path.join(out,'order.json'));
    const page = await browser.newPage({viewport,deviceScaleFactor:1,timezoneId:'UTC'});
    const doc = await page.goto(new URL('/topology', url).href);
    assert.equal(doc.status(),200);
    const htmlHash = digest(await doc.body());
    const events = {};
    async function get(endpoint, params={}) {
      const u = new URL('/api/v1/'+endpoint,url);
      u.search = new URLSearchParams(params);
      const r = await page.request.get(u.href);
      assert.equal(r.status(),200);
      return r.json();
    }
    for (const [stage,status] of Object.entries({normal:'NORMAL',delay:'WARN','delay-recovered':'NORMAL',blocked:'FAILED',recovered:'NORMAL'})) {
      const deadline = Date.now()+180000;
      let previous = '';
      for (;;) {
        try {
          const end = await page.locator('#graph').getAttribute('data-generated-at');
          assert.ok(end);
          const [map,raw,state,summary] = await Promise.all([get('topology',{end}),get('topology/observations',{end}),get('path-state'),get('services/summary')]);
          const cards = await page.evaluate(()=>['','shipping-'].map(prefix=>{
            const get = id=>document.getElementById(prefix+id);
            const card=get('quality-detail'), label=get('quality-label'), id=card.dataset.destination;
            const line=document.querySelector('#directions path[data-source="checkoutservice"][data-destination="'+id+'"]');
            const visible = el=>{const r=el.getBoundingClientRect(); return r.width>0 && r.height>0 && r.top>=0 && r.bottom<=innerHeight && r.left>=0 && r.right<=innerWidth;};
            return {id,status:card.dataset.status,text:card.innerText,p95:get('quality-p95').textContent,timeouts:get('quality-timeouts').textContent,
              visible:!!line && [card,label,line].every(visible),line:line?.dataset.status,label:label.textContent};
          }));
          for (const card of cards) {
            const e=map.edges.find(e=>e.source==='checkoutservice' && e.destination===card.id);
            assert.ok(e?.observations>0,'need an observed app socket for '+card.id);
            const q=e.quality;
            const expected=card.id==='paymentservice'?'NORMAL':status;
            assert.equal(q?.status,expected);
            assert.equal(card.status,expected);
            assert.equal(card.line,expected);
            assert.ok(card.visible,'both route cards and labels must fit');
            assert.equal(card.timeouts,q.timeout_count+' / '+q.attempt_count);
            assert.equal(card.p95, new Intl.NumberFormat('ko-KR',{maximumFractionDigits:2}).format(q.p95_ms)+' ms');
            if (card.id==='shippingservice') {
              if (stage==='delay' || stage==='blocked') {
                const id=q.open_event_ids[stage==='delay'?'path-latency-v1':'path-failure-v1'];
                assert.ok(id && card.text.includes(id));
                assert.ok(stage==='delay'?q.p95_ms>250:q.timeout_count>=3);
                events[stage]=id;
              } else if (stage!=='normal') {
                const id=events[stage==='recovered'?'blocked':'delay'];
                assert.equal(q.recent_recovery?.event_id,id);
                assert.ok(card.text.includes(id));
              }
            }
          }
          const shipping=summary.services.find(r=>r.service_id==='shippingservice');
          assert.ok(shipping.sample?.ready_endpoints>0 && shipping.sample.probe_result==='success' && !shipping.event_id);
          assert.equal(map.payment_availability.status,'UP');
          const png=await page.screenshot();
          assert.equal(await page.locator('#graph').getAttribute('data-generated-at'),end);
          const scene={end,map,raw,state,shipping,summary_at:summary.generated_at,cards,events:{...events},html_sha256:htmlHash,
            browser:browser.version(),viewport,png_sha256:digest(png)};
          await fs.writeFile(path.join(out,stage+'.json'),JSON.stringify(scene,null,2)+'\n',{flag:'wx'});
          await fs.writeFile(path.join(out,stage+'.tmp'),png,{flag:'wx'});
          await fs.rename(path.join(out,stage+'.tmp'),path.join(out,stage+'.png'));
          console.log(stage,end);
          break;
        } catch(e) {
          if (e.code==='EEXIST' || Date.now()>=deadline) throw e;
          if (previous!==e.message) console.log(stage,e.message.split('\n')[0]);
          previous=e.message;
          await wait(700);
        }
      }
    }
  } finally { await browser.close(); }
}
const {values}=parseArgs({options:{url:{type:'string'},out:{type:'string'}}});
capture(values.url,values.out).catch(e=>{console.error(e);process.exitCode=1;});
