"""scripts/ddb_drift.py: telling D&D Beyond changing its sheet from what's simply not on these sheets."""

import importlib.util
from pathlib import Path


def _drift():
    spec = importlib.util.spec_from_file_location("ddb_drift", Path(__file__).parent.parent / "scripts" / "ddb_drift.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_a_renamed_or_retyped_field_is_drift_and_an_empty_part_isnt():
    d = _drift()
    copies = d.shape({"weight": 12, "stats": [{"id": 1, "value": 10}], "customItems": [{"name": "Rope"}], "askdnd": {"x": 1},
                      "race": {"fullName": "Elf", "subRaceShortName": "High"}})
    today = d.shape({"carried": 12, "stats": [{"id": 1, "value": "10"}], "customItems": [], "race": {"fullName": "Elf", "subRaceShortName": None}})
    gone, changed = d.compare(copies, today)
    assert gone == [".weight"]  # (not the custom item's name: these sheets have none; not askdnd's own; null is still there)
    assert changed == [".stats[].value: int → str"]


def test_a_parsed_sheet_missing_what_every_character_has_is_said():
    d = _drift()
    full = {"name": "Levi", "level": 8, "hit_points": {"max": 59}, "armor_class": 13, "abilities": [0] * 6, "saves": [0] * 6,
            "skills": [0] * 18, "classes": ["Druid"], "actions": ["Wild Shape"], "inventory": ["Staff"], "spells": ["Entangle"]}
    assert d.essentials(full) == []
    assert d.essentials({**full, "armor_class": None, "skills": []}) == ["Armor Class", "eighteen skills"]


def test_the_mini_starts_the_check_and_githubs_timer_stands_aside_on_a_day_it_did():
    """Issue 350 (Dec 8): GitHub's timer started the check 8 to 14 hours late and once skipped a day, so the Mini's
    nightly starts it (a workflow_dispatch); the timer stays as the backup, and on a day the check was started it runs
    and reports nothing, so Workshop Vibes hears one run a day."""
    import yaml

    root = Path(__file__).parent.parent
    flow = yaml.safe_load((root / ".github/workflows/ddb-drift.yml").read_text())
    on = flow.get("on") or flow.get(True)  # (YAML reads a bare `on` as true)
    assert "schedule" in on and "workflow_dispatch" in on
    steps = flow["jobs"]["drift"]["steps"]
    assert steps[0]["id"] == "today" and steps[0]["if"] == "github.event_name == 'schedule'"
    # (review of PR 638: only a start from main that went ahead counts; a cancelled one leaves it to the timer)
    assert "--event workflow_dispatch --branch main" in steps[0]["run"] and "24 hours ago" in steps[0]["run"]
    assert '.conclusion == "success" or .conclusion == "failure"' in steps[0]["run"] and '.status != "completed"' in steps[0]["run"]
    assert all("steps.today.outputs.skip != 'true'" in s["if"] for s in steps[1:])  # (the check and its report both)
    assert flow["permissions"]["actions"] == "read"
    nightly = (root / "scripts/real_table_nightly.sh").read_text()
    assert "actions/workflows/ddb-drift.yml/dispatches" in nightly and "\n    start_drift\n" in nightly
    # the token never on curl's command line (a file only its user reads, removed after); a refusal is in the nightly's
    # own report, which reaches Workshop Vibes (issue 360: a Sentry warning in the live test's environment reached nobody)
    assert '-K "$auth"' in nightly and 'rm -f "$auth"' in nightly and "Bearer $GH_DRIFT_TOKEN\" -H" not in nightly
    assert "sentry_sdk" not in nightly and nightly.index("\n    start_drift\n") < nightly.index("report nightly failed")
    assert nightly.count("${drift:+. $drift}") == 1 and 'report nightly failed "Part 1 and through the DM passed. $drift"' in nightly
    # killed mid-call, the token's file still goes; the seats' lock only if this script took it
    assert "trap cleanup EXIT" in nightly and "trap 'exit 143' TERM INT HUP" in nightly and "held=1" in nightly
