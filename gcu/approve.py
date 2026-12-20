"""Approve a waiting Gemini sign-in from a terminal on this computer.

  python -m gcu.approve          show the waiting request and ask y/n
  python -m gcu.approve --yes    approve it without asking
"""

import json
import os
import sys

STATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state")


def main() -> None:
    path = os.path.join(STATE, "pending-approval.json")
    if not os.path.exists(path):
        sys.exit("No sign-in is waiting for approval.")
    with open(path, encoding="utf-8") as f:
        req = json.load(f)
    print("Waiting sign-in request:")
    for k in ("client_name", "client_id", "redirect_uri", "requested_at"):
        print("  %-13s %s" % (k, req.get(k)))
    if "--yes" not in sys.argv:
        if input("Allow this client to control the computer? [y/N] ").strip().lower() != "y":
            sys.exit("Not approved.")
    open(os.path.join(STATE, "approve-" + req["id"]), "w").close()
    print("Approved.")


if __name__ == "__main__":
    main()
