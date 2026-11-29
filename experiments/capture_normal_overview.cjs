// Observe the deployed dashboard's own refreshes, without injecting requests into the application.
const fs = require('node:fs/promises');
const path = require('node:path');
const assert = require('node:assert/strict');
const {parseArgs} = require('node:util');
const {setTimeout: delay} = require('node:timers/promises');
const {browserModule, digest, htmlPath, viewport, readView, checkView} = require('./verify_overview.cjs');

const options = Object.fromEntries(['url','start','end','out','verify'].map(key => [key,{type:'string'}]));
const {values} = parseArgs({options});
const iso = () => new Date().toISOString();

// Read visible labels independently of the JSON response. Path and ID are the expandable evidence.
async function readProduct(page) {
  return page.evaluate(() => {
    const node = id => document.getElementById('product-'+id);
    const text = id => node(id).textContent.trim();
    const visibleIds = ['title','status','window','http','body','finished'];
    const readable = visibleIds.every(id => {
      const el = node(id), box = el.getBoundingClientRect();
      if (!el.checkVisibility() || box.height<=0 || box.width<=0 || box.top<0 ||
          box.left<0 || box.bottom>innerHeight || box.right>innerWidth) return false;
      return el.contains(document.elementFromPoint(box.left+box.width/2,box.top+box.height/2));
    });
    return {status:node('status').dataset.status, reason:node('status').dataset.reason,
      label:text('status'), http:text('http'), body:text('body'), finished:text('finished'),
      finished_at:node('finished').dateTime || null, window:text('window'),
      path:text('path'), sample_id:text('sample'), last_failure_at:node('last-failure').dateTime || null, readable};
  });
}

function checkProduct(api, view) {
  assert.ok(api, 'summary.product_check missing');
  assert.ok(view.readable,'Product status outside viewport or obscured');
  assert.equal(view.status,api.status);
  assert.equal(view.reason,api.reason);
  const failures={http_error:'HTTP 오류',invalid_body:'본문 불일치',timeout:'시간 초과',transport_error:'연결 오류'};
  const label={SUCCESS:'성공', FAILURE:'실패 · '+failures[api.result],
    UNKNOWN:api.reason==='stale'?'관측 지연 · 마지막 표본':'표본 없음'};
  assert.equal(view.label,label[api.status]);
  assert.equal(view.http,'HTTP '+(api.http_status ?? '—'));
  assert.equal(view.body,api.body_verified===true?'상품 ID 확인':'상품 ID 미확인');
  assert.equal(view.finished_at,api.finished_at);
  assert.equal(view.finished,api.finished_at ? new Date(api.finished_at).toISOString().slice(11,23)+' UTC' : '—');
  assert.equal(view.path,api.path);
  assert.equal(view.sample_id,String(api.sample_id ?? '—'));
  assert.equal(api.window.seconds,300);
  assert.equal(view.window,'최근 5분 실패 '+api.window.failures+' / '+api.window.attempts+'회');
  assert.equal(view.last_failure_at,api.window.last_failure_at);
}

