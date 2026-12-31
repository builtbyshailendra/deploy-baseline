#!/usr/bin/env python3
"""Call a URL a few times a second until stopped, then report how many calls failed.

    python3 scripts/watch.py http://127.0.0.1:8080/api/ready &
    ...deploy something...
    kill -TERM %1        # prints the summary; exits 1 if any call failed

CI samples readiness while a bad release is rolled back. The separate retry
drill checks ticket identity. Standard library only.
"""
from __future__ import annotations

import signal
import sys
import time
import urllib.error
import urllib.request

url = sys.argv[1]
calls = 0
failures: list[str] = []
stopping = False


def stop(*_: object) -> None:
    # Finish the in-flight probe. Interrupting urlopen could hide a timeout.
    global stopping
    stopping = True


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
started = time.monotonic()
while not stopping:
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            if response.status != 200:
                failures.append(f"{time.monotonic() - started:6.1f}s HTTP {response.status}")
    except (urllib.error.URLError, OSError) as error:
        failures.append(f"{time.monotonic() - started:6.1f}s {error}")
    calls += 1
    if not stopping:
        time.sleep(0.2)

if not calls:
    sys.exit("No readiness probe completed")
print(f"{calls} calls to {url} over {time.monotonic() - started:.0f}s, {len(failures)} failed")
for failure in failures[:20]:
    print("  ", failure)
sys.exit(1 if failures else 0)
