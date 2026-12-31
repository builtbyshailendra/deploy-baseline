"""Create and replay one synthetic ticket in the isolated rollout or restore drill."""
import json
import sys
from urllib.request import Request, urlopen


def submit(base: str, key: str, original: str | None = None, verify: str | None = None) -> None:
    title = f"Retry drill {key}"
    request = Request(
        base + "/api/requests",
        data=json.dumps({"title": title, "category": "access"}).encode(),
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
    if verify == "--verify":
        with urlopen(base + "/api/requests", timeout=10) as response:
            matches = [row["id"] for row in json.load(response) if row["title"] == title]
        if matches != [ticket]:
            sys.exit(f"Expected a single matching ticket, found {matches}")
        with urlopen(f"{base}/api/requests/{ticket}/events", timeout=10) as response:
            events = [(row["action"], row["actor"]) for row in json.load(response)]
        if events != [("created", "asha")]:
            sys.exit(f"Unexpected history for ticket #{ticket}: {events}")


if __name__ == "__main__":
    submit(*sys.argv[1:])
