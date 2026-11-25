"""Measure one checkout path failure on the dedicated local Online Boutique kind fixture."""
import argparse
import os
import re

from run_e3 import main


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("--context", default=os.getenv("E4_CONTEXT"), required=not os.getenv("E4_CONTEXT"))
    parser.add_argument("--kubeconfig", default=os.getenv("KUBECONFIG"))
    parser.add_argument("--docker-context", default=os.getenv("DOCKER_CONTEXT", "default"))
    parser.add_argument("--frontend-port", type=int, default=12891)
    parser.add_argument("--collector-port", type=int, default=12892)
    parser.add_argument("--check-only", action="store_true")
    options = parser.parse_args()
    if not __debug__ or not re.fullmatch(r"e4-live-\d{2}", options.run) or not options.context.startswith("kind-"):
        parser.error("Use a fresh e4-live-NN run ID, a dedicated kind context and Python with assertions enabled")
    main(options, experiment="e4")
