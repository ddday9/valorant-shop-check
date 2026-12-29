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
    duration = panel["SingleItemOffersRemainingDurationInSeconds"]
    if type(duration) is not int or not 1 <= duration <= 86400:
        raise ValueError("Invalid daily duration")
    prices = {}
    for row in panel["SingleItemStoreOffers"]:
        offer_id = row["OfferID"].lower()
        if offer_id in prices:
            raise ValueError("Duplicate daily offer")
        prices[offer_id] = row["Cost"][VP]
    order = panel.get("SingleItemOffers", list(prices))
    return {
        "expires_at": captured_at + duration,
        "offers": [{"id": uid.lower(), "vp": prices[uid.lower()]} for uid in order],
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
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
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
