// Capture a real order and compare the displayed graph with the same Collector window.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {execFile} = require('node:child_process');
const {promisify, parseArgs} = require('node:util');
const {setTimeout: delay} = require('node:timers/promises');
const {browserModule, digest, viewport} = require('./verify_overview.cjs');

const {values} = parseArgs({options:{url:{type:'string'}, 'frontend-port':{type:'string'}, out:{type:'string'}}});
const root = path.resolve(__dirname,'..');

async function main() {
  assert.ok(values.url && values.out && /^\d+$/.test(values['frontend-port']), 'use --url COLLECTOR --frontend-port PORT --out NEW_DIRECTORY');
  const origin = new URL(values.url);
  const out = path.resolve(values.out);
  await fs.mkdir(path.dirname(out), {recursive:true});
  await fs.mkdir(out);
  const browser = await browserModule().chromium.launch({channel:'chrome'});
  try {
    const page = await browser.newPage({viewport, deviceScaleFactor:1, timezoneId:'UTC'});
    const errors = [];
    page.on('pageerror', error=>errors.push(error.message));
    const doc = await page.goto(new URL('/topology',origin).href);
    assert.equal(doc.status(),200);
    const htmlHash = digest(await doc.body());
    assert.equal(htmlHash, digest(await fs.readFile(path.join(root,'src/dashboard/topology.html'))));
    async function frame() {
      const graph = page.locator('#graph');
      const stamp = await graph.getAttribute('data-generated-at');
      if (!stamp) return null;
      const get = async suffix => {
        const url = new URL('/api/v1/topology'+suffix,origin);
        url.searchParams.set('end',stamp);
        const response = await page.request.get(url.href);
        assert.equal(response.status(),200);
        return response.json();
      };
      const [map, raw] = await Promise.all([get(''), get('/observations')]);
      const lines = await graph.locator('path[data-source][data-destination]').evaluateAll(paths =>
        paths.map(p=>[p.dataset.source,p.dataset.destination,p.getAttribute('marker-end')]));
      const png = await page.screenshot();
      if (await graph.getAttribute('data-generated-at') !== stamp) return null;
      assert.equal(map.generated_at,stamp);
      assert.equal(raw.generated_at,stamp);
      assert.equal(map.nodes.length,10);
      assert.deepEqual((await graph.locator('[data-service-id]').evaluateAll(groups=>groups.map(g=>g.dataset.serviceId))).sort(),
        map.nodes.map(n=>n.service_id).sort());
      assert.deepEqual(lines.map(([s,d])=>[s,d]).sort(),map.edges.map(e=>[e.source,e.destination]).sort());
      assert.ok(lines.every(([, ,marker])=>marker?.includes('arrow')));
      const counts = new Map();
      for (const r of raw.observations) {
        assert.ok(r.source_pod_uid !== r.destination_pod_uid && r.bytes_sent>0 && r.bytes_received>0);
        const key=JSON.stringify([r.source,r.destination]);
        counts.set(key,(counts.get(key) ?? 0)+1);
      }
      const currentEdges = map.edges.filter(edge => edge.observations > 0);
      assert.equal(counts.size,currentEdges.length);
      for (const edge of map.edges) {
        const key = JSON.stringify([edge.source, edge.destination]);
        assert.equal(counts.get(key) ?? 0, edge.observations);
        if (edge.observations === 0) {
          assert.ok(['WARN', 'FAILED'].includes(edge.quality?.status) ||
            (edge.quality?.status === 'NORMAL' && edge.visibility_reason === 'recent_recovery'));
          assert.ok(Date.parse(edge.last_observed_at) <= Date.parse(stamp) - map.window_seconds * 1000);
        }
      }
      return {png,data:{map,observations:raw.observations,png_sha256:digest(png)}};
    }
    const scenes = {};
    async function capture(name, accept) {
      for (let i=0;i<100;i++) {
        const f=await frame();
        if (f && accept(f.data)) {
          await fs.writeFile(path.join(out,name+'.png'), f.png);
          scenes[name]=f.data;
          return;
        }
        await delay(500);
      }
      throw Error('Missing matching graph for '+name);
    }
    await capture('before',()=>true);
    const result=await promisify(execFile)('python3',['-B',path.join(root,'deploy/normal_order.py'),'--port',values['frontend-port']],
      {timeout:90_000});
    const receipt=JSON.parse(result.stdout);
    assert.ok(receipt.order_id && receipt.http_status['/cart/checkout']===200);
    await capture('after',data => ['frontend/checkoutservice','checkoutservice/paymentservice'].every(edge=>
      data.observations.some(r=>r.source+'/'+r.destination===edge && r.received_at>scenes.before.map.generated_at &&
        r.observed_at>scenes.before.map.generated_at)));
    assert.deepEqual(errors,[]);
    const evidence={source:'live Boutique TCP socket observations and real demo order',viewport,
      browser:browser.version(),html_sha256:htmlHash,receipt,scenes};
    await fs.writeFile(path.join(out,'capture.json'),JSON.stringify(evidence,null,2)+'\n');
    console.log(JSON.stringify({order:receipt.order_id,before:scenes.before.map.edges.length,after:scenes.after.map.edges.length,
      samples:scenes.after.observations.length}));
  } finally { await browser.close(); }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
