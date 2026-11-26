"""Recompute one displayed minute using the original resource and availability tables."""

import argparse
from collections import defaultdict
import json
from math import ceil, isclose
from pathlib import Path
import statistics
import subprocess


# Run only in the Collector container, with the already configured DB path.
READ_ONLY_QUERY = """
import json, os, sqlite3, sys
from pathlib import Path
service, source, start, end = sys.argv[1:]
db = sqlite3.connect(Path(os.environ['E2_DB_PATH']).resolve().as_uri()+'?mode=ro', uri=True)
db.row_factory = sqlite3.Row
db.execute('PRAGMA query_only=ON')
db.execute('BEGIN')
if service == 'paymentservice':
    table, filters = 'samples', []
else:
    table, filters = 'service_samples', [service]
probe_sql = ('SELECT id,source_id,agent_id,boot_id,seq,observed_at,received_at,probe_result,latency_ms FROM '+table+
    ' WHERE source_id=? AND observed_at>=? AND observed_at<?'+(' AND service_id=?' if filters else '')+' ORDER BY id')
probes = db.execute(probe_sql, [source,start,end,*filters]).fetchall()
rows = db.execute('''SELECT m.id,m.node_id,m.observed_at,r.pod_uid,r.cpu_cores,r.memory_bytes
    FROM resource_messages m LEFT JOIN resource_rows r
    ON r.message_id=m.id AND r.namespace='boutique' AND r.scope='pod' AND r.service_id=?
    WHERE m.kind='snapshot' AND m.observed_at>=? AND m.observed_at<? ORDER BY m.id,r.pod_uid''',
    (service,start,end)).fetchall()
print(json.dumps({'probes':[dict(r) for r in probes],'snapshots':[dict(r) for r in rows]}))
"""


def node_mean_sum(rows, field):
    first_ids, snapshots = {}, defaultdict(list)
    for row in rows:
        key = (row['node_id'], row['observed_at'])
        if row['id'] == first_ids.setdefault(key, row['id']):
            pods = snapshots[key]
            if row['pod_uid'] is not None:
                pods.append(row[field])
    nodes = {node for (node, _), values in snapshots.items() if values}
    if not nodes:
        return None
    means = []
    for node in nodes:
        measured = [values for (name, _), values in snapshots.items() if name == node and None not in values]
        if not any(measured):
            return None
        means.append(statistics.mean(sum(values) for values in measured))
    return sum(means)


def recompute(raw):
    probes = raw['probes']
    success = sorted(r['latency_ms'] for r in probes if r['probe_result'] == 'success' and r['latency_ms'] is not None)
    attempts = sum(r['probe_result'] in ('success', 'error', 'timeout') for r in probes)
    memory = node_mean_sum(raw['snapshots'], 'memory_bytes')
    return dict(cpu_cores=node_mean_sum(raw['snapshots'], 'cpu_cores'),
                memory_mib=memory / 2**20 if memory is not None else None,
                p95_ms=success[ceil(len(success) * .95) - 1] if success else None,
                timeout_count=sum(r['probe_result'] == 'timeout' for r in probes) if attempts else None,
                attempt_count=attempts)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('directory', type=Path)
    cli.add_argument('--kubeconfig', type=Path)
    cli.add_argument('--context')
    args = cli.parse_args()
    frame = json.loads((args.directory / 'capture.json').read_text())['captured']
    data = frame['trends']['data']
    service = data['service_id']
    source = next(r['source_id'] for r in frame['summary']['data']['services'] if r['service_id'] == service)
    bucket = data['buckets'][-2]
    path = args.directory / 'raw-minute.json'
    if args.kubeconfig and args.context:
        if path.exists():
            cli.error('raw-minute.json already exists. Omit kubeconfig and context to replay it.')
        kube = ['kubectl', '--kubeconfig', str(args.kubeconfig), '--context', args.context, '-n', 'monitoring']
        pod_list = json.loads(subprocess.check_output(kube + ['get','pods','-l','app=collector','-o','json'], timeout=20))
        pod, = [r['metadata'] for r in pod_list['items'] if not r['metadata'].get('deletionTimestamp')
                and any(c['name'] == 'collector' and c['ready'] for c in r['status']['containerStatuses'])]
        raw = json.loads(subprocess.check_output(kube + ['exec', pod['name'], '-c', 'collector', '--', 'python', '-B', '-c',
            READ_ONLY_QUERY, service, source, bucket['start'], bucket['end']], timeout=30))
        raw.update(context=args.context, pod_name=pod['name'], pod_uid=pod['uid'], service_id=service, source_id=source,
                   start=bucket['start'], end=bucket['end'])
        with path.open('x') as output:
            json.dump(raw, output, indent=2)
            output.write('\n')
    elif args.kubeconfig or args.context:
        cli.error('--context and --kubeconfig must be specified together')
    else:
        raw = json.loads(path.read_text())
    assert [raw[k] for k in ('service_id','source_id','start','end')] == [service,source,bucket['start'],bucket['end']]
    values = recompute(raw)
    for key, observed in values.items():
        expected = bucket[key]
        assert observed == expected or (observed is not None and expected is not None and isclose(observed, expected,
            rel_tol=1e-12, abs_tol=1e-15)), (key, observed, expected)
    print(json.dumps({'service_id':service,'start':bucket['start'],'end':bucket['end'],**values}))


if __name__ == '__main__':
    main()
