"""Build the RU display catalog and EN names for matching Telegram messages."""

import json
from pathlib import Path
from uuid import UUID

import httpx

INDEX = Path(__file__).parent / "static" / "skins.json"
ENGLISH = INDEX.with_name("english.json")


def build(skins):
    index = {}
    for skin in skins:
        if not skin["contentTierUuid"] or not skin["levels"]:
            continue
        level = skin["levels"][0]
        if not (skin["displayIcon"] or level["displayIcon"]):
            continue
        key = str(UUID(level["uuid"]))
        index[key] = {
            "name": " ".join(skin["displayName"].split()),
            "icon": str(UUID(skin["uuid"])) if skin["displayIcon"] else None,
        }
    return index


def download(language):
    response = httpx.get(
        "https://valorant-api.com/v1/weapons/skins",
        params={"language": language},
        timeout=30,
    )
    response.raise_for_status()
    return build(response.json()["data"])


if __name__ == "__main__":
    index = download("ru-RU")
    en = {uid: item["name"] for uid, item in download("en-US").items() if uid in index}
    if not index or len(en) < 0.95 * len(index):
        raise SystemExit("Incomplete catalog, keeping last version")
    for path, data in [(INDEX, index), (ENGLISH, en)]:
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
    print(f"{len(index)} skins, {len(en)} EN aliases")
