"""Tests for Markdown pipe-table parse + emit."""

from __future__ import annotations

import pytest

from data_platform_agents.discovery.repo import tables


SIMPLE = """\
| Col A | Col B |
|-------|-------|
| a1    | b1    |
| a2    | b2    |
"""


class TestParse:
    def test_simple(self):
        rows = tables.parse(SIMPLE)
        assert rows == [
            {"Col A": "a1", "Col B": "b1"},
            {"Col A": "a2", "Col B": "b2"},
        ]

    def test_no_data_rows(self):
        rows = tables.parse("| H |\n|---|\n")
        assert rows == []

    def test_strips_cell_whitespace(self):
        rows = tables.parse("| A | B |\n|---|---|\n|   x   |   y   |\n")
        assert rows == [{"A": "x", "B": "y"}]

    def test_no_table_raises(self):
        with pytest.raises(tables.TableError):
            tables.parse("just some prose\n")

    def test_no_separator_row_raises(self):
        with pytest.raises(tables.TableError):
            tables.parse("| A | B |\n| x | y |\n")  # no separator between them

    def test_duplicate_headers_raises(self):
        with pytest.raises(tables.TableError, match="Duplicate column headers"):
            tables.parse("| A | A |\n|---|---|\n| x | y |\n")

    def test_row_with_wrong_cell_count_raises(self):
        with pytest.raises(tables.TableError, match="Row has"):
            tables.parse("| A | B |\n|---|---|\n| x |\n")

    def test_ignores_lines_before_and_after_table(self):
        text = "## Section title\n\nIntro prose\n\n" + SIMPLE + "\nNotes after\n"
        rows = tables.parse(text)
        assert len(rows) == 2

    def test_alignment_hints_in_separator(self):
        text = "| A | B |\n|:---|---:|\n| x | y |\n"
        rows = tables.parse(text)
        assert rows == [{"A": "x", "B": "y"}]


class TestEmit:
    def test_simple(self):
        out = tables.emit(
            ["A", "B"],
            [{"A": "x", "B": "y"}, {"A": "xx", "B": "yyy"}],
        )
        # Columns line up
        assert "| A  | B   |" in out
        assert "| x  | y   |" in out
        assert "| xx | yyy |" in out
        assert "|----|-----|" in out

    def test_missing_key_in_row(self):
        out = tables.emit(["A", "B"], [{"A": "x"}])
        # B should be empty
        assert "| x | " in out or "| x |  |" in out  # rendered as empty cell

    def test_empty_rows_only_emits_header(self):
        out = tables.emit(["A", "B"], [])
        lines = out.strip().splitlines()
        assert len(lines) == 2  # header + separator
        assert lines[0].startswith("| A ")
        assert "---" in lines[1]

    def test_no_headers_raises(self):
        with pytest.raises(tables.TableError):
            tables.emit([], [])


class TestFindTableBlock:
    def test_finds_block(self):
        text = "intro\n\n" + SIMPLE + "\nafter\n"
        result = tables.find_table_block(text)
        assert result is not None
        start, end = result
        lines = text.splitlines()
        assert lines[start].startswith("| Col A")
        # end is exclusive: lines[end-1] is the last data row, lines[end] is the
        # blank line that comes after.
        assert lines[end - 1].startswith("| a2")

    def test_no_table_returns_none(self):
        assert tables.find_table_block("just prose\n") is None


class TestRoundTrip:
    def test_parse_emit_parse_stable(self):
        rows = tables.parse(SIMPLE)
        out = tables.emit(["Col A", "Col B"], rows)
        rows2 = tables.parse(out)
        assert rows == rows2

    def test_emit_then_parse_recovers_data(self):
        original = [
            {"H1": "a", "H2": "1"},
            {"H1": "b", "H2": "22"},
            {"H1": "ccc", "H2": "333"},
        ]
        text = tables.emit(["H1", "H2"], original)
        recovered = tables.parse(text)
        assert recovered == original
