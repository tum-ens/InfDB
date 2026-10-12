"""Wait for all deployed Compose services without external Python dependencies."""

import argparse
import json
import subprocess
import sys
import time


def parse_containers(output):
    """Compose versions emit either a JSON array or one JSON object per line."""
    try:
        containers = json.loads(output)
    except json.JSONDecodeError:
        containers = [json.loads(line) for line in output.splitlines() if line.strip()]
    if isinstance(containers, dict):
        containers = [containers]
    if not isinstance(containers, list) or not all(isinstance(item, dict) for item in containers):
        raise ValueError("Unexpected Compose JSON output")
    return containers


def wait_for_health(timeout=300, interval=5):
    deadline = time.monotonic() + timeout

    def compose(*args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Compose health check timed out")
        return subprocess.run(
            ["docker", "compose", *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=min(30, remaining),
        ).stdout

    expected = set(compose("config", "--services").split())
    if not expected:
        raise ValueError("No services configured for deployment")
    while True:
        containers = parse_containers(compose("ps", "--all", "--format", "json"))
        observed = set()
        ready = True
        for container in containers:
            service = container.get("Service")
            if service not in expected:
                continue
            observed.add(service)
            state = container.get("State")
            health = container.get("Health", "")
            print(f"{service}: state={state}, health={health or 'no healthcheck'}", flush=True)
            if state in {"exited", "dead", "removing"} or health == "unhealthy":
                raise ValueError(f"Deployment failed: {service} is {state}/{health}")
            # Several API services and pgAdmin currently have no Docker healthcheck.
            if state != "running" or health not in {"healthy", "", None}:
                ready = False
        missing = expected - observed
        if missing:
            print(f"Waiting for missing services: {', '.join(sorted(missing))}", flush=True)
        if ready and not missing:
            print("All deployed services are running; configured healthchecks are healthy.", flush=True)
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Compose health check timed out")
        time.sleep(min(interval, remaining))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--interval", type=float, default=5)
    args = parser.parse_args()
    if args.timeout <= 0 or args.interval <= 0:
        parser.error("timeout and interval must be positive")
    try:
        wait_for_health(args.timeout, args.interval)
    except (ValueError, TimeoutError, subprocess.SubprocessError, OSError) as error:
        print(f"Compose health check failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
