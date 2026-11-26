"""Offline check of the actual three overview scenes and the two TCP histories."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys


def verify(directory):
    d = json.loads((directory / 'capture.json').read_text())
    assert d['page_loads'] == 1 and 'error' not in d
    scenes = d['scenes']
    failure = d.get('experiment', 'e3') == 'e4'
    active = 'blocked' if failure else 'delay'
    rule, severity, status = ('path-failure-v1', 'CRITICAL', 'FAILED') if failure else ('path-latency-v1', 'WARNING', 'WARN')
    opening, closing = scenes[active]['event'], scenes['recovered']['event']
    assert opening['event_id'] not in scenes['normal']['prior_ids']
    assert opening['event_id'] == closing['event_id'] and opening['opened_at'] == closing['opened_at']
    assert opening['opening'] == closing['opening'] and opening['recovered_at'] is None and closing['recovered_at']
    assert opening['rule_version'] == rule and opening['severity'] == severity
    assert opening['target'] == 'checkoutservice → paymentservice:50051 (TCP)'
    for name in ('normal', active, 'recovered'):
        s = scenes[name]
        files = [(name,s['png_sha256'])]
        if s['event']:
            files.append((name+'-detail',s['detail']['sha256']))
            assert s['event']['target'] in s['detail']['text'] and s['event']['opening']['summary'] in s['detail']['text']
        for base, checksum in files:
            png = (directory / (base+'.png')).read_bytes()
            assert sha256(png).hexdigest() == checksum and struct.unpack('>II',png[16:24]) == (1440,900)
        assert s['trends']['service_id'] == 'checkoutservice' and s['charts']['service'] == 'checkoutservice'
        assert s['payment_state']['status'] == 'UP'
        assert s['control']['status'] == 'NORMAL' and s['control']['latency_ms'] <= 250
        assert s['target']['status'] == (status if name == active else 'NORMAL')
        for field in ('target','control'):
            assert s[field]['source_pod_uid'] == scenes['normal'][field]['source_pod_uid']
            if failure and field == 'target' and name == active:
                assert s[field]['result'] in ('error','timeout') and s[field]['latency_ms'] is None
            else:
                assert s[field]['result'] == 'success'
        paid = next(r for r in s['summary']['services'] if r['service_id']=='paymentservice')
        assert paid['sample']['ready_endpoints'] >= 1 and paid['sample']['probe_result'] == 'success'
        if failure:
            assert not any('paymentservice' in e['service_ids'] for e in s['availability']['open'])
            assert s['payment_state']['events'] == scenes['normal']['payment_state']['events']
            assert s['summary']['counts']['DOWN'] == 0
            for service in ('checkoutservice', 'paymentservice'):
                row, = [r for r in s['summary']['services'] if r['service_id']==service]
                assert row['status'] == ('WARN' if name==active else 'UP')
                if name==active:
                    assert any(w['event_id']==opening['event_id'] for w in row['warnings'])
        opened = [r['event_id'] for r in s['incidents']['open']]
        recovered = [r['event_id'] for r in s['incidents']['recent_recovered']]
        assert opened.count(opening['event_id']) == int(name==active)
        assert recovered.count(opening['event_id']) == int(name=='recovered')
    samples = {r['sample_id']:r for r in d['history']['checkoutservice']}
    phases = {}
    for phase, count in [('opening',3),('recovery',2)]:
        rows = [samples[i] for i in closing[phase]['sample_ids']]
        assert len(rows) == count
        slots = [int(datetime.fromisoformat(r['observed_at'].replace('Z','+00:00')).timestamp() // 5) for r in rows]
        assert slots == list(range(slots[0],slots[0]+count))
        for row in rows:
            assert row['source_id']=='checkoutservice' and row['destination_id']=='paymentservice'
            assert row['port']==50051 and row['method']=='tcp_connect' and row['voted']==1
            if failure and phase == 'opening':
                assert row['result'] in ('error','timeout') and row['latency_ms'] is None
            else:
                assert row['result']=='success' and (row['latency_ms']>250) == (phase=='opening')
        if failure and phase == 'opening':
            phases[phase] = [r['result'] for r in rows]
            assert ', '.join(phases[phase]) in closing[phase]['summary']
        else:
            phases[phase] = [round(r['latency_ms'],3) for r in rows]
    controls = d['history']['payment-probe']
    assert controls and all(r['result']=='success' and 0<=r['latency_ms']<=250 for r in controls)
    queue = json.loads((directory / 'queue.json').read_text())
    assert queue['pod_uid'] == scenes['normal']['target']['source_pod_uid'] and queue['port'] == 50051
    if failure:
        assert queue['experiment'] == 'e4' and queue['loss_percent'] == 100
        loss_queues = [q for q in queue['active'] if q['kind']=='netem']
        assert loss_queues and all(q['options']['loss-random']['loss'] == 1 for q in loss_queues)
    else:
        assert queue['delay_ms'] == 350
    assert any(q['kind'] == 'netem' for q in queue['active'])
    assert [q['kind'] for q in queue['before']] == [q['kind'] for q in queue['after']] == ['noqueue']
    assert not queue['remaining_root_filters'].strip()
    assert queue['applied_at'] < queue['restored_at']
    result = {'event_id':opening['event_id'], 'control_samples':len(controls),
              'control_max_ms':max(r['latency_ms'] for r in controls), **phases, 'queue_restored':True}
    collector_file = directory / 'collector-check.json'
    if collector_file.is_file():
        db = json.loads(collector_file.read_text())
        for key in ('event_id', 'opened_at', 'recovered_at', 'rule_version', 'severity'):
            assert db['event'][key] == closing[key]
        assert db['event']['threshold_ms'] == 250 and db['event']['port'] == queue['port']
        by_source = {source:{r['sample_id']:r for r in rows} for source, rows in d['history'].items()}
        for phase in ('opening','recovery'):
            assert json.loads(db['event'][phase+'_sample_ids']) == closing[phase]['sample_ids']
            assert [r['sample_id'] for r in db[phase]['target']] == closing[phase]['sample_ids']
            assert [r['slot'] for r in db[phase]['target']] == [r['slot'] for r in db[phase]['control']]
            if failure:
                availability = db[phase]['payment_availability']
                assert [r['slot'] for r in availability] == [r['slot'] for r in db[phase]['target']]
                assert all(r['source_id']=='payment-probe' and r['ready_endpoints']>=1 and r['probe_result']=='success'
                           for r in availability)
            for role, source in [('target','checkoutservice'), ('control','payment-probe')]:
                for stored in db[phase][role]:
                    raw = by_source[source][stored['sample_id']]
                    for field in ('source_id','destination_id','source_pod_uid','observed_at','result','latency_ms'):
                        assert raw[field] == stored[field], (phase,role,field)
        assert not db['other_events_opened']
    result['collector_cross_checked'] = collector_file.is_file()
    return result


if __name__ == '__main__':
    print(json.dumps(verify(Path(sys.argv[1])),indent=2))
