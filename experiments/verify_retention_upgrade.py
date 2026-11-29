"""Capture read-only E5 API evidence or compare two saved responses offline."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.request import urlopen

BASE = "http://127.0.0.1:13896/api/v1"
FOCUS = "7235e9d4-d788-46dd-927a-b5f84455c091"


def read(path):
    return json.loads(path.read_text())


def capture():
    def get(endpoint):
        with urlopen(BASE + "/" + endpoint, timeout=12) as r:
            return json.load(r)
    feed = get("incidents?kind=availability")
    samples = {}
    for event in feed["recent_recovered"]:
        service, = event["service_ids"]
        for phase in ("opening","recovery"):
            for sample_id in event[phase]["sample_ids"]:
                route = f"services/{service}/samples/{sample_id}"
                if route not in samples:
                    samples[route] = get(route)
    return dict(origin=BASE,feed=feed,samples=samples,completed_at=datetime.now(timezone.utc).isoformat())


def verify(before, after):
    def index(data):
        events = {e["event_id"]:e for e in data["feed"]["recent_recovered"]}
        assert FOCUS in events and events[FOCUS]["service_ids"] == ["cartservice"]
        paths = set()
        for event in events.values():
            service, = event["service_ids"]
            assert event["kind"]=="availability" and event["recovered_at"] and event["severity"]=="CRITICAL"
            for phase,total in [("opening",3),("recovery",2)]:
                ids = event[phase]["sample_ids"]
                assert len(ids)==len(set(ids))==total
                rows = []
                for sample_id in ids:
                    route = f"services/{service}/samples/{sample_id}"
                    paths.add(route)
                    row = data["samples"][route]
                    assert (row["service_id"],row["sample_id"],row["source_id"]) == (service,sample_id,"payment-probe")
                    assert row["voted"] and row["observed_at"] and row["received_at"]
                    if phase=="opening":
                        assert row["ready_endpoints"]==0 and row["probe_result"] in ("timeout","error")
                    else:
                        assert row["ready_endpoints"]>=1 and row["probe_result"]=="success"
                    rows.append(row)
                slots = [int(datetime.fromisoformat(r["observed_at"]).timestamp())//5 for r in rows]
                assert slots==list(range(slots[0],slots[0]+total))
                assert rows[-1]["received_at"]==event["opened_at" if phase=="opening" else "recovered_at"]
        assert paths == data["samples"].keys()
        return events
    first, second = index(before), index(after)
    common = first.keys() & second.keys()
    assert first.keys() <= second.keys(), "One or more saved events fell outside the recent feed"
    for eid in common:
        assert first[eid] == second[eid], f"Event field mismatch: {eid}"
    for route,row in before["samples"].items():
        assert row==after["samples"][route], f"Sample field mismatch: {route}"
    return dict(verified=True, focus_event=FOCUS, focus_opening=first[FOCUS]["opening"]["sample_ids"],
                focus_recovery=first[FOCUS]["recovery"]["sample_ids"], equal_event_ids=sorted(common),
                identical_events=len(common),identical_samples=len(before["samples"]),
                sample_fields=sorted(next(iter(before["samples"].values()))),
                before_generated_at=before["feed"]["generated_at"],after_generated_at=after["feed"]["generated_at"])


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["before","after","check"])
    parser.add_argument("directory", type=Path)
    args=parser.parse_args()
    if not __debug__:
        parser.error("Run with assertions enabled")
    if args.mode=="check":
        print(json.dumps(verify(read(args.directory/"before.json"),read(args.directory/"after.json")),indent=2))
    else:
        data=capture()
        verify(data,data)
        target=args.directory/(args.mode+".json")
        if target.exists():
            raise FileExistsError(target)
        temp=target.with_suffix(".tmp")
        with temp.open("x") as f:
            json.dump(data,f,ensure_ascii=False,indent=2)
            f.write("\n")
        temp.rename(target)
        print(target,len(data["samples"]))
