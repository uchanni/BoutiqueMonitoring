// One short-lived caller and unchanged receiver. Capture the full rolling window in one tab.
const fs = require('node:fs/promises');
const path = require('node:path');
const {randomUUID} = require('node:crypto');
const {spawnSync, execFile} = require('node:child_process');
const {promisify, parseArgs} = require('node:util');
const {setTimeout: delay} = require('node:timers/promises');
const assert = require('node:assert/strict');
const {browserModule, viewport, digest} = require('./verify_overview.cjs');

const {values} = parseArgs({options:{url:{type:'string'},out:{type:'string'},kubeconfig:{type:'string'}}});
const caller = 'l3-reader-'+randomUUID().slice(0,8);
const context = 'e5-boutique';
const args = ['--context',context,'--kubeconfig',values.kubeconfig,'-n','boutique'];
const utc = () => new Date().toISOString();
const write = (name,obj) => fs.writeFile(path.join(values.out,name),JSON.stringify(obj,null,2)+'\n');
function kubectl(cmd, input) {
  const r=spawnSync('kubectl',[...args,...cmd],{input,encoding:'utf8',timeout:65000});
  if(r.status!==0) throw Error(r.stderr || String(r.error));
  return r.stdout;
}
function inventory() {
  const pod=JSON.parse(kubectl(['get','pod',caller,'-o','json']));
  const svc=JSON.parse(kubectl(['get','service',caller,'-o','json']));
  const front=JSON.parse(kubectl(['get','pods','-l','app=frontend','-o','json'])).items;
  const describe=p=>({name:p.metadata.name,uid:p.metadata.uid,app:p.metadata.labels.app,
    ip:p.status.podIP,node:p.spec.nodeName,phase:p.status.phase,hostNetwork:p.spec.hostNetwork??false});
  return {at:utc(),namespace:'boutique',caller:describe(pod),frontend:front.map(describe),
    service:{uid:svc.metadata.uid,name:svc.metadata.name,ip:svc.spec.clusterIP,selector:svc.spec.selector}};
}
const client = `import http.client,time,json,datetime
c=http.client.HTTPConnection('frontend.boutique.svc',80,timeout=5)
for i in range(25):
 c.request('GET','/static/styles/bot.css')
 r=c.getresponse(); body=r.read()
 assert r.status==200 and len(body)>0 and c.sock
 print(json.dumps(dict(at=datetime.datetime.now(datetime.timezone.utc).isoformat(),status=r.status,bytes=len(body),local=c.sock.getsockname(),peer=c.sock.getpeername())),flush=True)
 time.sleep(1)
c.close()`;