// Compare a user request with the last verified display read (older runs timestamped response receipt).
// Both times below use the observer's host clock. Record screen age to bound sampling uncertainty.
function compareRequests(probes, frames) {
  const byFrontend = {};
  const byOverview = {};
  const byCart = {};
  const byProduct = {}, byProductAllUp = {};
  const failedAllUpEvidence = {};
  const visibleTime = frame => Date.parse(frame.display_read_at ?? frame.browser_received_at);
  let skipped = 0, unpaired = 0, paired = 0, maxAge = 0;
  for (const probe of probes) {
    if (!probe.product) { skipped++; continue; }
    const at = Date.parse(probe.product.finished_at);
    const frame = frames.findLast(f => visibleTime(f) <= at);
    if (!frame || at-visibleTime(frame) > 5500) { unpaired++; continue; }
    const prefix = probe.product.ok ? 'product_verified' : 'product_failed';
    const status = new Map(frame.display.map(([id,state]) => [id,state]));
    const age = at-visibleTime(frame);
    maxAge = Math.max(maxAge,age);
    paired++;
    for (const [counts,state] of [[byFrontend,status.get('frontend')], [byCart,status.get('cartservice')],
       [byOverview,frame.counts.UP === 10 ? 'all_up' : 'other']]) {
      const key=prefix+'_'+state;
      counts[key]=(counts[key] ?? 0)+1;
    }
    if (frame.display_product) {
      const key=prefix+'_'+frame.display_product.status;
      byProduct[key]=(byProduct[key] ?? 0)+1;
      if (frame.counts.UP===10) byProductAllUp[key]=(byProductAllUp[key] ?? 0)+1;
      if (!probe.product.ok && frame.counts.UP===10) {
        const evidence=frame.display_product.status==='FAILURE' ? 'latest_failed'
          : frame.product_check.window.failures>0 ? 'prior_failure_in_5m' : 'no_visible_failure';
        failedAllUpEvidence[evidence]=(failedAllUpEvidence[evidence] ?? 0)+1;
      }
    }
  }
  return {paired,skipped,unpaired,max_screen_age_ms:paired ? maxAge : null,by_frontend:byFrontend,
    by_cartservice:byCart,by_overview:byOverview,
    ...(frames.some(f=>f.display_product) ? {by_product_panel:byProduct,by_product_panel_when_all_up:byProductAllUp,
      failed_request_when_all_up_by_evidence:failedAllUpEvidence} : {})};
}

async function verify(out) {
  const meta=JSON.parse(await fs.readFile(path.join(out,'meta.json'),'utf8'));
  assert.ok(meta.browser_finished_at,'Browser observation incomplete');
  const frames=(await fs.readFile(path.join(out,'frames.jsonl'),'utf8')).trim().split('\n').map(JSON.parse);
  const matched=frames.filter(f=>f.display && !f.mismatch);
  assert.equal(matched.length,meta.matched);
  assert.equal(frames.filter(f=>f.mismatch).length,meta.mismatches);
  assert.equal(frames.filter(f=>!f.samples).length,meta.failures);
  for(const row of matched) {
    assert.equal(new Set(row.samples.map(([id])=>id)).size,10);
    assert.deepEqual(row.samples.map(([id,status,stamp])=>[id,status,stamp]),row.display);
    assert.deepEqual(row.counts,row.display_counts);
    if (meta.format_version>=2) checkProduct(row.product_check,row.display_product);
    assert.ok(Date.parse(row.generated_at)>=Date.parse(meta.start) && Date.parse(row.generated_at)<Date.parse(meta.end));
  }
  for(const screen of meta.screenshots) {
    assert.equal(digest(await fs.readFile(path.join(out,screen.file))),screen.sha256);
    const frame=frames.find(f=>f.generated_at===screen.generated_at);
    assert.ok(frame,'No matching screenshot frame');
    if (['product-failed.png','product-failed-all-up.png'].includes(screen.file)) {
      assert.equal(frame.display_product.status,'FAILURE');
    } else if (screen.file==='product-recovered.png') {
      assert.equal(frame.display_product.status,'SUCCESS');
      assert.ok(matched.some(f=>f.display_product.status==='FAILURE' && f.generated_at<frame.generated_at));
    } else if (screen.file==='recent-failure-all-up.png') {
      assert.equal(frame.display_product.status,'SUCCESS');
      assert.ok(frame.product_check.window.failures>0);
    }
    if (screen.file.endsWith('all-up.png')) assert.equal(frame.display_counts.UP,10);
  }
  const gaps=matched.slice(1).map((row,i)=>Date.parse(row.generated_at)-Date.parse(matched[i].generated_at));
  const gapsOverTenSeconds=gaps.filter(ms=>ms>10000);
  const result={matched:meta.matched,mismatches:meta.mismatches,failures:meta.failures,
    page_errors:meta.page_errors.length,first_generated_at:meta.first_generated_at,last_generated_at:meta.last_generated_at,
    max_matched_frame_interval_ms:gaps.length ? Math.max(...gaps) : null,
    matched_frame_intervals_over_10s:gapsOverTenSeconds.length,
    screenshots:meta.screenshots.map(s=>s.file)};
  const probeFile=path.join(path.dirname(out),'probes.jsonl');
  try {
    const requests=(await fs.readFile(probeFile,'utf8')).trim().split('\n').filter(Boolean).map(JSON.parse);
    result.browser_product_comparison=compareRequests(requests,matched);
  } catch(error) { if(error.code!=='ENOENT') throw error; }
  console.log(JSON.stringify(result,null,2));
  return result;
}

