"""Observe the live product page and the overview's summary concurrently for 30 minutes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.agent.service_catalog import SERVICES

PRODUCT = 'OLJCESPC7Z'
PRODUCT_PATH = '/product/' + PRODUCT
PERIOD = 10
DURATION = 1800


def utc(ts=None):
    return datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


class ProductForm(HTMLParser):
    def __init__(self):
        super().__init__()
        self.matches = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('name') == 'product_id' and attrs.get('value') == PRODUCT:
            self.matches = True


def read(url, product):
    begin = time.monotonic()
    result = dict(started_at=utc(), http_status=None, error=None)
    if product:
        result.update(ok=False, body_verified=False)
    else:
        result.update(generated_at=None, counts=None, services={})
    try:
        request = Request(url, headers={'User-Agent':'boutique-normal-window/1', 'Cache-Control':'no-cache'})
        try:
            response = urlopen(request, timeout=7)
        except HTTPError as exc:
            response = exc
        with response:
            result['http_status'] = response.status
            body = response.read()
        if product:
            page = body.decode('utf-8', errors='replace')
            form = ProductForm()
            form.feed(page)
            result.update(ok=response.status == 200 and form.matches, body_verified=form.matches,
                          body_sha256=sha256(body).hexdigest(), body_bytes=len(body))
            if not result['ok']:
                message = re.search(r'<pre[^>]*>(.*?)</pre>', page, re.S | re.I)
                result['error'] = unescape(message[1]).strip()[:500] if message else f'HTTP {response.status}; expected product form missing'
        else:
            if response.status != 200:
                raise ValueError(f'summary HTTP {response.status}')
            data = json.loads(body)
            rows = {s['service_id']: dict(status=s['status'], sample_id=(s['sample'] or {}).get('sample_id'),
                                          observed_at=s['last_observed_at'], reason=s.get('reason'),
                                          event_id=s.get('event_id')) for s in data['services']}
            if set(rows) != set(SERVICES):
                raise ValueError('unexpected service inventory')
            result.update(generated_at=data['generated_at'], counts=data['counts'], services=rows)
            if 'product_check' in data:
                result['product_check'] = data['product_check']
    except Exception as exc:
        result['error'] = f'{type(exc).__name__}: {exc}'
    result.update(finished_at=utc(), duration_ms=round((time.monotonic()-begin)*1000, 3))
    return result


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--out', required=True, type=Path)
    args.add_argument('--frontend', required=True)
    args.add_argument('--collector', required=True)
    opt = args.parse_args()
    opt.out.mkdir(parents=True, exist_ok=True)
    start = (int(time.time() + 25) // 5) * 5
    config = dict(start=utc(start), end=utc(start+DURATION), nodes=['e5-server','e5-worker-a','e5-worker-b'],
                  services=list(SERVICES), period_seconds=5, request_period_seconds=PERIOD,
                  product=PRODUCT, product_path=PRODUCT_PATH, frontend=opt.frontend, collector=opt.collector)
    with (opt.out/'window.json').open('x') as f:
        json.dump(config, f, indent=2)
        f.write('\n')
    print(config['start'], config['end'], flush=True)
    with (opt.out/'probes.jsonl').open('x', buffering=1) as log, ThreadPoolExecutor(max_workers=2) as pool:
        for i in range(DURATION//PERIOD):
            scheduled = start+i*PERIOD
            time.sleep(max(0, scheduled-time.time()))
            record = dict(tick=i, scheduled_at=utc(scheduled))
            if time.time() >= scheduled+PERIOD:
                record.update(product=None, summary=None, skip_reason='host missed scheduled interval')
            else:
                product = pool.submit(read, opt.frontend.rstrip('/')+PRODUCT_PATH, True)
                summary = pool.submit(read, opt.collector.rstrip('/')+'/api/v1/services/summary', False)
                record.update(product=product.result(), summary=summary.result())
            log.write(json.dumps(record, ensure_ascii=False, separators=(',',':'))+'\n')
    time.sleep(max(0, start+DURATION-time.time()))
    print('Window complete', utc(), flush=True)


if __name__ == '__main__':
    main()
