// Read the live service map without intercepting its requests. Each PNG signals a completed stage.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {parseArgs} = require('node:util');
const {setTimeout: wait} = require('node:timers/promises');
const {browserModule, digest, viewport} = require('./verify_overview.cjs');

const source = 'checkoutservice', destination = 'paymentservice', control = 'payment-probe';
const routeSelector = '[data-source="checkoutservice"][data-destination="paymentservice"]';
const options = {url:{type:'string'}, out:{type:'string'}, experiment:{type:'string'}, verify:{type:'string'}};
const {values} = parseArgs({options});

function pathMatches(row, name) {
  return row.source_id === name && row.destination_id === destination && row.port === 50051 && row.method === 'tcp_connect';
}
function startTime(end) {
  // Collector timestamps use six fractional digits. Retain all digits at the open boundary.
  return new Date(Date.parse(end) - 300_000).toISOString().slice(0, 23) + end.slice(23);
}
function expectStreak(event, phase, rows) {
  const ids = event[phase + '_sample_ids'];
  assert.equal(ids.length, phase === 'opening' ? 3 : 2);
  const streak = ids.map(id => rows.find(r => r.sample_id === id));
  for (const [i, row] of streak.entries()) {
    assert.ok(row && row.voted === 1);
    assert.equal(row.agent_id, streak[0].agent_id);
    assert.equal(row.boot_id, streak[0].boot_id);
    assert.equal(row.source_pod_uid, streak[0].source_pod_uid);
    assert.equal(Math.floor(Date.parse(row.observed_at)/5000), Math.floor(Date.parse(streak[0].observed_at)/5000) + i);
    if (phase === 'recovery') assert.ok(row.result === 'success' && row.latency_ms <= 250);
    else if (event.rule_version === 'path-latency-v1') assert.ok(row.result === 'success' && row.latency_ms > 250);
    else assert.equal(row.result, 'timeout');
  }
}
function verifyStage(scene, experiment, stage, activeEvent) {
  const {map, raw, control_sample: ctl, screen, event} = scene;
  const end = map.generated_at, start = startTime(end);
  const active = stage === 'delay' || stage === 'blocked';
  const expected = !active ? 'NORMAL' : (experiment === 'e3' ? 'WARN' : 'FAILED');
  const edge = map.edges.find(e => e.source === source && e.destination === destination);
  assert.ok(edge, 'missing prior real checkout → payment connection');
  assert.equal(raw.generated_at, end);
  assert.equal(map.window_seconds, 300);
  assert.equal(map.nodes.length, 10);
  const counts = new Map();
  for (const r of raw.observations) {
    assert.ok(r.observed_at > start && r.observed_at <= end && r.received_at <= end);
    assert.ok(r.bytes_received > 0 && r.bytes_sent > 0);
    const key = r.source+'/'+r.destination;
    counts.set(key,(counts.get(key) ?? 0) + 1);
  }
  for (const e of map.edges) {
    assert.equal(e.observations,counts.get(e.source+'/'+e.destination) ?? 0);
    if (e !== edge && !(e.source === source && e.destination === 'shippingservice')) assert.equal(e.quality,null);
  }
  if (stage === 'normal') assert.ok(edge.observations > 0, 'need a live data-bearing socket for the baseline');
  if (!edge.observations) assert.ok(['active_incident','recent_recovery'].includes(edge.visibility_reason));
  const q = edge.quality;
  assert.ok(q && pathMatches(q, source));
  assert.equal(q.source, 'active_tcp_probe');
  assert.equal(q.status, expected);
  const rows = raw.path_samples.filter(r => pathMatches(r, source));
  for (const r of rows) {
    assert.ok(pathMatches(r,source));
    assert.ok(r.observed_at > start && r.observed_at <= end && r.received_at <= end);
  }
  const ids = rows.map(r => r.sample_id).sort((a,b)=>a-b);
  assert.equal(new Set(ids).size, ids.length);
  assert.deepEqual([...q.sample_ids].sort((a,b)=>a-b),ids);
  assert.deepEqual(scene.path_history_ids, ids);
  const successes = rows.filter(r=>r.result === 'success').map(r=>r.latency_ms).sort((a,b)=>a-b);
  assert.equal(q.p95_ms, successes.length ? successes[Math.ceil(.95 * successes.length)-1] : null);
  assert.equal(q.timeout_count, rows.filter(r=>r.result === 'timeout').length);
  assert.equal(q.error_count, rows.filter(r=>r.result === 'error').length);
  assert.equal(q.attempt_count, rows.filter(r=>r.result !== 'unknown').length);
  assert.equal(q.success_count, successes.length);
  const latest = rows.find(r=>r.sample_id === q.latest_sample_id);
  assert.ok(latest && latest.voted === 1 && latest.observed_at === q.last_observed_at);
  assert.ok(Date.parse(end) - Date.parse(latest.observed_at) < 15_000);
  assert.ok(pathMatches(ctl, control) && ctl.result === 'success' && ctl.voted === 1 && ctl.latency_ms <= 250);
  assert.ok(ctl.source_pod_uid !== latest.source_pod_uid && Date.parse(end) - Date.parse(ctl.observed_at) < 15_000);
  const payment = map.payment_availability, p = raw.payment_sample;
  assert.equal(payment.status, 'UP');
  assert.equal(payment.source_id, control);
  assert.equal(payment.sample_id, p.id);
  assert.equal(payment.ready_endpoints, p.ready_endpoints);
  assert.ok(p.ready_endpoints > 0 && p.probe_result === 'success' && p.source_id === control);
  assert.ok(p.observed_at <= end && p.received_at <= end);
  assert.equal(screen.status, expected);
  assert.equal(screen.payment,'UP');
  assert.equal(screen.detailStatus, expected);
  assert.ok(screen.label.trim() && screen.visible && screen.stroke !== 'none');
  assert.equal(screen.dash !== 'none', stage === 'blocked');
  assert.ok(screen.paymentText.includes('UP') && screen.paymentProof.includes('Ready '+p.ready_endpoints) && screen.paymentProof.includes('TCP 성공'));
  assert.ok(screen.marker?.includes('arrow'));
  assert.ok(screen.scope.includes('체크아웃 Pod') && screen.scope.includes('능동'));
  const expectedColor={NORMAL:'rgb(20, 105, 83)', WARN:'rgb(165, 76, 3)', FAILED:'rgb(172, 44, 54)'}[expected];
  assert.equal(screen.stroke, expectedColor);
  if (stage === 'blocked') assert.ok(screen.label.includes('Timeout '+q.timeout_count+'/'+q.attempt_count));
  else assert.ok(screen.label.includes('p95 '+displayP95(q.p95_ms)+' ms'));
  assert.ok(screen.p95.includes(String(displayP95(q.p95_ms))), 'screen p95: '+screen.p95+' vs '+q.p95_ms);
  assert.ok(screen.timeouts.replace(/\s/g,'').includes(q.timeout_count+'/'+q.attempt_count), 'screen timeout ratio: '+screen.timeouts);
  assert.deepEqual(screen.edges,map.edges.map(e=>[e.source,e.destination,e.quality?.status ?? 'UNMEASURED']).sort());
  assert.deepEqual(screen.nodes,map.nodes.map(n=>n.service_id).sort());
  if (stage === 'normal') {
    assert.deepEqual(q.open_event_ids, {});
    assert.equal(event,null);
    return;
  }
  const rule = experiment === 'e3' ? 'path-latency-v1' : 'path-failure-v1';
  assert.ok(event && pathMatches(event, source) && event.rule_version === rule);
  assert.ok(event.opened_at <= end);
  assert.ok(screen.detail.includes(event.event_id));
  expectStreak(event, 'opening', rows);
  if (active) {
    assert.equal(q.open_event_ids[rule],event.event_id);
    assert.equal(event.recovered_at,null);
    if (stage === 'delay') assert.ok(q.p95_ms > 250);
    else assert.ok(q.timeout_count >= 3);
  } else {
    assert.equal(event.event_id,activeEvent.event_id);
    assert.deepEqual(event.opening_sample_ids,activeEvent.opening_sample_ids);
    assert.ok(event.recovered_at && event.recovered_at <= end);
    assert.deepEqual(q.open_event_ids, {});
    expectStreak(event, 'recovery', rows);
  }
}
function displayP95(value) { return new Intl.NumberFormat('ko-KR',{maximumFractionDigits:2}).format(value); }
async function readScreen(page) {
  return page.evaluate(sel=>{
    const el=id=>document.getElementById(id);
    const line=document.querySelector('#directions path'+sel), detail=el('quality-detail'), label=el('quality-label'), payment=el('payment-state');
    if (!line || !label || !detail || !payment) return null;
    const shown=node=>{
      const b=node.getBoundingClientRect();return b.width>0 && b.height>0 && b.left>=0 && b.top>=0 && b.right<=innerWidth+1 && b.bottom<=innerHeight+1;
    };
    const style=getComputedStyle(line);
    return {status:line.dataset.status, detailStatus:detail.dataset.status, payment:payment.dataset.status,
      paymentText:payment.textContent.trim(), label:label.textContent.trim(), detail:detail.innerText,
      p95:el('quality-p95').textContent.trim(), timeouts:el('quality-timeouts').textContent.trim(),
      marker:line.getAttribute('marker-end'),scope:detail.parentElement.querySelector('.panel-head').textContent.trim(),
      paymentProof:el('payment-proof').textContent.trim(),
      stroke:style.stroke,dash:style.strokeDasharray,visible:[line,label,detail,payment].every(shown),
      edges:Array.from(document.querySelectorAll('#directions path[data-source]'),p=>[p.dataset.source,p.dataset.destination,p.dataset.status]).sort(),
      nodes:Array.from(document.querySelectorAll('#graph g[data-service-id]'),g=>g.dataset.serviceId).sort()};
  },routeSelector);
}
async function capture() {
  const {url, out, experiment} = values;
  assert.ok(url && out && ['e3','e4'].includes(experiment),'--url ORIGIN --out NEW_DIRECTORY --experiment e3|e4');
  await fs.mkdir(path.dirname(path.resolve(out)),{recursive:true});
  await fs.mkdir(out);
  const browser = await browserModule().chromium.launch({channel:'chrome'});
  try {
    const page = await browser.newPage({viewport,deviceScaleFactor:1,timezoneId:'UTC'});
    page.setDefaultTimeout(5000);
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    const doc=await page.goto(new URL('/topology',url).href), hash=digest(await doc.body());
    assert.equal(doc.status(),200);
    assert.equal(hash,digest(await fs.readFile(path.join(__dirname,'../src/dashboard/topology.html'))));
    async function get(endpoint, query={}) {
      const u=new URL('/api/v1/'+endpoint,url); u.search=new URLSearchParams(query);
      const res=await page.request.get(u.href); assert.equal(res.status(),200,u.pathname); return res.json();
    }
    const record={experiment,source:'live browser and Collector; no intercepted requests',viewport,browser:browser.version(),html_sha256:hash,scenes:{}};
    const active=experiment==='e3'?'delay':'blocked';
    for (const stage of ['normal',active,'recovered']) {
      const deadline=Date.now()+240000;
      let last='', checkedAt='';
      for (;;) {
        try {
          const stamp=await page.locator('#graph').getAttribute('data-generated-at');
          assert.ok(stamp,'waiting for map');
          if (stamp === checkedAt && Date.now() < deadline) { await wait(400); continue; }
          checkedAt=stamp;
          const [map,raw,state,history,screen]=await Promise.all([
            get('topology',{end:stamp}), get('topology/observations',{end:stamp}), get('path-state'),
            get('path-history',{start:new Date(Date.parse(stamp)-301000).toISOString(),end:new Date(Date.parse(stamp)+1000).toISOString()}),
            readScreen(page)
          ]);
          assert.ok(screen,'waiting for observed route and quality fields');
          const latestRows=history.samples.filter(r=>r.observed_at>startTime(stamp) && r.observed_at<=stamp && r.received_at<=stamp);
          const target=latestRows.filter(r=>pathMatches(r,source)),reference=latestRows.filter(r=>pathMatches(r,control) && r.voted);
          const rule=experiment==='e3'?'path-latency-v1':'path-failure-v1';
          const edge=map.edges.find(e=>e.source===source && e.destination===destination);
          const eventId=stage==='recovered'?record.scenes[active].event.event_id:edge?.quality?.open_event_ids[rule];
          const event=state.events.find(e=>e.event_id===eventId) ?? null;
          const scene={map,raw,control_sample:reference.at(-1),screen,event,
            path_history_ids:target.map(r=>r.sample_id).sort((a,b)=>a-b)};
          verifyStage(scene,experiment,stage,record.scenes[active]?.event);
          const png=await page.screenshot();
          assert.equal(await page.locator('#graph').getAttribute('data-generated-at'),stamp);
          assert.deepEqual(errors,[]);
          scene.png_sha256=digest(png); record.scenes[stage]=scene;
          await fs.writeFile(path.join(out,'capture.tmp'),JSON.stringify(record,null,2)+'\n');
          await fs.rename(path.join(out,'capture.tmp'),path.join(out,'capture.json'));
          await fs.writeFile(path.join(out,stage+'.tmp'),png);
          await fs.rename(path.join(out,stage+'.tmp'),path.join(out,stage+'.png'));
          console.log(stage,stamp,scene.map.edges.length,screen.status,screen.p95,screen.timeouts,eventId || '');
          break;
        } catch(error) {
          if (Date.now()>deadline) throw error;
          if (error.message !== last) { console.log(stage,'waiting:',error.message.split('\n')[0]);last=error.message; }
          await wait(900);
        }
      }
    }
  } finally { await browser.close(); }
}
async function replay(dir) {
  const record=JSON.parse(await fs.readFile(path.join(dir,'capture.json')));
  const active=record.experiment==='e3'?'delay':'blocked';
  for (const stage of ['normal',active,'recovered']) {
    const scene=record.scenes[stage];
    verifyStage(scene,record.experiment,stage,record.scenes[active].event);
    assert.equal(scene.png_sha256,digest(await fs.readFile(path.join(dir,stage+'.png'))));
  }
  const queue=JSON.parse(await fs.readFile(path.join(dir,'queue.json')));
  const receipt=JSON.parse(await fs.readFile(path.join(dir,'order.json')));
  const normal=record.scenes.normal, fault=record.scenes[active], recovered=record.scenes.recovered;
  assert.ok(receipt.order_id && receipt.http_status['/cart/checkout']===200);
  assert.ok(Date.parse(receipt.completed_at) <= Date.parse(normal.map.generated_at));
  assert.ok(normal.map.generated_at < queue.applied_at && queue.applied_at <= fault.event.opened_at);
  assert.ok(fault.map.generated_at >= fault.event.opened_at && fault.map.generated_at <= queue.restored_at);
  assert.ok(queue.restored_at <= recovered.event.recovered_at && recovered.event.recovered_at <= recovered.map.generated_at);
  assert.equal(queue.experiment,record.experiment);
  assert.equal(queue.port,50051);
  assert.equal(record.experiment==='e3' ? queue.delay_ms : queue.loss_percent,record.experiment==='e3' ? 350 : 100);
  assert.deepEqual(queue.before,queue.after);
  assert.equal(queue.remaining_root_filters,'');
  assert.ok(fault.event.opening_sample_ids.every(id=>fault.raw.path_samples.find(r=>r.sample_id===id).source_pod_uid===queue.pod_uid));
  assert.ok(normal.raw.observations.some(r=>r.source===source && r.destination===destination && r.source_pod_uid===queue.pod_uid));
  assert.notEqual(record.scenes[active].screen.stroke,record.scenes.normal.screen.stroke);
  assert.equal(record.scenes.recovered.screen.stroke,record.scenes.normal.screen.stroke);
  console.log(record.experiment,'verified 3 screenshots, sample windows, payment UP and incident recovery');
}
(values.verify ? replay(values.verify) : capture()).catch(e=>{console.error(e);process.exitCode=1;});