async function main() {
  if(values.verify) return verify(values.verify);
  const start = Date.parse(values.start), end = Date.parse(values.end);
  assert.ok(Number.isFinite(start) && end > start, 'Supply --start and --end UTC');
  const origin = new URL(values.url).origin;
  const out = path.resolve(values.out);
  await fs.mkdir(path.dirname(out), {recursive:true});
  const browser = await browserModule().chromium.launch({channel:'chrome',headless:true});
  try {
    const page = await browser.newPage({viewport,timezoneId:'UTC',deviceScaleFactor:1});
    await fs.mkdir(out); // Preserve previous runs.
    const meta = {format_version:2,url:origin+'/', browser:browser.version(), viewport, start:values.start, end:values.end,
      browser_started_at:iso(), matched:0, mismatches:0, failures:0, screenshots:[],page_errors:[]};
    let lastKey, firstStamp, lastStamp, lastPng;
    const savedScenes=new Set();
    let sawProductFailure=false;
    let probedBytes=0, pendingLines='', productFailure, productFailureCaptured=false, changes=0;
    const probesPath=path.join(path.dirname(out),'probes.jsonl');
    // Pair the first independently verified failed product request with the first following all-UP frame.
    async function newProductFailure() {
      if(productFailure || productFailureCaptured) return;
      let file;
      try { file=await fs.open(probesPath,'r'); }
      catch(error) { if(error.code==='ENOENT') return; throw error; }
      try {
        const length=(await file.stat()).size-probedBytes;
        if(length<=0) return;
        const chunk=Buffer.alloc(length);
        const {bytesRead}=await file.read(chunk,0,length,probedBytes);
        probedBytes+=bytesRead;
        const lines=(pendingLines+chunk.toString('utf8',0,bytesRead)).split('\n');
        pendingLines=lines.pop();
        for(const line of lines) {
          if(!line.trim()) continue;
          const probe=JSON.parse(line);
          if(probe.product?.ok===false && probe.summary?.counts?.UP===10) {
            productFailure={tick:probe.tick,finished_at:probe.product.finished_at,
              http_status:probe.product.http_status,summary_generated_at:probe.summary.generated_at};
            break;
          }
        }
      } finally { await file.close(); }
    }
    const record = item => fs.appendFile(path.join(out,'frames.jsonl'),JSON.stringify(item)+'\n');
    const inWindow = t => Date.parse(t) >= start && Date.parse(t) < end;
    const saveImage = async (name, png, stamp) => {
      await fs.writeFile(path.join(out,name),png);
      meta.screenshots.push({file:name,generated_at:stamp,sha256:digest(png)});
    };
    const endpoint=origin+'/api/v1/services/summary';
    let tail=Promise.resolve();
    function enqueue(action) {
      tail=tail.then(action).catch(async error=>{
        meta.failures++;
        await record({at:iso(), error:error.message});
      });
    }
    page.on('pageerror',err=>meta.page_errors.push({at:iso(),message:err.message}));
    page.on('requestfailed',r=>{
      if (r.url()===endpoint && inWindow(iso())) enqueue(async ()=>{
        meta.failures++;
        await record({at:iso(),error:r.failure()?.errorText ?? 'request failed'});
      });
    });
    page.on('response',r=>{
      if(r.url()!==endpoint) return;
      const received=iso();
      enqueue(async ()=>{
        if(!r.ok()) {
          if(inWindow(received)) { meta.failures++; await record({at:received,http_status:r.status()}); }
          return;
        }
        const api=await r.json();
        if(!inWindow(api.generated_at)) return;
        const expectedText='요약 기준 '+new Date(api.generated_at).toISOString().replace('T',' ').replace('Z','')+' UTC';
        const item={generated_at:api.generated_at, browser_received_at:received, counts:api.counts,
          product_check:api.product_check,
          samples:api.services.map(s=>[s.service_id,s.status,s.last_observed_at,s.sample?.sample_id ?? null])};
        try {
          await page.waitForFunction(text=>document.getElementById('updated').textContent===text,expectedText,{timeout:2000});
          const dom=await readView(page);
          item.display=dom.services.map(s=>[s.service_id,s.status,s.observed_at]);
          item.display_counts=Object.fromEntries(dom.counts.map(c=>[c.status,c.count]));
          checkView(api,dom,true);
          item.display_product=await readProduct(page);
          checkProduct(api.product_check,item.display_product);
          assert.equal(await page.locator('#updated').textContent(),expectedText);
          item.display_read_at=iso();
          meta.matched++;
        } catch (err) {
          item.mismatch=err.message; meta.mismatches++;
        }
        const key=JSON.stringify(item.display?.map(([id,state])=>[id,state]))+' '+Boolean(item.mismatch);
        // Capture the initial frame, transitions, and frames during the final polling interval.
        await newProductFailure();
        const matchedProduct=productFailure && !productFailureCaptured && !item.mismatch && api.counts.UP===10 &&
          Date.parse(received)>=Date.parse(productFailure.finished_at);
        const change=lastKey!==undefined && key!==lastKey && changes<12;
        const productScenes=[];
        if (!item.mismatch && item.display_product.status==='FAILURE') {
          sawProductFailure=true;
          productScenes.push('product-failed');
          if(api.counts.UP===10) productScenes.push('product-failed-all-up');
        }
        if (!item.mismatch && item.display_product.status==='SUCCESS') {
          if (sawProductFailure) productScenes.push('product-recovered');
          if (api.product_check.window.failures>0 && api.counts.UP===10) productScenes.push('recent-failure-all-up');
        }
        const newScenes=productScenes.filter(name=>!savedScenes.has(name));
        if(firstStamp===undefined || change || matchedProduct || newScenes.length || Date.parse(api.generated_at)>end-11000) {
          const png=await page.screenshot();
          if(await page.locator('#updated').textContent()===expectedText) {
            if(firstStamp===undefined) await saveImage('first.png',png,api.generated_at);
            else if(change) {
              changes++;
              await saveImage('change-'+String(changes).padStart(3,'0')+'.png',png,api.generated_at);
            }
            if(matchedProduct) {
              await saveImage('after-product-failure.png',png,api.generated_at);
              meta.product_failure_screen={...productFailure,browser_received_at:received,
                browser_response_lag_ms:Date.parse(received)-Date.parse(productFailure.finished_at)};
              productFailureCaptured=true;
            }
            for (const scene of newScenes) {
              await saveImage(scene+'.png',png,api.generated_at);
              savedScenes.add(scene);
            }
            lastPng={png,stamp:api.generated_at};
          }
        }
        firstStamp ??= api.generated_at;
        lastStamp=api.generated_at; lastKey=key;
        await record(item);
      });
    });
    const response=await page.goto(origin+'/',{waitUntil:'domcontentloaded',timeout:30000});
    assert.ok(response.ok());
    meta.html_sha256=digest(await response.body());
    assert.equal(meta.html_sha256,digest(await fs.readFile(htmlPath)));
    await fs.writeFile(path.join(out,'meta.json'),JSON.stringify(meta,null,2)+'\n');
    // Listen through the ending boundary so the last in-window response can render.
    while(Date.now()<end+2000) await delay(Math.min(15000,end+2000-Date.now()));
    await tail;
    if(lastPng) await saveImage('last.png',lastPng.png,lastPng.stamp);
    Object.assign(meta,{first_generated_at:firstStamp,last_generated_at:lastStamp,browser_finished_at:iso()});
    await fs.writeFile(path.join(out,'meta.json'),JSON.stringify(meta,null,2)+'\n');
    console.log(JSON.stringify({matched:meta.matched,mismatches:meta.mismatches,failures:meta.failures,
      first:firstStamp,last:lastStamp,screenshots:meta.screenshots.length}));
  } finally { await browser.close(); }
}
module.exports={readProduct,checkProduct};
if (require.main===module) main().catch(e=>{console.error(e);process.exitCode=1;});
