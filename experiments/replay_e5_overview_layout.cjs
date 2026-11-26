// Render previously captured E5 JSON in the repo HTML. All browser requests are intercepted.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {parseArgs,promisify} = require('node:util');
const {execFile} = require('node:child_process');
const {browserModule,readView,checkView,htmlPath,digest,viewport,until} = require('./verify_overview.cjs');
const {matchCharts} = require('./verify_service_trends.cjs');
const {matchPanels} = require('./verify_incidents.cjs');
const stages = ['normal','stopped','payment-impact','recovered'];
const urls = {'/api/v1/services/summary':'summary','/api/v1/services/paymentservice/trends':'trends','/api/v1/incidents':'incidents'};
const {values} = parseArgs({options:{out:{type:'string'}}});
assert.ok(values.out,'provide --out NEW_DIRECTORY');
const repo = path.resolve(__dirname,'..');
const source = 'evidence/dashboard/node-stop-overview-live-01/capture.json';
const origin = 'http://e5-replay.test/';
async function metrics(page) {
  return page.evaluate(() => {
    const rect = r => ({left:r.left,right:r.right,top:r.top,bottom:r.bottom});
    const box = el => rect(el.getBoundingClientRect());
    const texts = el => {
      const range = document.createRange();
      range.selectNodeContents(el);
      return [...range.getClientRects()].filter(r=>r.width>0 && r.height>0).map(rect);
    };
    const row = document.querySelector('#services [data-service-id="paymentservice"]');
    const badge = row.querySelector('.pill'), cell = badge.closest('td'), reason = row.querySelector('.reason span');
    const rects = texts(reason), badgeBox = box(badge), cellBox = box(cell);
    const rows = [...document.querySelectorAll('#services tr')].map(box);
    const counter = document.querySelector('#counts [data-state="UNKNOWN"]');
    const label = counter.querySelector('span');
    const word = document.createRange();
    const start = label.textContent.indexOf('불가');
    word.setStart(label.firstChild,start);
    word.setEnd(label.firstChild,start + '불가'.length);
    const unknownCounter = {label:label.textContent,label_lines:texts(label),word_lines:[...word.getClientRects()].map(rect),
      count:box(counter.querySelector('strong')),bounds:box(counter)};
    const panel = document.querySelector('#incident-recovered');
    const recovered = {bounds:box(panel),evidence_lines:[]};
    const evidence = panel.querySelector('.incident-entry [data-field="recovery"]');
    if (evidence) recovered.evidence_lines = texts(evidence);
    const alert = document.querySelector('#node-alerts');
    const visible = !!alert && alert.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
    const visibleText = [];
    if (visible) {
      const walker = document.createTreeWalker(alert, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        if (!node.textContent.trim()) continue;
        const range = document.createRange();
        range.selectNodeContents(node);
        const boxes = [...range.getClientRects()].filter(r=>r.width>0 && r.height>0);
        if (!boxes.length) continue;
        // Hit-test both ends of every line, including wrapped IDs and Heartbeat evidence.
        const readable = boxes.every(r=>[r.left+Math.min(1,r.width/2),r.right-Math.min(1,r.width/2)].every(x=>
          node.parentElement.contains(document.elementFromPoint(x,r.top+r.height/2))));
        visibleText.push({text:node.textContent.trim(),readable,lines:boxes.map(rect)});
      }
    }
    return {rows,unknown_counter:unknownCounter,recovered_panel:recovered,badge_text:badge.innerText,reason:reason.innerText,badge:badgeBox,cell:cellBox,badge_lines:texts(badge),
      reason_lines:rects,gap_px:Math.min(...rects.map(r=>r.left))-badgeBox.right,cell_right_margin_px:cellBox.right-badgeBox.right,
      alerts:{visible,text:visible?alert.innerText:'',bounds:visible?box(alert):null,visible_text:visibleText},
      scroll:{x:scrollX,y:scrollY,width:document.documentElement.scrollWidth},dialogs:document.querySelectorAll('dialog[open]').length};
  });
}
async function render(browser, html, record, names, directory, baseline) {
  const page = await browser.newPage({viewport,deviceScaleFactor:1,timezoneId:'Asia/Seoul',serviceWorkers:'block'});
  const served=[], errors=[], scenes={};
  let stage=names[0], loads=0;
  await page.addInitScript(()=>{
    window.replayActions={click:0,scroll:0};
    for (const type of ['click','scroll']) document.addEventListener(type,()=>window.replayActions[type]++,true);
  });
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url());
    if(u.origin===new URL(origin).origin && req.method()==='GET'){
      if(u.pathname==='/' && req.isNavigationRequest()){
        loads++; return route.fulfill({contentType:'text/html; charset=UTF-8',body:html});
      }
      const key=urls[u.pathname];
      if(key && !u.search){
        const data=record.scenes[stage][key]; served.push({stage,key});
        return route.fulfill({json:data});
      }
    }
    errors.push('unexpected request '+req.url());return route.abort();
  });
  try {
    await page.goto(origin);
    await page.evaluate(()=>document.fonts.ready);
    for (stage of names) {
      const s=record.scenes[stage];
      const display=await until(async()=>{
        const overview=await readView(page);
        checkView(s.summary,overview,true);
        const charts=await matchCharts(page,s.trends,'paymentservice',true);
        assert.equal(await page.locator('#incident-asof time').getAttribute('datetime'),s.incidents.generated_at);
        const incidentPanels=await matchPanels(page,s.incidents,'',true);
        const layout=await metrics(page);
        const payment=s.summary.services.find(r=>r.service_id==='paymentservice');
        assert.ok(layout.badge_text.includes(payment.status));
        assert.equal(layout.reason,payment.reason);
        assert.equal(layout.dialogs,0);
        assert.deepEqual(layout.scroll,{x:0,y:0,width:viewport.width});
        if (!baseline) checkLayout(layout,s,stage);
        return {layout,incident_panels:incidentPanels,service_count:overview.services.length,counts:s.summary.counts,
          last_service_bottom:Math.max(...overview.services.map(r=>r.bounds.bottom)),
          charts:charts.charts.map(c=>({metric:c.metric,bounds:c.bounds})),
          payment_status:payment.status,observed_at:payment.last_observed_at,incidents_generated_at:s.incidents.generated_at};
      });
      if (directory) {
        const png=await page.screenshot();
        assert.equal(png.readUInt32BE(16),1440);assert.equal(png.readUInt32BE(20),900);
        await fs.writeFile(path.join(directory,stage+'.png'),png);
        display.png_sha256=digest(png);
      }
      scenes[stage]=display;
    }
    assert.equal(loads,1);assert.deepEqual(errors,[]);
    assert.deepEqual(await page.evaluate(()=>window.replayActions),{click:0,scroll:0});
    for(const name of names)assert.deepEqual(new Set(served.filter(r=>r.stage===name).map(r=>r.key)),new Set(Object.values(urls)));
    return {scenes, page_loads:loads, actions:{click:0,scroll:0},responses:served};
  } finally {await page.close();}
}
async function main() {
  const bytes=await fs.readFile(path.join(repo,source)),record=JSON.parse(bytes);
  const git=promisify(execFile);
  const originalRevision=(await git('git',['log','-1','--format=%H','--',source],{cwd:repo})).stdout.trim();
  const originalHtml=(await git('git',['show',originalRevision+':src/dashboard/overview.html'],{cwd:repo})).stdout;
  assert.equal(digest(originalHtml),record.html_sha256,'original deployed UI hash');
  const html=await fs.readFile(htmlPath);
  const browser=await browserModule().chromium.launch({channel:'chrome',headless:true});
  const parent=path.dirname(values.out);
  await fs.mkdir(parent,{recursive:true});
  const staging=await fs.mkdtemp(path.join(parent,'.e5-layout-'));
  try {
    const before=await render(browser,originalHtml,record,['stopped'],null,true);
    const after=await render(browser,html,record,stages,staging,false);
    const meta={source:'offline browser replay of recorded E5 responses',capture:source,capture_sha256:digest(bytes),
      original_html_revision:originalRevision,original_html_sha256:record.html_sha256,rendered_html_sha256:digest(html),
      browser:browser.version(),viewport,device_scale_factor:1,before,after};
    await fs.writeFile(path.join(staging,'replay.json'),JSON.stringify(meta,null,2)+'\n');
    await fs.rename(staging,values.out);
    console.log(JSON.stringify({previous_gap_px:before.scenes.stopped.layout.gap_px,
      current_gap_px:after.scenes.stopped.layout.gap_px,stages,output:values.out}));
  } finally {await fs.rm(staging,{recursive:true,force:true});await browser.close();}
}
function checkLayout(m, scene, stage) {
  const counter=m.unknown_counter;
  assert.equal(counter.word_lines.length,1,'불가 split across lines in UNKNOWN count');
  assert.ok(counter.word_lines[0].right>counter.word_lines[0].left);
  for (const r of counter.label_lines) {
    assert.ok(r.left>=counter.bounds.left && r.right<counter.count.left &&
      r.top>=counter.bounds.top && r.bottom<=counter.bounds.bottom,'UNKNOWN count label clipped or overlapping');
  }
  assert.equal(m.rows.length,10);
  for (const r of m.rows) assert.ok(r.left>=0 && r.right<=viewport.width && r.top>=0 && r.bottom<=viewport.height);
  assert.ok(m.gap_px>0,'payment badge overlaps reason text: '+m.gap_px+' px');
  for (const r of [m.badge,...m.badge_lines]){
    assert.ok(r.left>=m.cell.left && r.right<=m.cell.right && r.top>=m.cell.top && r.bottom<=m.cell.bottom,
      'payment badge or its text overflows its cell');
  }
  for (const line of m.badge_lines) {
    assert.ok(line.left>=m.badge.left && line.right<=m.badge.right && line.top>=m.badge.top && line.bottom<=m.badge.bottom,
      'badge text is clipped');
  }
  assert.ok(m.alerts.visible, 'node panel hidden');
  const active=scene.incidents.open.find(e=>e.kind==='node'&&e.target==='e5-worker-b');
  if (active) {
    assert.ok(m.alerts.visible,'node evidence must be visible on the initial screen');
    const b=m.alerts.bounds;
    assert.ok(b.top>=0 && b.bottom<=viewport.height && b.left>=0 && b.right<=viewport.width);
    const visible=m.alerts.visible_text.filter(t=>t.readable).map(t=>t.text).join(' ');
    for (const expected of [active.event_id,active.target,'SUSPECTED','paymentservice',active.opening.summary]){
      assert.ok(visible.includes(expected),'node evidence clipped or absent at '+stage+': '+expected);
    }
  } else {
    assert.ok(m.alerts.visible_text.some(r=>r.readable && r.text.includes('열린 단절 사건 없음')));
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
