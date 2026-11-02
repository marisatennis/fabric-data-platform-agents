"""Wizard: multi-round elicitation with a revision pass before accept."""

from __future__ import annotations

import yaml

from data_platform_agents.synthetics.wizard import BriefWizard, run_wizard


class ScriptedIO:
    def __init__(self, answers: list[str]):
        self.answers = iter(answers)
        self.said: list[str] = []

    def ask(self, prompt: str) -> str:
        try:
            return next(self.answers)
        except StopIteration:  # default everything once the script runs out
            return ""

    def say(self, msg: str) -> None:
        self.said.append(msg)


BASE_ANSWERS = [
    # scenario
    "Kestrel Energy", "kestrel", "utilities", "", "2026-10-05",
    "site", "tariff", "account holder", "meter reading", "reading line",
    "consumption level",
    # people (blank name ends the section)
    "Dana Fox", "Head of Retail Energy",
    "Ian Marsh", "Finance Controller",
    "Priti Shah", "IT Platform Lead",
    "",
    # products (blank title ends)
    "Consumption analytics", "event_stream", "Dana Fox",
    "billed consumption, unit revenue", "daily consumption view by 07:00",
    "",
    # systems (blank name ends)
    "MeterFlow head-end", "meterflow", "", "Dana Fox", "Priti Shah",
    "nightly", "y",
    "Tariff master", "tariff_master", "", "Ian Marsh", "Priti Shah",
    "weekly full reload", "n",
    "",
    # dq picks: duplicate_natural_key + sparse_column (menu numbers 3, 5)
    "3,5",
    "tariff_master", "duplicate tariff rows from the re-import", "high",
    "meterflow", "membership numbers mostly blank", "low",
    # contradictions / scale / seed
    "1", "300", "20261005",
]


def test_wizard_accepts_valid_brief(tmp_path):
    io = ScriptedIO(BASE_ANSWERS + ["accept"])
    path = run_wizard(tmp_path / "brief.yaml", ask=io.ask, say=io.say)
    data = yaml.safe_load(path.read_text())
    assert data["client_name"] == "Kestrel Energy"
    assert data["vocab"]["actor"] == "account holder"
    assert [p["kind"] for p in data["dq_picks"]] == [
        "duplicate_natural_key", "sparse_column"]
    assert len(data["people"]) == 3


def test_wizard_revise_section_before_accept():
    """User reviews, jumps back into `scenario`, changes the client name,
    then accepts — the revision must stick."""
    revised_scenario = [
        "Kestrel Power Group", "kestrel", "utilities", "", "2026-10-05",
        "site", "tariff", "account holder", "meter reading", "reading line",
        "consumption level",
    ]
    io = ScriptedIO(BASE_ANSWERS + ["scenario"] + revised_scenario + ["accept"])
    brief = BriefWizard(ask=io.ask, say=io.say).run()
    assert brief.client_name == "Kestrel Power Group"
    # everything else survived the revision round
    assert brief.systems[0].key == "meterflow"


def test_wizard_blocks_invalid_until_fixed():
    """A sponsor not in the cast fails validation; the wizard loops to the
    products section instead of accepting garbage."""
    answers = list(BASE_ANSWERS)
    idx = answers.index("Consumption analytics") + 2  # sponsor answer slot
    answers[idx] = "Nobody Realname"
    fix_products = [
        "Consumption analytics", "event_stream", "Dana Fox",
        "billed consumption", "daily consumption view by 07:00", "",
    ]
    io = ScriptedIO(answers + ["accept"] + ["products"] + fix_products + ["accept"])
    brief = BriefWizard(ask=io.ask, say=io.say).run()
    assert brief.products[0].sponsor == "Dana Fox"
    assert any("Problems to fix" in s for s in io.said)
