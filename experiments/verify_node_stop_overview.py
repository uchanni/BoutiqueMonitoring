"""Verify the archived E5 browser session and VM records without connecting to a cluster."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys


def instant(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def verify(directory):
    record = json.loads((directory / 'capture.json').read_text())
    cluster = json.loads((directory / 'cluster.json').read_text())
    node, service = 'e5-worker-b', 'paymentservice'
    assert record['page_loads'] == 1 and 'error' not in record
    scenes = record['scenes']
    normal, stopped, recovered = [scenes[k] for k in ('normal','stopped','recovered')]
    before, after = cluster['before'], cluster['after']
    assert set(before) == set(after) == {'e5-server','e5-worker-a',node}
    for name in before:
        assert cluster['stopped'][name]['status'] == ('Stopped' if name==node else 'Running')
        assert cluster['running'][name]['status'] == 'Running'
        for key in ('machine_id','node_uid','dir'):
            assert before[name][key] == after[name][key]
        assert (before[name]['boot_id'] != after[name]['boot_id']) == (name==node)
    assert {(r['service'],r['node']) for r in cluster['initial']['monitoring']} == {
        ('collector','e5-server'),('payment-probe','e5-worker-a')}
    uid = normal['pods'][0]['pod_uid']
    assert uid == cluster['initial']['payment_pods'][0]['uid']
    assert cluster['initial']['payment_pods'][0]['node'] == node
    open_event, closed = stopped['node_event'], recovered['node_event']
    event_id = open_event['event_id']
    assert event_id not in normal['prior_node_ids'] and event_id == closed['event_id']
    assert open_event['opened_at'] == closed['opened_at'] and open_event['recovered_at'] is None
    assert closed['node_id'] == node and closed['rule_version'] == 'heartbeat-v1' and closed['severity']=='WARNING'
    assert open_event['affected_services'] == closed['affected_services']
    assert any(r['pod_uid']==uid and r['service_id']==service for r in open_event['affected_services'])
    gap = (instant(open_event['opened_at']) - instant(open_event['last_heartbeat_at'])).total_seconds()
    assert gap >= 20
    history = {h['sample_id']:h for h in record['heartbeat_history']}
    votes = [history[i] for i in closed['recovery_sample_ids']]
    assert len(votes)==2 and votes[0]['sample_id'] != votes[1]['sample_id'] and all(v['accepted'] for v in votes)
    assert votes[0]['boot_id']==votes[1]['boot_id'] and votes[0]['seq']<votes[1]['seq']
    assert votes[-1]['received_at']==closed['recovered_at']
    assert history[open_event['opening_sample_ids'][0]]['received_at']==open_event['last_heartbeat_at']
    for stage,s in scenes.items():
        images = [(stage,s['png_sha256'])]
        if 'detail' in s:
            images.append((stage+'-detail',s['detail']['png_sha256']))
            assert event_id in s['detail']['text'] and service in s['detail']['text']
        for file,expected in images:
            png=(directory / (file+'.png')).read_bytes()
            assert sha256(png).hexdigest()==expected and struct.unpack('>II',png[16:24])==(1440,900)
        healthy=stage in ('normal','recovered')
        assert s['worker']['status']==('HEALTHY' if healthy else 'SUSPECTED')
        assert all(c['status']=='HEALTHY' for c in s['controls'])
        array=s['incidents'];assert [e['event_id'] for e in array['open']].count(event_id)==int(not healthy)
        assert [e['event_id'] for e in array['recent_recovered']].count(event_id)==int(stage=='recovered')
        row, = [r for r in s['summary']['services'] if r['service_id']==service]
        badge, = [r for r in s['overview']['services'] if r['service_id']==service]
        assert badge['status']==row['status'] and row['sample']==s['payment_sample']
        assert row['source_id']=='payment-probe' and row['method']=='tcp' and row['port']==50051
        if healthy:
            assert row['status']==s['payment_state']['status']=='UP' and s['summary']['counts']['UP']==10
            assert row['sample']['ready_endpoints']>=1 and row['sample']['probe_result']=='success'
            assert {p['source_id'] for p in s['paths'] if p['destination_id']==service and p['port']==50051 and
                    p['status']=='NORMAL' and p['result']=='success'}=={'checkoutservice','payment-probe'}
    times = {name:instant(value) for name,value in cluster['times'].items()}
    assert times['stopped_confirmed'] <= instant(stopped['captured_at']) < times['start_requested']
    assert instant(recovered['captured_at']) >= times['running_confirmed']
    impact_phase = None
    if 'payment-impact' in scenes:
        impact=scenes['payment-impact']
        capture_at = instant(impact['captured_at'])
        if capture_at < times['start_requested']:
            impact_phase = 'stopped'
        elif capture_at < times['running_confirmed']:
            impact_phase = 'starting'
        else:
            impact_phase = 'running'

        assert impact['payment_state']['status']=='DOWN'
        entry, = [r for r in impact['summary']['services'] if r['service_id']==service]
        assert entry['status']=='DOWN' and entry['event_id']!=event_id
        proof, = [r for r in record['payment_proofs'] if r['event']['event_id']==entry['event_id']]
        for phase, count in [('opening',3),('recovery',2)]:
            rows=[r['sample'] for r in proof['samples'][phase]]
            assert len(rows)==count and [r['sample_id'] for r in rows]==proof['event'][phase]['sample_ids']
            if phase=='opening':
                assert all(r['ready_endpoints']==0 and r['probe_result'] in ('error','timeout') for r in rows)
            else:
                assert all(r['ready_endpoints']>=1 and r['probe_result']=='success' for r in rows)
    db_file=directory/'collector-check.json'
    if db_file.is_file():
        db=json.loads(db_file.read_text())
        for key,value in db['node_event'].items():
            assert closed[key] == value
        frozen=db['frozen']
        assert frozen['opening_heartbeat']==open_event['opening_heartbeat']
        assert frozen['recovery_heartbeats']==closed['recovery_heartbeats']
        assert frozen['placement']==open_event['placement_snapshot'] and frozen['affected']==open_event['affected_services']
        assert gap==db['heartbeat_gap_s']
        assert {h['node_id'] for h in db['accepted_while_stopped']}=={'e5-server','e5-worker-a'}
        assert all(h['accepted'] for h in db['accepted_while_stopped'])
        for proof in record['payment_proofs']:
            event=proof['event']
            stored, = [r for r in db['payment_events'] if r['event_id']==event['event_id']]
            for key in ('opened_at','recovered_at','rule_version'):
                assert stored[key]==event[key]
            for phase in ('opening','recovery'):
                witnesses=db['payment_witnesses'][event['event_id']][phase]
                assert [r['id'] for r in witnesses]==event[phase]['sample_ids']
                for witness,detail in zip(witnesses,proof['samples'][phase]):
                    for key in ('observed_at','received_at','ready_endpoints','probe_result','latency_ms'):
                        assert witness[key]==detail['sample'][key]
        for path_event in db['path_events']:
            e, = [e for e in recovered['incidents']['recent_recovered'] if e['event_id']==path_event['event_id']]
            for key in ('opened_at','recovered_at','rule_version'):
                assert e[key]==path_event[key]
    return dict(collector_cross_checked=db_file.is_file(), node_event=event_id, heartbeat_gap_seconds=gap, recovery_ids=closed['recovery_sample_ids'],
                payment_impact_phase=impact_phase, final_payment=recovered['payment_state']['status'])


if __name__=='__main__':
    print(json.dumps(verify(Path(sys.argv[1])),indent=2))
