"""Offline replay of one payment dashboard capture. No cluster calls."""
import hashlib
import json
from pathlib import Path
import struct
import sys
from datetime import datetime


def verify(root):
    record = json.loads((root / 'capture.json').read_text())
    normal, down, recovered = (record['scenes'][key] for key in ('normal', 'down', 'recovered'))
    case = down['event']
    event_id = case['event_id']
    assert record['page_loads'] == 1
    assert len({record[key]['uid'] for key in ['before', 'zero', 'after']}) == 1
    assert [record[key]['replicas'] for key in ['before', 'zero', 'after']] == [1, 0, 1]
    assert record['after']['ready'] == record['after']['available'] == 1
    for name, scene, status in [('normal',normal,'UP'), ('down',down,'DOWN'), ('recovered',recovered,'UP')]:
        png = (root / (name + '.png')).read_bytes()
        assert hashlib.sha256(png).hexdigest() == scene['png_sha256']
        assert struct.unpack('>II', png[16:24]) == (1440, 900)
        payment, = [row for row in scene['summary']['services'] if row['service_id'] == 'paymentservice']
        badge, = [row for row in scene['overview']['services'] if row['service_id'] == 'paymentservice']
        assert payment['status'] == badge['status'] == status
        assert sum(row['event_id'] == event_id for row in scene['incidents']['open']) == int(name == 'down')
        assert sum(row['event_id'] == event_id for row in scene['incidents']['recent_recovered']) == int(name == 'recovered')
    assert event_id not in [row['event_id'] for row in record['payment_before']['events']]
    assert case['severity'] == 'CRITICAL' and case['recovered_at'] is None
    assert down['panels']['open']['fields']['event_id'] == recovered['panels']['recovered']['fields']['event_id'] == event_id
    assert case['opening'] == recovered['event']['opening'] and case['opened_at'] == recovered['event']['opened_at']
    reopened, = [row for row in record['payment_after']['events'] if row['event_id'] == event_id]
    assert reopened['opened_at'] == case['opened_at'] and reopened['recovered_at'] == recovered['event']['recovered_at']
    for phase, count in [('opening',3),('recovery',2)]:
        samples = [r['sample'] for r in record['proof'][phase] if r['http_status'] == 200]
        assert len(samples) == count
        assert [r['sample_id'] for r in samples] == recovered['event'][phase]['sample_ids']
        assert all(r['source_id'] == 'payment-probe' and r['service_id'] == 'paymentservice' and r['voted'] == 1 for r in samples)
        slots = [int(datetime.fromisoformat(r['observed_at'].replace('Z','+00:00')).timestamp() // 5) for r in samples]
        assert slots == list(range(slots[0], slots[0]+count))
        for row in samples:
            ok = row['ready_endpoints'] == 0 and row['probe_result'] in ('timeout','error') if phase == 'opening' else (
                row['ready_endpoints'] >= 1 and row['probe_result'] == 'success')
            assert ok
    return event_id


if __name__ == '__main__':
    print(verify(Path(sys.argv[1])))
