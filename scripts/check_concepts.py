"""Check that each legal concept's search puts its expected report in the top 5.

Every search reaches the upstream, so the checks are spaced out. Usage (the
token is read from a file and never printed)::

    HANSARD_CHECK_BASE=http://127.0.0.1:8000 HANSARD_CHECK_TOKEN_FILE=... \\
        python scripts/check_concepts.py [--delay 5] [--show]

``--show`` prints the top five of every search, to choose an expected report.
Exits 1 when any concept misses its report.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import httpx

from hansard_gateway.concepts import CONCEPTS

TOP = 5


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--delay", type=float, default=5.0)
    parser.add_argument("--show", action="store_true")
    args = parser.parse_args()
    token = Path(os.environ["HANSARD_CHECK_TOKEN_FILE"]).read_text().strip()
    client = httpx.Client(
        base_url=os.environ["HANSARD_CHECK_BASE"], timeout=120)
    missed = 0
    for n, concept in enumerate(CONCEPTS):
        if n:
            time.sleep(args.delay)
        response = client.get(f"/a/{token}/search",
                              params={"q": concept.query, "format": "json"})
        response.raise_for_status()
        hits = response.json()["hits"][:TOP]
        ids = [h["link_id"] for h in hits]
        position = ids.index(concept.link_id) + 1 if concept.link_id in ids else None
        missed += position is None
        print(f"{position or '-':>2}  {concept.heading}")
        if args.show or position is None:
            for h in hits:
                print(f"      {h['link_id']}  {h['date']}  {h['title']}")
    print(f"{len(CONCEPTS) - missed} of {len(CONCEPTS)} in the top {TOP}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
