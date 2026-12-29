"""Publish a previously exported storefront from stdin. Never forwards raw JSON."""

import json
import os
import re
import sys
import time

import httpx

VP = "85ad13f7-3d1b-5128-9eb2-7cd8ee0b5741"


def convert(storefront: dict, captured_at: int) -> dict:
    panel = storefront["SkinsPanelLayout"]
    prices = {row["OfferID"]: row["Cost"][VP] for row in panel["SingleItemStoreOffers"]}
    return {
        "expires_at": captured_at + panel["SingleItemOffersRemainingDurationInSeconds"],
        "offers": [{"id": uid, "vp": prices[uid]} for uid in panel["SingleItemOffers"]],
    }


def main():
    domain = os.environ["DOMAIN"]
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", domain):
        raise SystemExit("Set DOMAIN to a hostname")
    try:
        captured = int(sys.argv[1])
        if captured > time.time():
            raise ValueError
        data = convert(json.load(sys.stdin), captured)
    except (ValueError, KeyError, TypeError, IndexError):
        raise SystemExit(
            "Expected capture Unix timestamp and storefront JSON on stdin"
        ) from None
    response = httpx.put(
        f"https://{domain}/api/offers",
        headers={"Authorization": "Bearer " + os.environ["FEED_KEY"]},
        json=data,
        timeout=15,
    )
    if response.status_code != 204:
        raise SystemExit(f"Import failed: HTTP {response.status_code}")
    print("Imported")


if __name__ == "__main__":
    main()
