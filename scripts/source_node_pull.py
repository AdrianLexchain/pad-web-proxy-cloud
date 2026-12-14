"""A source node that pulls changes from the DW (GET /v1/updates/employees?since=N).

The cursor (last seq) is kept in a local file, so a restarted consumer
continues where it stopped. Messages are deduplicated by messageId.

    python -m scripts.source_node_pull --url http://localhost:8080 --interval 2
"""
import argparse
import json
import time
import urllib.request
import uuid
from pathlib import Path


def poll_once(url: str, since: int, seen: set[str]) -> int:
    request = urllib.request.Request(f"{url}/v1/updates/employees?since={since}&limit=100",
                                     headers={"X-Correlation-ID": f"pull-{uuid.uuid4()}"})
    with urllib.request.urlopen(request, timeout=5) as response:
        page = json.load(response)
    for message in page["items"]:
        if message["schemaVersion"] != 1:
            print(f"skip unsupported schemaVersion {message['schemaVersion']} seq={message['payload']['seq']}")
            continue
        if message["messageId"] in seen:
            continue
        seen.add(message["messageId"])
        payload = message["payload"]
        print(f"seq={payload['seq']} employee={payload['employeeId']} version={payload['version']} "
              f"changes={payload['changes']} correlationId={message['correlationId']}")
    return page["nextSince"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--cursor-file", default=".pull-cursor")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    cursor_file = Path(args.cursor_file)
    since = int(cursor_file.read_text()) if cursor_file.exists() else 0
    seen: set[str] = set()
    while True:
        try:
            since = poll_once(args.url.rstrip("/"), since, seen)
            cursor_file.write_text(str(since))
        except OSError as exc:
            print(f"poll failed, retry in {args.interval}s: {exc}")
        if args.once:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
