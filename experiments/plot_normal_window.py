"""Plot only measured responses, summary states and accepted heartbeat intervals from one run."""
import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import pyplot as plt
from matplotlib.colors import ListedColormap, BoundaryNorm
from matplotlib.patches import Patch


def epoch(stamp):
    return datetime.fromisoformat(stamp.replace('Z','+00:00')).timestamp()


def main(folder):
    config = json.loads((folder/'window.json').read_text())
    db = json.loads((folder/'collector.json').read_text())
    probes = [json.loads(line) for line in (folder/'probes.jsonl').read_text().splitlines()]
    start, end = (epoch(config[key]) for key in ('start','end'))
    duration = (end-start)/60
    period = config['request_period_seconds']
    count = int((end-start)/period)
    has_product = 'product_samples' in db
    heights = [2.0, 1.5, 3.1, 1.7] if has_product else [2.0, 3.1, 1.7]
    fig, axes = plt.subplots(len(heights), 1, figsize=(12, 10 if has_product else 8.4),
                             sharex=True, gridspec_kw={'height_ratios': heights}, layout='constrained')
    page, states, heartbeat = axes[0], axes[-2], axes[-1]
    fig.suptitle('Product requests and monitoring signals', ha='left', x=.015, weight='bold', fontsize=19)
    palette = {'200 + product verified':'#07735a', 'HTTP error / invalid page':'#c3402c',
               'No HTTP response':'#7451ad'}
    ticks = defaultdict(list)
    for record in probes:
        p = record.get('product')
        if p:
            category = ('No HTTP response' if p['http_status'] is None else
                        ('200 + product verified' if p['ok'] else 'HTTP error / invalid page'))
            ticks[category].append(((epoch(p['started_at'])-start)/60,p['duration_ms']))
    for label, items in ticks.items():
        page.scatter(*zip(*items), color=palette[label], s=21, alpha=.85,
                     marker='o' if label.startswith('200') else 'x', label=f'{label} ({len(items)})')
    page.set_yscale('log')
    page.set_ylabel('Response time (ms)')
    page.set_title('Product detail page  ·  one GET every 10 s', loc='left', weight='bold', fontsize=12)
    page.legend(loc='lower right', bbox_to_anchor=(1,1.01), ncol=2, frameon=False, fontsize=8)
    if has_product:
        compare = axes[1]
        rows = [[], [], []]
        for record in probes:
            request, summary = record.get('product'), record.get('summary') or {}
            check = summary.get('product_check')
            if request:
                rows[0].append((request['finished_at'], 'SUCCESS' if request['ok'] else 'FAILURE'))
            if check:
                rows[2].append((summary['generated_at'], check['status']))
        for sample in db['product_samples']:
            at = sample['finished_at']
            if start <= epoch(at) < end:
                rows[1].append((at, 'SUCCESS' if sample['result'] == 'success' else 'FAILURE'))
        colors = {'SUCCESS': '#07735a', 'FAILURE': '#c3402c', 'UNKNOWN': '#7451ad'}
        for y, observations in enumerate(rows):
            for label, color in colors.items():
                times = [(epoch(at)-start)/60 for at, status in observations if status == label]
                compare.scatter(times, [y]*len(times), marker='|', color=color, s=74)
        compare.set_title('Product page outcomes by source', loc='left', weight='bold', fontsize=12)
        compare.set_yticks([0,1,2], ['External GET', 'In-cluster GET', 'Dashboard API'], fontsize=9)
        compare.set_ylim(2.5,-.5)
        compare.legend(handles=[Patch(facecolor=c,label=s) for s,c in colors.items()],
                       loc='lower right', bbox_to_anchor=(1,1.01), ncol=3, fontsize=8, frameon=False)
    statuses = ['No observation','UP','WARN','DOWN','UNKNOWN']
    colors = ['#eaecef','#b3ddc8','#e1a137','#b43d35','#71829b']
    ids = ['cartservice','frontend','productcatalogservice'] + sorted(set(config['services'])-{'cartservice','frontend','productcatalogservice'})
    grid = [[0]*count for _ in ids]
    for record in probes:
        summary = record.get('summary') or {}
        if not summary.get('generated_at'):
            continue
        for j,service in enumerate(ids):
            grid[j][record['tick']] = statuses.index(summary['services'][service]['status'])
    states.imshow(grid, extent=(0,duration,len(ids)-.5,-.5), aspect='auto', interpolation='nearest',
                  cmap=ListedColormap(colors), norm=BoundaryNorm([-.5,.5,1.5,2.5,3.5,4.5],5))
    states.set_yticks(range(len(ids)),ids,fontsize=9)
    states.set_title('Dashboard at each paired request  ·  10 s slots', loc='left', weight='bold', fontsize=12)
    present = {n for row in grid for n in row}
    states.legend(handles=[Patch(facecolor=colors[i],label=statuses[i]) for i in range(len(colors)) if i in present],
                  loc='upper right', bbox_to_anchor=(1,1.16), ncol=5, fontsize=9, frameon=False)
    for color,node in zip(['#087b83','#a96729','#625386'],config['nodes']):
        times = sorted(epoch(r['received_at']) for r in db['heartbeats'] if r['node_id']==node and r['accepted'])
        # One mark per minute: largest receive interval ending in that minute.
        maxima = {}
        for a,b in zip(times,times[1:]):
            if start <= b < end:
                m = int((b-start)//60)
                maxima[m] = max(maxima.get(m,0),b-a)
        heartbeat.plot([i+.5 for i in maxima],list(maxima.values()),'.-',linewidth=1.15,alpha=.85,color=color,label=node)
    heartbeat.axhline(20,color='#a33f41',linestyle='--',linewidth=1,label='20 s threshold')
    heartbeat.set_ylim(bottom=0)
    heartbeat.set_ylabel('Receive gap (s)')
    heartbeat.set_title('Node heartbeats  ·  maximum gap ending in each minute', loc='left', weight='bold', fontsize=12)
    heartbeat.legend(loc='center right',fontsize=8,ncol=2)
    heartbeat.set_xlabel(f'Minutes since {config["start"][:19].replace("T"," ")} UTC')
    heartbeat.set_xlim(0,duration)
    for ax in axes:
        ax.spines[['top','right']].set_visible(False)
    for ax in (page,heartbeat):
        ax.grid(axis='y',alpha=.18)
    fig.savefig(folder/'timeline.png',dpi=145)
    plt.close(fig)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    main(parser.parse_args().folder)
