"""Receiver-side, data-bearing TCP socket observations from one Boutique Pod."""
from datetime import datetime, timezone
from ipaddress import IPv6Address, ip_address
import json
import logging
import os
from pathlib import Path
import re
import ssl
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from service_catalog import SERVICES


TARGET_PORTS = {name: port for name, (_, port) in SERVICES.items()}
TARGET_PORTS.update(frontend=8080, emailservice=8080)
APP_LABEL = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")
EXCLUDED_APPS = {"redis-cart", "loadgenerator"}
CREDENTIALS = Path("/var/run/topology")
POD_LIST = "https://kubernetes.default.svc/api/v1/namespaces/boutique/pods?" + urlencode({
    "fieldSelector": "status.phase=Running",
})
COLLECTOR = "http://collector.monitoring.svc:8000/api/v1/topology/observations"


def normalize_ip(address):
    parsed = ip_address(address)
    if isinstance(parsed, IPv6Address) and parsed.ipv4_mapped:
        return str(parsed.ipv4_mapped)
    return str(parsed)


def endpoint(text):
    address, port = text.rsplit(":", 1)
    return normalize_ip(address.strip("[]")), int(port)


def socket_counters(lines, target_port):
    """Key by kernel socket cookie and both endpoints to distinguish tuple reuse."""
    counters = {}
    for line in lines.splitlines():
        fields = line.split()
        if fields[:1] == ["ESTAB"]:
            fields = fields[1:]
        if len(fields) < 5 or not all(value.isdigit() for value in fields[:2]):
            continue
        try:
            local, remote = map(endpoint, fields[2:4])
            stats = dict(field.split(":", 1) for field in fields[4:] if ":" in field)
            rx, tx = int(stats["bytes_received"]), int(stats["bytes_sent"])
            if local[1] == target_port and rx > 0 and tx > 0:
                counters[(stats["sk"], local, remote)] = (rx, tx)
        except (ValueError, KeyError):
            continue
    return counters


def read_sockets(port):
    result = subprocess.run(
        ["ss", "-HntieO", "state", "established", "sport", "=", f":{port}"],
        capture_output=True, text=True, check=True, timeout=3,
    )
    # ss can fall back to /proc/net/tcp on a netlink error, losing TCP_INFO.
    # An isolated sidecar can see socket cookies without seeing another
    # container's cgroup. iproute2 emits this unrelated warning with -e.
    warnings = set(result.stderr.splitlines()) - {"Failed to open cgroup2 by ID", ""}
    if warnings:
        raise RuntimeError(f"ss: {', '.join(sorted(warnings))}")
    return socket_counters(result.stdout, port)


def pod_map(items):
    by_ip = {}
    for pod in items:
        meta, status = pod["metadata"], pod["status"]
        name = meta.get("labels", {}).get("app")
        if meta.get("namespace") != "boutique" or status.get("phase") != "Running":
            continue
        eligible = (isinstance(name, str) and APP_LABEL.fullmatch(name) and
                    name not in EXCLUDED_APPS and meta.get("uid") and
                    not meta.get("deletionTimestamp") and not pod.get("spec", {}).get("hostNetwork"))
        # Reserve even an ineligible Pod's IP to prevent ambiguous attribution.
        owner = (name, meta["uid"]) if eligible else None
        addresses = status.get("podIPs") or [{"ip": status.get("podIP")}]
        for entry in addresses:
            if entry.get("ip"):
                address = normalize_ip(entry["ip"])
                if address in by_ip and by_ip[address] != owner:
                    by_ip[address] = None  # ambiguous address, discard
                else:
                    by_ip[address] = owner
    return by_ip


def read_pods(tls):
    token = (CREDENTIALS / "token").read_text().strip()
    req = Request(POD_LIST, headers={"Authorization": f"Bearer {token}"})
    with urlopen(req, context=tls, timeout=2) as response:
        data = json.load(response)
    if data.get("kind") != "PodList" or data.get("metadata", {}).get("continue"):
        raise ValueError("Incomplete Pod list")
    return pod_map(data["items"])


def observations(destination, uid, changed, by_ip):
    peers = []
    for (_, (local_ip, port), (source_ip, source_port)), (rx, tx) in changed.items():
        source = by_ip.get(source_ip)
        if not source or source[1] == uid or by_ip.get(local_ip) != (destination, uid):
            continue
        peers.append(dict(source=source[0], source_pod_uid=source[1], source_ip=source_ip,
                          source_port=source_port, destination_ip=local_ip, destination_port=port,
                          bytes_received=rx, bytes_sent=tx))
    return peers


def post(batch):
    body = json.dumps(batch).encode()
    request = Request(COLLECTOR, data=body, headers={"Content-Type": "application/json"})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=2) as response:
                response.read()
            return
        except OSError:
            if attempt:
                raise


def tick(destination, uid, previous, tls):
    port = TARGET_PORTS[destination]
    current = read_sockets(port)
    at = datetime.now(timezone.utc).isoformat()
    changed = {key: value for key, value in current.items() if previous.get(key) != value}
    # Keep the observation baseline even when metadata or transport fails. An idle
    # socket must not acquire a new timestamp (or owner) on a later successful tick.
    previous.clear()
    previous.update(current)
    if changed:
        peers = observations(destination, uid, changed, read_pods(tls))
        for i in range(0, len(peers), 1024):
            post(dict(destination=destination, destination_pod_uid=uid,
                      observed_at=at, peers=peers[i:i+1024]))


def main():
    destination, uid = os.environ["DESTINATION"], os.environ["POD_UID"]
    if destination not in TARGET_PORTS or not uid:
        raise ValueError("Expected Boutique destination and Pod UID")
    tls = ssl.create_default_context(cafile=str(CREDENTIALS / "ca.crt"))
    previous = {}
    while True:
        start = time.monotonic()
        try:
            tick(destination, uid, previous, tls)
        except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
            logging.warning("Topology observation skipped: %s", exc)
        time.sleep(max(0.05, 1 - (time.monotonic() - start)))


if __name__ == "__main__":
    main()
