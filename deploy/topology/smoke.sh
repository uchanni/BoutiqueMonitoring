#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
image=boutique-topology-agent:l3-v1
options=(--read-only --cap-drop ALL --security-opt=no-new-privileges
         -v "$root/src/agent/test_topology_agent.py:/app/test_topology_agent.py:ro")
fixture=$(docker run -d --rm --network none --user 1000:1000 "${options[@]}" "$image" python -Bu test_topology_agent.py fixture)
trap 'docker stop -t 0 "$fixture" >/dev/null' EXIT
for ((i=0;i<50;i++)); do
  if docker logs "$fixture" | grep -q 'fixture ready'; then break; fi
  sleep .1
done
docker run --rm --network "container:$fixture" --user 65532:65532 "${options[@]}" "$image" \
  python -Bu test_topology_agent.py observe
