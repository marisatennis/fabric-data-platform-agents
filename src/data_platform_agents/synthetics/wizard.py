"""Interactive brief wizard — ask, propose, revise, confirm.

Collects a :class:`~.schemas.ScenarioBrief` over several question rounds
instead of one shot: scenario → cast → products → systems → DQ menu →
review. At the review step the user can jump back into any section and
change answers before anything is generated; the accepted brief is written
to YAML so it can be re-edited and re-generated any time (generation is
deterministic given brief + seed).

IO is injected (``ask``/``say`` callables) so tests can drive the wizard
with scripted answers; the CLI passes ``input``/``print``.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Callable

import yaml

from .schemas import (
    DQKind,
    DQPickBrief,
    PersonBrief,
    ProductBrief,
    ScenarioBrief,
    SystemBrief,
)

Ask = Callable[[str], str]
Say = Callable[[str], None]

DQ_MENU_HELP: list[tuple[DQKind, str]] = [
    ("orphan_child_fk", "event lines reference keys purged from the item master"),
    ("stale_reference", "an entity trades in the facts but is missing from its master list"),
    ("duplicate_natural_key", "duplicate rows for one business key (re-import leftovers)"),
    ("null_rate", "a key column is empty on a meaningful share of rows"),
    ("sparse_column", "a column is mostly empty (stalled initiative)"),
    ("negative_values", "a measure goes negative for one scoped entity"),
    ("missing_partition", "one entity-day of the snapshot is blank (failed job)"),
]


def _ask_default(ask: Ask, prompt: str, default: str) -> str:
    raw = ask(f"{prompt} [{default}]: ").strip()
    return raw or default


def _slug(s: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in s.lower()).strip("-")


class BriefWizard:
    def __init__(self, ask: Ask = input, say: Say = print):
        self.ask = ask
        self.say = say
        self.data: dict = {}

    # -- sections -------------------------------------------------------------

    def section_scenario(self) -> None:
        self.say("\n== Scenario ==")
        client = _ask_default(self.ask, "Client name", "Harborview Mutual")
        self.data["client_name"] = client
        self.data["engagement_key"] = _ask_default(
            self.ask, "Engagement key (folder name)", _slug(client.split()[0]))
        self.data["sector"] = _ask_default(self.ask, "Sector", "insurance")
        self.data["project_name"] = _ask_default(
            self.ask, "Project name", f"Fabric Data Platform — {client}")
        self.data["start_date"] = _ask_default(
            self.ask, "Engagement start date (YYYY-MM-DD)", date.today().isoformat())
        self.say("Vocabulary — what are things called in this domain?")
        self.data["vocab"] = {
            "site": _ask_default(self.ask, "  a location is a", "branch"),
            "item": _ask_default(self.ask, "  a thing sold/serviced is a", "product"),
            "actor": _ask_default(self.ask, "  a person transacting is a", "customer"),
            "event": _ask_default(self.ask, "  a transaction event is a", "order"),
            "event_line": _ask_default(self.ask, "  its line item is an", "order line"),
            "level": _ask_default(self.ask, "  the daily level measured is", "stock on hand"),
        }

    def section_people(self) -> None:
        self.say("\n== Cast ==  (blank name to finish; at least 2)")
        people = []
        while True:
            name = self.ask(f"Person {len(people) + 1} name: ").strip()
            if not name:
                if len(people) >= 2:
                    break
                self.say("Need at least two people.")
                continue
            role = _ask_default(self.ask, f"  {name}'s role", "Head of Operations")
            people.append({"name": name, "role": role})
        self.data["people"] = people

    def section_products(self) -> None:
        self.say("\n== Data products ==  (1-3; contrast a transaction product "
                 "with a periodic-snapshot product for the best fixture)")
        names = [p["name"] for p in self.data["people"]]
        products = []
        while True:
            title = self.ask(f"Product {len(products) + 1} title "
                             f"(blank to finish{', need 1+' if not products else ''}): ").strip()
            if not title:
                if products:
                    break
                continue
            shape = _ask_default(
                self.ask, "  shape — event_stream or periodic_snapshot",
                "event_stream" if not products else "periodic_snapshot")
            sponsor = _ask_default(self.ask, f"  sponsor (one of {names})", names[0])
            metrics_raw = _ask_default(
                self.ask, "  headline metrics, comma-separated",
                "net revenue, units sold")
            success = _ask_default(
                self.ask, "  success criterion (one sentence)",
                "numbers on desks by 09:00 every Monday")
            products.append({
                "key": _slug(title)[:12] or f"p{len(products) + 1}",
                "title": title, "shape": shape, "sponsor": sponsor,
                "metrics": [m.strip() for m in metrics_raw.split(",") if m.strip()],
                "success_criterion": success,
            })
            if len(products) == 3:
                break
        self.data["products"] = products

    def section_systems(self) -> None:
        self.say("\n== Source systems ==  (blank name to finish; at least 1)")
        names = [p["name"] for p in self.data["people"]]
        systems = []
        while True:
            name = self.ask(f"System {len(systems) + 1} name (blank to finish): ").strip()
            if not name:
                if systems:
                    break
                continue
            key = _ask_default(self.ask, "  key (bronze source_system segment)",
                               _slug(name.split()[0]).replace("-", "_"))
            systems.append({
                "key": key, "name": name,
                "vendor": self.ask("  vendor (blank for in-house): ").strip() or None,
                "business_owner": _ask_default(self.ask, f"  business owner ({names})", names[0]),
                "technical_owner": _ask_default(self.ask, f"  technical owner ({names})", names[-1]),
                "refresh_cadence": _ask_default(self.ask, "  refresh cadence", "nightly"),
                "contains_pii": _ask_default(self.ask, "  contains PII? y/n", "n").lower().startswith("y"),
            })
        self.data["systems"] = systems

    def section_dq(self) -> None:
        self.say("\n== Planted data-quality issues ==")
        for i, (kind, blurb) in enumerate(DQ_MENU_HELP, 1):
            self.say(f"  {i}. {kind} — {blurb}")
        picks = []
        sys_keys = [s["key"] for s in self.data["systems"]]
        raw = _ask_default(self.ask, "Pick issue numbers, comma-separated", "1,2,3")
        for tok in raw.split(","):
            tok = tok.strip()
            if not tok.isdigit() or not (1 <= int(tok) <= len(DQ_MENU_HELP)):
                continue
            kind, blurb = DQ_MENU_HELP[int(tok) - 1]
            system = _ask_default(self.ask, f"  {kind}: which system", sys_keys[0])
            story = _ask_default(
                self.ask, f"  {kind}: the story a stakeholder would tell", blurb)
            severity = _ask_default(self.ask, "  severity (low/medium/high/critical)",
                                    "medium")
            picks.append({"kind": kind, "system": system, "story": story,
                          "severity": severity})
        self.data["dq_picks"] = picks
        self.data["contradictions"] = int(_ask_default(
            self.ask, "How many planted contradictions (0-3)", "2"))
        self.data["scale_rows"] = int(_ask_default(
            self.ask, "Rough event-table row count", "600"))
        self.data["seed"] = int(_ask_default(self.ask, "Random seed", "20260101"))

    SECTIONS = [
        ("scenario", section_scenario),
        ("people", section_people),
        ("products", section_products),
        ("systems", section_systems),
        ("dq", section_dq),
    ]

    # -- driver ---------------------------------------------------------------

    def run(self) -> ScenarioBrief:
        for _name, fn in self.SECTIONS:
            fn(self)
        while True:
            brief, errors = self._validate()
            self.say("\n== Review ==")
            self.say(yaml.safe_dump(self.data, sort_keys=False, allow_unicode=True))
            if errors:
                self.say(f"Problems to fix: {errors}")
            choice = self.ask(
                "Accept, or revise a section? "
                f"[accept / {' / '.join(n for n, _ in self.SECTIONS)}]: ").strip().lower()
            if choice in ("", "accept", "a") and brief is not None:
                return brief
            for name, fn in self.SECTIONS:
                if choice == name:
                    fn(self)
                    break

    def _validate(self) -> tuple[ScenarioBrief | None, str]:
        try:
            payload = dict(self.data)
            payload["people"] = [PersonBrief.model_validate(p) for p in payload["people"]]
            payload["products"] = [ProductBrief.model_validate(p) for p in payload["products"]]
            payload["systems"] = [SystemBrief.model_validate(s) for s in payload["systems"]]
            payload["dq_picks"] = [DQPickBrief.model_validate(d) for d in payload["dq_picks"]]
            return ScenarioBrief.model_validate(payload), ""
        except Exception as exc:  # noqa: BLE001 — shown to the user, loop continues
            return None, str(exc)


def run_wizard(out_path: Path, ask: Ask = input, say: Say = print) -> Path:
    brief = BriefWizard(ask, say).run()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        "# Scenario brief for the synthetics suite. Edit freely and re-run\n"
        "#   dp-agents synth generate --brief <this file> --out <dir>\n"
        + yaml.safe_dump(brief.model_dump(mode="json"), sort_keys=False,
                         allow_unicode=True))
    say(f"Brief written to {out_path}")
    return out_path
