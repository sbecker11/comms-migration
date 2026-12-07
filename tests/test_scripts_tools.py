"""Scripts that only read or write local files: rule validation, dead-rule
report, the per-file coverage check, and the GitHub error list.

Inputs are made-up files under tmp_path. Nothing here talks to Gmail.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from classifier import github_errors as stored_errors
from classifier import rule_telemetry
from classifier.rule_telemetry import RuleStats
from scripts import check_dead_rules, check_per_file_coverage, github_errors, validate_rules

RULES_YAML = """
rules:
  - description: "Newsletters by subject"
    active: true
    combinator: any
    expressions:
      - field: subject
        comparator: contains
        value: "weekly digest"
    action:
      add_label: news
  - description: "Never matches"
    active: true
    combinator: any
    expressions:
      - field: subject
        comparator: contains
        value: "zzz-no-such-subject"
    action:
      add_label: news
  - description: "Switched off"
    active: false
    combinator: any
    expressions:
      - field: subject
        comparator: contains
        value: "old campaign"
    action:
      add_label: news
"""


# --- validate_rules -----------------------------------------------------------


def test_validate_rules_accepts_the_committed_rules_file(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["validate_rules.py"])

    assert validate_rules.main() == 0
    assert capsys.readouterr().out == f"OK: {validate_rules.DEFAULT_RULES_PATH} is schema-valid.\n"


def test_validate_rules_accepts_a_valid_draft(tmp_path: Path, monkeypatch, capsys):
    draft = tmp_path / "draft.yaml"
    draft.write_text(RULES_YAML, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["validate_rules.py", str(draft)])

    assert validate_rules.main() == 0
    assert capsys.readouterr().out == f"OK: {draft} is schema-valid.\n"


def test_validate_rules_lists_each_problem_and_fails(tmp_path: Path, monkeypatch, capsys):
    draft = tmp_path / "draft.yaml"
    draft.write_text(RULES_YAML.replace("add_label: news", "add_label: no_such_category", 1), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["validate_rules.py", str(draft)])

    assert validate_rules.main() == 1

    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"INVALID: {draft}"
    assert len(out) >= 2
    assert all(line.startswith("  - ") for line in out[1:])
    assert any("no_such_category" in line for line in out[1:])


# --- check_dead_rules ---------------------------------------------------------


def _rules_and_stats(tmp_path: Path, stats: dict[str, RuleStats] | None) -> list[str]:
    rules = tmp_path / "rules.yaml"
    rules.write_text(RULES_YAML, encoding="utf-8")
    stats_path = tmp_path / "stats.json"
    if stats is not None:
        rule_telemetry.save_stats(stats, stats_path)
    return ["--rules", str(rules), "--stats", str(stats_path)]


def test_check_dead_rules_without_telemetry_says_to_run_the_classifier(tmp_path: Path, capsys):
    argv = _rules_and_stats(tmp_path, None)

    assert check_dead_rules.main(argv) == 0
    assert "No telemetry recorded yet" in capsys.readouterr().out


def test_check_dead_rules_reports_a_rule_that_never_matched(tmp_path: Path, capsys):
    argv = _rules_and_stats(
        tmp_path,
        {
            "Newsletters by subject": RuleStats(messages_observed=50, match_count=7, first_seen="2026-01-01"),
            "Never matches": RuleStats(messages_observed=50, match_count=0, first_seen="2026-01-01"),
            # Inactive rules are not reported even with no matches.
            "Switched off": RuleStats(messages_observed=50, match_count=0, first_seen="2026-01-01"),
        },
    )

    assert check_dead_rules.main([*argv, "--min-messages", "50"]) == 1

    out = capsys.readouterr().out.splitlines()
    assert out[0] == "=== 1 POSSIBLY DEAD RULE(S) ==="
    assert len(out) == 2
    assert out[1].startswith("  - rule 'Never matches': evaluated against 50 real message(s)")


def test_check_dead_rules_waits_for_enough_messages(tmp_path: Path, capsys):
    argv = _rules_and_stats(
        tmp_path,
        {"Never matches": RuleStats(messages_observed=50, match_count=0, first_seen="2026-01-01")},
    )

    # Default threshold is far above 50 observed messages, so nothing is reported yet.
    assert check_dead_rules.main(argv) == 0
    assert capsys.readouterr().out == (
        "No likely-dead rules found (1/2 active rules have telemetry; "
        f"threshold: {rule_telemetry.MIN_MESSAGES_OBSERVED} observed messages).\n"
    )


# --- check_per_file_coverage ----------------------------------------------------


def _coverage_json(tmp_path: Path, files: dict[str, tuple[int, int]]) -> Path:
    """files maps name -> (covered lines, statements)."""
    total = sum(n for _, n in files.values())
    covered = sum(c for c, _ in files.values())
    path = tmp_path / "coverage.json"
    path.write_text(
        json.dumps(
            {
                "totals": {"num_statements": total, "missing_lines": total - covered},
                "files": {
                    name: {"summary": {"num_statements": n, "covered_lines": c}} for name, (c, n) in files.items()
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def _plain(text: str) -> str:
    for code in (check_per_file_coverage.GREEN, check_per_file_coverage.YELLOW,
                 check_per_file_coverage.RED, check_per_file_coverage.RESET):
        text = text.replace(code, "")
    return text


def test_per_file_coverage_needs_a_report(tmp_path: Path, capsys):
    missing = tmp_path / "coverage.json"

    assert check_per_file_coverage.main(["--coverage-json", str(missing)]) == 1
    assert f"No coverage JSON at {missing}" in capsys.readouterr().err


def test_per_file_coverage_report_only_lists_files_below_the_target_worst_first(tmp_path: Path, capsys):
    path = _coverage_json(tmp_path, {"pkg/good.py": (95, 100), "pkg/mid.py": (80, 100), "pkg/bad.py": (10, 100)})

    assert check_per_file_coverage.main(["--coverage-json", str(path)]) == 0

    out = _plain(capsys.readouterr().out).splitlines()
    assert out[1] == "  Overall:  61.7%  (185/300 statements)"
    assert out[2] == "  Target:  90%  |  files below: 2/3"
    assert out[4:] == ["   10.0%  10/100  pkg/bad.py", "   80.0%  80/100  pkg/mid.py"]


def test_per_file_coverage_colors_follow_the_thresholds(tmp_path: Path, capsys):
    path = _coverage_json(tmp_path, {"pkg/mid.py": (80, 100), "pkg/bad.py": (10, 100)})

    check_per_file_coverage.main(["--coverage-json", str(path)])

    out = capsys.readouterr().out
    assert f"{check_per_file_coverage.RED} 10.0%" in out
    assert f"{check_per_file_coverage.YELLOW} 80.0%" in out
    assert check_per_file_coverage._color(90.0) == check_per_file_coverage.GREEN


def test_per_file_coverage_says_when_every_file_meets_the_target(tmp_path: Path, capsys):
    # A file with no statements counts as fully covered.
    path = _coverage_json(tmp_path, {"pkg/good.py": (95, 100), "pkg/__init__.py": (0, 0)})

    assert check_per_file_coverage.main(["--coverage-json", str(path), "--threshold", "85"]) == 0
    assert "All measured files meet the target." in capsys.readouterr().out


def test_per_file_coverage_gate_fails_on_one_weak_file_even_when_the_total_passes(tmp_path: Path, capsys):
    path = _coverage_json(tmp_path, {"pkg/big.py": (990, 1000), "pkg/weak.py": (8, 10)})

    assert check_per_file_coverage.main(["--coverage-json", str(path), "--fail-under", "85"]) == 1

    captured = capsys.readouterr()
    assert "FAIL: overall or 1 file(s) below fail-under=85%" in _plain(captured.err)
    assert "PASS" not in captured.out


def test_per_file_coverage_gate_passes_at_exactly_the_floor(tmp_path: Path, capsys):
    path = _coverage_json(tmp_path, {"pkg/a.py": (85, 100), "pkg/b.py": (100, 100)})

    assert check_per_file_coverage.main(["--coverage-json", str(path), "--fail-under", "85"]) == 0
    assert "PASS: overall and all files ≥ 85%" in capsys.readouterr().out


def test_per_file_coverage_with_no_statements_at_all(tmp_path: Path, capsys):
    path = _coverage_json(tmp_path, {})

    assert check_per_file_coverage.main(["--coverage-json", str(path), "--fail-under", "85"]) == 1
    assert "Overall:   0.0%  (0/0 statements)" in _plain(capsys.readouterr().out)


# --- github_errors ------------------------------------------------------------


@pytest.fixture
def errors_root(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "github-errors"
    monkeypatch.setattr(stored_errors, "DEFAULT_ROOT", root)
    return root


def _store(root: Path, message_id: str, subject: str, received_at: str = "2026-01-02T03:04:05+00:00") -> None:
    stored_errors.record_github_error(
        message_id=message_id,
        from_address="notifications@example.test",
        to_address="errors@example.test",
        subject=subject,
        body="The run failed.",
        received_at=received_at,
        root=root,
    )


def test_github_errors_with_nothing_open(errors_root: Path, capsys):
    assert github_errors.main([]) == 0
    assert capsys.readouterr().out == "No open GitHub errors.\n"


def test_github_errors_lists_open_failures(errors_root: Path, capsys):
    _store(errors_root, "m1", "[example-org/example-repo] Run failed: verify - main (9abc123)")
    _store(errors_root, "m2", "Something we could not parse", received_at="")

    assert github_errors.main([]) == 0

    out = capsys.readouterr().out.splitlines()
    assert out[0] == "Open GitHub errors: 2"
    assert "  (repo not parsed) — (workflow not parsed)" in out
    assert "  example-org/example-repo — verify [main]" in out
    assert "    2026-01-02T03:04:05+00:00  [example-org/example-repo] Run failed: verify - main (9abc123)" in out
    assert "    message m1" in out and "    message m2" in out


def test_github_errors_fixed_moves_the_failure_and_records_the_note(errors_root: Path, capsys):
    _store(errors_root, "m1", "[example-org/example-repo] Run failed: verify - main (9abc123)")
    _store(errors_root, "m2", "[example-org/other-repo] Run failed: verify - main (1def456)")

    rc = github_errors.main(
        ["fixed", "--repo", "example-org/example-repo", "--workflow", "verify", "--note", "pinned the action"]
    )

    assert rc == 0
    fixed_path = errors_root / "fixed" / "m1.json"
    assert capsys.readouterr().out.splitlines() == ["Marked 1 error(s) fixed.", f"  {fixed_path}"]
    record = json.loads(fixed_path.read_text(encoding="utf-8"))
    assert record["status"] == "fixed" and record["note"] == "pinned the action"
    assert [row["message_id"] for row in stored_errors.list_open(errors_root)] == ["m2"]


def test_github_errors_fixed_with_no_match_fails(errors_root: Path, capsys):
    _store(errors_root, "m1", "[example-org/example-repo] Run failed: verify - main (9abc123)")

    rc = github_errors.main(["fixed", "--repo", "example-org/example-repo", "--workflow", "deploy", "--note", "n/a"])

    assert rc == 1
    assert capsys.readouterr().out == "No open error for example-org/example-repo workflow deploy\n"
    assert len(stored_errors.list_open(errors_root)) == 1

    assert github_errors.main(["fixed", "--repo", "example-org/none", "--note", "n/a"]) == 1
    assert capsys.readouterr().out == "No open error for example-org/none\n"


def test_github_errors_fixed_requires_a_note(errors_root: Path):
    with pytest.raises(SystemExit) as err:
        github_errors.main(["fixed", "--repo", "example-org/example-repo"])
    assert err.value.code == 2
