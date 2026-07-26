"""Conversation tracing: attribution, capture, and compilation.

Three things must hold for the website's conversation view to be truthful:

1. **Off by default.** No ``CLAUDE_TRACE_DIR`` → no file, no overhead, and
   crucially no behaviour change in any existing run.
2. **Attribution is real.** A turn is labelled with the agent and stage the
   *workflow declared*, not a guess from the prompt text. Nested scopes merge
   (workflow names the stage, agent names itself).
3. **Compilation is lossless where it matters.** ``web/transcript.py`` must
   carry agent / stage / artifact / tokens / errors through to the render
   contract, and must clip huge payloads honestly rather than silently.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from data_platform_agents.core.backends.trace import trace_call
from data_platform_agents.core.trace_context import current_step, trace_step

REPO = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("dp_transcript", REPO / "web" / "transcript.py")
transcript = importlib.util.module_from_spec(_spec)
sys.modules["dp_transcript"] = transcript
_spec.loader.exec_module(transcript)


MESSAGES = [
    {"role": "system", "content": "You are the Discovery Extractor.\nRules follow."},
    {"role": "user", "content": "Here is the kickoff transcript."},
]
RESPONSE = {
    "content": '{"items": [{"id": "US-001"}]}',
    "tool_calls": None,
    "usage": {"prompt_tokens": 900, "completion_tokens": 120, "total_tokens": 1020},
}


def _emit(**overrides):
    kwargs = dict(provider="azure_openai", model="gpt-4o", messages=MESSAGES,
                  response=RESPONSE, duration_ms=1400)
    kwargs.update(overrides)
    trace_call(**kwargs)


# --------------------------------------------------------------------- context

class TestTraceContext:
    def test_empty_by_default(self):
        step = current_step()
        assert (step.run, step.agent, step.stage, step.artifact) == (None, None, None, None)

    def test_nested_scopes_merge_not_replace(self):
        with trace_step(run="r1", stage="extract", artifact="kickoff.vtt"):
            with trace_step(agent="DiscoveryExtractor"):
                step = current_step()
                # the inner scope named only the agent; the rest is inherited
                assert step.agent == "DiscoveryExtractor"
                assert step.stage == "extract"
                assert step.artifact == "kickoff.vtt"
                assert step.run == "r1"

    def test_inner_scope_can_override(self):
        with trace_step(stage="extract"):
            with trace_step(stage="gap-analyse"):
                assert current_step().stage == "gap-analyse"
            assert current_step().stage == "extract"

    def test_scope_is_restored_on_exception(self):
        with pytest.raises(RuntimeError):
            with trace_step(agent="A"):
                raise RuntimeError("boom")
        assert current_step().agent is None

    def test_run_id_falls_back_to_env(self, monkeypatch):
        monkeypatch.setenv("DP_RUN_ID", "run-from-env")
        assert current_step().run == "run-from-env"
        with trace_step(run="explicit"):
            assert current_step().run == "explicit"

    def test_concurrent_tasks_do_not_leak(self):
        """Two artifacts processed concurrently must not swap attribution."""
        seen: dict[str, str] = {}

        async def worker(name: str, delay: float):
            with trace_step(agent=name, artifact=f"{name}.vtt"):
                await asyncio.sleep(delay)
                seen[name] = f"{current_step().agent}/{current_step().artifact}"

        async def main():
            await asyncio.gather(worker("A", 0.02), worker("B", 0.001))

        asyncio.run(main())
        assert seen == {"A": "A/A.vtt", "B": "B/B.vtt"}


# ---------------------------------------------------------------------- capture

class TestTraceCapture:
    def test_off_by_default_writes_nothing(self, tmp_path, monkeypatch):
        monkeypatch.delenv("CLAUDE_TRACE_DIR", raising=False)
        _emit()
        assert list(tmp_path.iterdir()) == []

    def test_records_declared_attribution(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CLAUDE_TRACE_DIR", str(tmp_path))
        with trace_step(run="r1", stage="extract", artifact="kickoff.vtt"):
            with trace_step(agent="DiscoveryExtractor"):
                _emit()
        entry = json.loads(next(tmp_path.glob("trace-*.jsonl")).read_text().strip())
        assert entry["agent"] == "DiscoveryExtractor"
        assert entry["stage"] == "extract"
        assert entry["artifact"] == "kickoff.vtt"
        assert entry["run"] == "r1"
        assert entry["duration_ms"] == 1400
        assert entry["messages"] == MESSAGES

    def test_prompt_hint_is_kept_as_a_cross_check(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CLAUDE_TRACE_DIR", str(tmp_path))
        _emit()
        entry = json.loads(next(tmp_path.glob("trace-*.jsonl")).read_text().strip())
        assert entry["agent"] is None                     # nothing declared
        assert "Discovery Extractor" in entry["agent_hint"]

    def test_failures_are_traced_too(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CLAUDE_TRACE_DIR", str(tmp_path))
        _emit(response=None, error="RateLimitError: 429")
        entry = json.loads(next(tmp_path.glob("trace-*.jsonl")).read_text().strip())
        assert entry["error"] == "RateLimitError: 429"
        assert entry["response"] is None

    def test_tracing_never_breaks_the_call(self, tmp_path, monkeypatch):
        """An unwritable trace dir must be swallowed — the LLM call is the
        product; the trace is an observation of it."""
        monkeypatch.setenv("CLAUDE_TRACE_DIR", str(tmp_path / "f" / "sub"))
        (tmp_path / "f").write_text("i am a file, not a directory")
        _emit()  # must not raise

    def test_sequence_orders_calls_inside_one_millisecond(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CLAUDE_TRACE_DIR", str(tmp_path))
        _emit()
        _emit()
        seqs = [json.loads(x)["seq"]
                for x in next(tmp_path.glob("trace-*.jsonl")).read_text().splitlines()]
        assert seqs[1] > seqs[0]


# ------------------------------------------------------------------ compilation

def _write_trace(tmp_path: Path, entries: list[dict]) -> Path:
    d = tmp_path / "trace"
    d.mkdir()
    (d / "trace-1.jsonl").write_text("\n".join(json.dumps(e) for e in entries))
    return d


def _entry(seq: int, agent: str, stage: str, **kw) -> dict:
    e = {"seq": seq, "pid": 1, "ts": 1_760_000_000 + seq, "duration_ms": 1000,
         "provider": "azure_openai", "model": "gpt-4o", "run": "r1", "stage": stage,
         "agent": agent, "artifact": "kickoff.vtt", "agent_hint": "", "tools": [],
         "messages": MESSAGES, "response": RESPONSE, "error": None}
    e.update(kw)
    return e


class TestCompile:
    def test_turns_carry_attribution_and_cost(self, tmp_path):
        d = _write_trace(tmp_path, [_entry(1, "DiscoveryExtractor", "extract")])
        convo = transcript.compile_conversation(d, run_id="r1", engagement="kingsway")
        turn = convo["turns"][0]
        assert turn["agent"]["name"] == "DiscoveryExtractor"
        assert turn["agent"]["icon"] == "search"        # from the style registry
        assert turn["stage_label"] == "Extract"
        assert turn["artifact"] == "kickoff.vtt"
        assert turn["tokens"] == {"in": 900, "out": 120, "total": 1020}
        assert convo["meta"]["tokens_total"] == 1020
        assert convo["meta"]["models"] == ["gpt-4o"]

    def test_stage_rail_follows_workflow_order_not_alphabet(self, tmp_path):
        d = _write_trace(tmp_path, [
            _entry(1, "DiscoveryExtractor", "extract"),
            _entry(2, "DiscoveryContradictionFinder", "contradiction-find"),
            _entry(3, "DiscoveryCatalogMaintainer", "catalog-maintain"),
            _entry(4, "DiscoveryExtractor", "extract"),
        ])
        convo = transcript.compile_conversation(d, run_id="r1")
        assert [s["key"] for s in convo["stages"]] == [
            "extract", "contradiction-find", "catalog-maintain"]
        assert convo["stages"][0]["turns"] == 2          # revisited, not duplicated

    def test_roster_counts_each_agent_once(self, tmp_path):
        d = _write_trace(tmp_path, [
            _entry(1, "DiscoveryExtractor", "extract"),
            _entry(2, "DiscoveryExtractor", "extract"),
            _entry(3, "DiscoveryGapAnalyst", "gap-analyse"),
        ])
        roster = transcript.compile_conversation(d, run_id="r1")["agent_roster"]
        assert [(a["name"], a["turns"]) for a in roster] == [
            ("DiscoveryExtractor", 2), ("DiscoveryGapAnalyst", 1)]

    def test_reply_is_split_into_brief_ask_and_say(self, tmp_path):
        d = _write_trace(tmp_path, [_entry(1, "DiscoveryExtractor", "extract")])
        turn = transcript.compile_conversation(d, run_id="r1")["turns"][0]
        assert turn["brief"]["text"].startswith("You are the Discovery Extractor.")
        assert turn["ask"]["text"] == "Here is the kickoff transcript."
        assert turn["say"]["text"].startswith("{\n")     # JSON pretty-printed

    def test_huge_payloads_are_clipped_honestly(self, tmp_path):
        big = "x" * (transcript.MAX_CHARS + 5_000)
        d = _write_trace(tmp_path, [_entry(
            1, "DiscoveryExtractor", "extract",
            messages=[{"role": "system", "content": "You are the Discovery Extractor."},
                      {"role": "user", "content": big}])])
        ask = transcript.compile_conversation(d, run_id="r1")["turns"][0]["ask"]
        assert ask["truncated"] is True
        assert ask["chars"] == len(big)                  # the true size is reported
        assert len(ask["text"]) == transcript.MAX_CHARS

    def test_unattributed_call_falls_back_to_the_prompt_hint(self, tmp_path):
        d = _write_trace(tmp_path, [_entry(
            1, None, "", agent_hint="You are the SourceProfiler.")])
        turn = transcript.compile_conversation(d, run_id="r1")["turns"][0]
        assert turn["agent"]["name"] == "SourceProfiler"

    def test_unknown_agent_still_renders(self, tmp_path):
        d = _write_trace(tmp_path, [_entry(1, "BrandNewAgent", "extract")])
        a = transcript.compile_conversation(d, run_id="r1")["turns"][0]["agent"]
        assert a["name"] == "BrandNewAgent"
        assert a["accent"].startswith("#")               # deterministic fallback colour
        assert a["initials"] == "BNA"[:2]

    def test_errors_are_surfaced_in_meta(self, tmp_path):
        d = _write_trace(tmp_path, [
            _entry(1, "DiscoveryExtractor", "extract"),
            _entry(2, "DiscoveryExtractor", "extract", response=None,
                   error="RateLimitError: 429"),
        ])
        convo = transcript.compile_conversation(d, run_id="r1")
        assert convo["meta"]["errors"] == 1
        assert convo["stages"][0]["failed"] == 1

    def test_tool_calls_are_extracted_and_pretty(self, tmp_path):
        resp = dict(RESPONSE, tool_calls=[
            {"id": "1", "function": {"name": "write_catalog",
                                     "arguments": '{"path":"catalog.yaml"}'}}])
        d = _write_trace(tmp_path, [_entry(1, "ADOIntegrator", "open-pr", response=resp)])
        turn = transcript.compile_conversation(d, run_id="r1")["turns"][0]
        assert turn["tool_calls"][0]["name"] == "write_catalog"
        assert '"path": "catalog.yaml"' in turn["tool_calls"][0]["arguments"]

    def test_multi_process_traces_merge_in_time_order(self, tmp_path):
        d = tmp_path / "trace"
        d.mkdir()
        (d / "trace-1.jsonl").write_text(json.dumps(_entry(1, "Modeller", "refine-types")))
        (d / "trace-2.jsonl").write_text(
            json.dumps(dict(_entry(1, "SourceProfiler", "narrate-findings"), ts=1_760_000_000)))
        convo = transcript.compile_conversation(d, run_id="r1")
        assert [t["agent"]["name"] for t in convo["turns"]] == ["SourceProfiler", "Modeller"]

    def test_half_written_line_is_skipped_not_fatal(self, tmp_path):
        d = tmp_path / "trace"
        d.mkdir()
        (d / "trace-1.jsonl").write_text(
            json.dumps(_entry(1, "Modeller", "refine-types")) + "\n{\"seq\": 2, \"ag")
        assert len(transcript.compile_conversation(d, run_id="r1")["turns"]) == 1

    def test_empty_trace_dir_is_an_explicit_failure(self, tmp_path):
        d = tmp_path / "trace"
        d.mkdir()
        with pytest.raises(SystemExit):
            transcript.compile_conversation(d, run_id="r1")
