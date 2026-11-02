"""Synthetics suite — generate complete synthetic engagement fixtures.

Turns a small *scenario brief* (collected interactively by the wizard or
written by hand) into a full engagement fixture under
``examples/engagements/<name>/``:

- ``discovery-inputs/`` — transcripts (.vtt), emails (.eml), intake
  questionnaire — every citable quote injected verbatim from the spec's
  quote bank;
- ``source-data/`` — deterministic CSVs with planted, signed data-quality
  issues (see :mod:`.dq_menu`);
- ``expected/`` — the golden requirements catalogue + ADRs the agents'
  output is diffed against (feeds ``dp-eval catalog``).

Pipeline (see :mod:`.workflow`):

    brief ──designer──▶ ScenarioSpec ──┬─ datagen  (deterministic)
           (wizard asks the user;      ├─ narrative (quote bank, verbatim)
            answers are revisable)     ├─ artefacts (golden catalogue, ADRs)
                                       └─ checker   (the gate — must pass)

Everything derives from ONE ScenarioSpec, and the checker proves the
artefacts agree with each other — the invariant that makes generated
fixtures trustworthy as ground truth. It generalises the hand-built
Kingsway retail engagement fixture.
"""

from .schemas import ScenarioBrief, ScenarioSpec  # noqa: F401
