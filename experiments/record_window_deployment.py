"""Read E5 deployment identity and sample Pod status during a product observation."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import time


def utc():
    return datetime.now(timezone.utc).isoformat()


def get(kube, *args):
    return subprocess.check_output([*kube, *args], text=True, timeout=20)


def workload_pods(kube, namespace):
    items = json.loads(get(kube, '-n', namespace, 'get', 'pods', '-o', 'json'))['items']
    pods = []
    for p in items:
        containers = []
        for c in p['status'].get('containerStatuses', []):
            exit_info = c.get('lastState', {}).get('terminated', {})
            containers.append(dict(name=c['name'],ready=c['ready'],restarts=c['restartCount'],image=c['image'],
                                   image_id=c.get('imageID'),last_exit={key:exit_info[key] for key in
                                   ('exitCode','reason','startedAt','finishedAt') if key in exit_info}))
        pods.append(dict(ns=namespace,app=p['metadata']['labels'].get('app'),pod=p['metadata']['name'],
                         uid=p['metadata']['uid'],node=p['spec']['nodeName'],containers=containers))
    return pods


def environment(kube):
    files = ['src/dashboard/overview.html','src/collector/main.py','src/collector/services.py','src/collector/topology.py']
    files.extend(['src/collector/product.py','src/collector/resources.py'])
    probe_files = ['src/agent/product_agent.py','src/agent/payment_agent.py']
    remote = get(kube,'-n','monitoring','exec','deployment/collector','--','sha256sum',*files)
    remote += get(kube,'-n','monitoring','exec','deployment/product-probe','--','sha256sum',*probe_files)
    digests = {f:dict(live=h,repository=sha256(Path(f).read_bytes()).hexdigest()) for h,f in
               (line.split() for line in remote.splitlines())}
    if set(digests) != set(files + probe_files) or any(v['live'] != v['repository'] for v in digests.values()):
        raise ValueError('Deployed source differs from checkout')
    nodes = json.loads(get(kube,'get','nodes','-o','json'))['items']
    services = json.loads(get(kube,'-n','boutique','get','svc','-o','json'))['items']
    return dict(at=utc(),context='e5-boutique',git=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
                source_hashes=digests,nodes=[dict(name=n['metadata']['name'],version=n['status']['nodeInfo']['kubeletVersion'],
                ready=next(c['status'] for c in n['status']['conditions'] if c['type']=='Ready')) for n in nodes],
                pods=workload_pods(kube,'boutique')+workload_pods(kube,'monitoring'),
                service_addresses=[dict(name=s['metadata']['name'],ip=s['spec']['clusterIP'],
                                        ports=[p['port'] for p in s['spec']['ports']]) for s in services])


def monitor(kube, folder):
    window = json.loads((folder/'window.json').read_text())
    end = datetime.fromisoformat(window['end'].replace('Z','+00:00')).timestamp()
    previous = {}
    with (folder/'pod-changes.jsonl').open('x',buffering=1) as log:
        while time.time() < end:
            now = utc()
            try:
                rows = workload_pods(kube,'boutique')
                current = {r['uid']:dict(app=r['app'],uid=r['uid'],containers=[
                    {k:c[k] for k in ('name','ready','restarts','last_exit')} for c in r['containers']]) for r in rows}
                change = dict(at=now,changed=[v for k,v in current.items() if previous.get(k)!=v],
                              removed=sorted(previous.keys()-current.keys()))
                previous = current
            except (ValueError,subprocess.SubprocessError,OSError) as exc:
                change = dict(at=now,error=str(exc))
            log.write(json.dumps(change,separators=(',',':'))+'\n')
            time.sleep(max(0,min(15,end-time.time())))


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase',choices=['before','observe','after'])
    parser.add_argument('folder',type=Path)
    parser.add_argument('--kubeconfig',required=True)
    args=parser.parse_args()
    kube=['kubectl','--context','e5-boutique','--kubeconfig',args.kubeconfig,'--request-timeout=12s']
    args.folder.mkdir(parents=True,exist_ok=True)
    if args.phase == 'observe':
        monitor(kube,args.folder)
    else:
        data=environment(kube)
        with (args.folder/(args.phase+'.json')).open('x') as out:
            json.dump(data,out,indent=2)
            out.write('\n')
