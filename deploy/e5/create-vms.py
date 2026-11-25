"""Create the three dedicated Lima VZ machines for the E5 lab."""
import argparse
import json
import os
from pathlib import Path
import subprocess

NODES = {"e5-server": "3GiB", "e5-worker-a": "3GiB", "e5-worker-b": "2GiB"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--app-images", type=Path, required=True)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--digest", required=True, help="verified digest, e.g. sha512:...")
    parser.add_argument("--only", choices=NODES)
    args = parser.parse_args()
    state = args.state.resolve(strict=True)
    app_images = args.app_images.resolve(strict=True)
    assets = (state / "bootstrap-assets").resolve(strict=True)
    image = args.image.resolve(strict=True)
    limactl = str(state / "lima/bin/limactl")
    env = dict(os.environ, LIMA_HOME=str(state / "vms"))
    for node, memory in NODES.items():
        if args.only and node != args.only:
            continue
        # LIMA_HOME is exclusive to this E5 cluster. Existing instances must be resumed explicitly.
        config = {
            "vmType": "vz", "arch": "aarch64", "cpus": 2, "memory": memory, "disk": "22GiB",
            "images": [{"location": str(image), "arch": "aarch64", "digest": args.digest}],
            "containerd": {"system": False, "user": False}, "rosetta": {"enabled": True, "binfmt": True},
            "networks": [{"vzNAT": True, "interface": "e5net"}],
            "ssh": {"loadDotSSHPubKeys": False, "forwardAgent": False},
            "mountType": "virtiofs", "mounts": [{"location": str(assets), "mountPoint": "/mnt/e5-bootstrap",
                                                 "writable": False},
                                                {"location": str(app_images), "mountPoint": str(app_images),
                                                 "writable": False}],
            "portForwards": [{"guestPortRange": [1, 65535], "ignore": True}],
        }
        file = state / (node + ".yaml")
        file.write_text(json.dumps(config, indent=2))
        flags = ["start", "--tty=false", "--timeout=6m"]
        if (state / "vms" / node).exists():
            raise SystemExit(f"existing {node}: inspect with limactl list and use limactl start {node}")
        subprocess.run([limactl, *flags, "--name="+node, str(file)], env=env, check=True)


if __name__ == "__main__":
    main()
