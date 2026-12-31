"""Create one ticket before backup, then replay it through the same public API."""
import json
import sys
from urllib.request import Request, urlopen


def submit(base: str, key: str, original: str | None = None) -> None:
    request = Request(
        base + "/api/requests",
        data=json.dumps({"title": "Restore drill", "category": "access"}).encode(),
        headers={"Content-Type": "application/json", "Idempotency-Key": key, "X-Acting-As": "asha"},
    )
    expected = 201 if original is None else 200
    with urlopen(request, timeout=10) as response:
        if response.status != expected:
            sys.exit(f"Expected HTTP {expected}, got {response.status}")
        ticket = json.load(response)["id"]
    if type(ticket) is not int or ticket < 1:
        sys.exit("Missing valid ticket ID")
    if original is None:
        print(ticket)
    elif str(ticket) != original:
        sys.exit(f"Retry returned ticket #{ticket}, expected #{original}")


if __name__ == "__main__":
    submit(*sys.argv[1:])