async function main() {
  await fs.mkdir(values.out);
  const browser=await browserModule().chromium.launch({channel:'chrome'});
  const created=[];
  try {
    const meta={name:caller,namespace:'boutique',labels:{app:caller}};
    const pod={apiVersion:'v1',kind:'Pod',metadata:meta,spec:{nodeSelector:{'kubernetes.io/hostname':'e5-worker-a'},
      automountServiceAccountToken:false,restartPolicy:'Never',containers:[{name:'reader',image:'boutique-payment-agent:summary-v1',
      imagePullPolicy:'Never',command:['python','-B','-c','import time;time.sleep(3600)'],
      securityContext:{allowPrivilegeEscalation:false,readOnlyRootFilesystem:true,runAsNonRoot:true,runAsUser:65532,capabilities:{drop:['ALL']}}}]}};
    const svc={apiVersion:'v1',kind:'Service',metadata:meta,spec:{selector:{app:caller},ports:[{port:80,targetPort:8080}]}};
    for(const resource of [pod,svc]){
      kubectl(['create','-f','-'],JSON.stringify(resource));created.push(resource.kind.toLowerCase()+'/'+caller);
    }
    kubectl(['wait','--for=condition=Ready','pod/'+caller,'--timeout=50s']);
    const page=await browser.newPage({viewport,deviceScaleFactor:1,timezoneId:'UTC'});
    let loads=0;
    page.on('framenavigated',f=>{if(f===page.mainFrame()) loads++;});
    const doc=await page.goto(new URL('/topology',values.url).href);
    assert.equal(doc.status(),200);
    const html_sha256=digest(await doc.body());
    assert.equal(html_sha256,digest(await fs.readFile(path.join(__dirname,'../src/dashboard/topology.html'))));
    const get=async (endpoint,end)=>{
      const u=new URL('/api/v1/'+endpoint,values.url);
      if(end) u.searchParams.set('end',end);
      const r=await page.request.get(u.href);assert.equal(r.status(),200);return r.json();
    };
    async function capture(stage,present,timeout){
      const start=Date.now();
      const graph=page.locator('#graph');
      while(Date.now()-start<timeout){
        const end=await graph.getAttribute('data-generated-at');
        if(!end || (await graph.locator('[data-service-id="'+caller+'"]').count()>0)!==present){await delay(500);continue;}
        const [map,raw,summary]=await Promise.all([get('topology',end),get('topology/observations',end),get('services/summary')]);
        const nodes=await graph.locator('[data-service-id]').evaluateAll(es=>es.map(e=>e.dataset.serviceId));
        const edges=await graph.locator('path[data-source][data-destination]').evaluateAll(es=>es.map(e=>[e.dataset.source,e.dataset.destination]));
        const at=utc(),png=await page.screenshot();
        if(await graph.getAttribute('data-generated-at')!==end) continue;
        assert.deepEqual(nodes.sort(),map.nodes.map(n=>n.service_id).sort());
        assert.deepEqual(edges.sort(),map.edges.map(e=>[e.source,e.destination]).sort());
        assert.equal(edges.some(([s,d])=>s===caller&&d==='frontend'),present);
        assert.equal(summary.services.length,10);
        assert.ok(!summary.services.some(n=>n.service_id===caller));
        const data={at,inventory:inventory(),map,raw,summary,nodes,edges,png_sha256:digest(png)};
        await fs.writeFile(path.join(values.out,stage+'.png'),png);
        await write(stage+'.json',data);
        console.log(stage,at,caller);
        return data;
      }
      throw Error(stage+' not observed');
    }
    await capture('before',false,35000);
    const replies=promisify(execFile)('kubectl',[...args,'exec',caller,'--','python','-B','-c',client],{timeout:45000});
    const [active,res]=await Promise.all([capture('active',true,45000),replies]);
    const http=res.stdout.trim().split('\n').map(JSON.parse);
    await write('http.json',http);
    // Request stop precedes expiry; raw endpoint is read again after the last receiver poll.
    await delay(10000);
    const tail=await get('topology/observations');
    const rows=tail.observations.filter(r=>r.source===caller&&r.destination==='frontend');
    assert.ok(rows.length);
    const last=rows.map(r=>r.observed_at).sort().at(-1);
    const expired=await capture('expired',false,340000);
    const times=JSON.parse((await promisify(execFile)('python3',['-B','-c',
      "from datetime import datetime,timedelta;import json,sys;t=datetime.fromisoformat(sys.argv[1].replace('Z','+00:00'))+timedelta(seconds=300);print(json.dumps([(t-timedelta(microseconds=1)).isoformat(),t.isoformat()]))",last])).stdout);
    const boundary=[];
    for(const end of times) boundary.push({end,map:await get('topology',end),raw:await get('topology/observations',end)});
    await write('boundary.json',{last,rows,boundary});
    assert.equal(loads,1);
    await write('run.json',{caller,context,viewport,loads,html_sha256,browser:browser.version(),last,expired_at:expired.at});
  } finally {
    try { for(const obj of created.reverse()) kubectl(['delete',obj,'--wait=false']); }
    finally {await browser.close();}
  }
}
main().catch(err=>{console.error(err);process.exitCode=1;});
