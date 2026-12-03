"""The Product Taxonomy (app/data/taxonomy.json; Brett, Nov 18, docs/mockups/product-taxonomy/): two levels, Product Area
› Feature, the keys `feedback.py issue <id> feature` takes in Workshop Vibes (`feedback.py features` reads them here),
and the order of docs/MAP.md, a heading per Product Area and each section named by one Feature."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "app" / "data" / "taxonomy.json"


def areas() -> list[dict]:
    return json.loads(FILE.read_text())["areas"]


def test_the_list_is_two_levels_with_keys_that_fit():
    raw = areas()
    keys = [a["key"] for a in raw] + [f["key"] for a in raw for f in a["features"]]
    assert len(keys) == len(set(keys)), "a key is used twice"
    assert all(re.fullmatch(r"[a-z][a-z0-9]{1,19}", k) for k in keys), "keys are short, lower case, no spaces (they're stored on issues)"
    assert all(a["features"] and a["title"] and a["what"] for a in raw)
    assert all(f["title"] and isinstance(f["map"], list) for a in raw for f in a["features"])


def test_docs_map_is_ordered_by_the_list_and_every_section_has_one_feature():
    """docs/MAP.md: a heading per Product Area in the list's order, then Everywhere; each top-level section is named in
    exactly one Feature's `map`, and sits under that Feature's Product Area, in the Features' order."""
    text = (ROOT / "docs" / "MAP.md").read_text()
    heads = re.findall(r"^## (.+)$", text, re.M)
    assert heads == [a["title"] for a in areas()] + ["Everywhere"]
    claimed = [(t, f["key"]) for a in areas() for f in a["features"] for t in f["map"]]
    names = [t for t, _ in claimed]
    assert len(names) == len(set(names)), "a section is named by two Features"
    for a, part in zip(areas(), re.split(r"^## .+$", text, flags=re.M)[1:], strict=False):
        found = re.findall(r"^- \*\*([^*]+)\*\*", part, re.M)
        assert found == [t for f in a["features"] for t in f["map"]], f"{a['title']}'s sections, in its Features' order"


def test_every_use_name_is_one_feature_use_counts():
    """A Feature's use names count the table's use on a Roadmap item's Evidence (Roadmap item 55, piece 3): each is a
    feature as Backstage › Feature use names it, or "page:<name>" for a page, so none silently counts 0 (the review of #613)."""
    from app import usage

    known = {usage._family(name) for _, name in usage.FEATURES} | {f"page:{name}" for _, name in usage.PAGES}
    unknown = [(f["key"], n) for a in areas() for f in a["features"] for n in f.get("use", ()) if n not in known]
    assert not unknown
