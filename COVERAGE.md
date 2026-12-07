# Coverage policy (comms-migration)

**Every Python source file must have at least 85% of its lines covered by
tests.** This is a hard gate, checked per file, so one untested file cannot
hide behind a healthy total. Branch coverage is measured and reported but
not gated per file.

## Measured source

All four folders that hold Python are measured (the `source` list in
`.coveragerc`):

| Folder | What it is |
|---|---|
| `classifier/` | Categorization and action layer |
| `contacts/` | Contacts store, senders export, macOS Contacts extraction |
| `contacts_app/` | Contacts editor web app |
| `scripts/` | Command-line entry points |

Because the folders are listed as `source`, a file that no test imports is
reported at 0% rather than left out. Until 2026-12-06 only `classifier/`
was measured; `contacts/`, `contacts_app/` and `scripts/` had no tests.

## Gates

| Gate | Floor | Enforced by |
|---|---|---|
| Per file, lines | **85%** | `scripts/check_per_file_coverage.py --fail-under 85` |
| Combined total, lines + branches | 80% | `.coveragerc` `[report] fail_under = 80`, applied by `pytest-cov` whenever `--cov` runs |

Both run in `scripts/coverage.sh` and in `.github/workflows/tests.yml`, and
either one failing fails the run. The per-file check also fails if the
overall line total is below its floor.

A new source file therefore needs tests in the same change, or the build
fails.

## How to run

```bash
./scripts/coverage.sh          # tests + term/JSON report + per-file gate at 85%
./scripts/check_per_file_coverage.py                   # report-only against coverage.json
./scripts/check_per_file_coverage.py --fail-under 85   # the gate on its own
```

`coverage.sh` lists files below 90% as a prompt to improve them
(`--threshold 90`); only files below 85% fail it.

## How the tests stay off real data

- `contacts/`: every test writes a made-up `Contacts.yaml` under pytest's
  `tmp_path`. `osascript` is never run; `subprocess.run` is faked.
- `contacts_app/`: driven through FastAPI's test client against a temporary
  file.
- `scripts/`: `main()` is called with explicit temporary paths. For the
  scripts that act on Gmail, `tests/test_scripts_gmail.py` replaces the
  `gmail_client` functions with a fake, and an autouse fixture makes any
  attempt to open a real connection fail the test.
- Names, addresses, phone numbers and subjects in tests are invented. Do not
  paste real contacts or message text into a test (see `AGENTS.md`).

## Exclusions

| Pattern | Why |
|---|---|
| `*/__main__.py` | Entry wrappers (`omit` in `.coveragerc`) |
| `if __name__ == "__main__":` blocks | One-line entry guards (`exclude_lines`); `main()` itself is tested |
| `# pragma: no cover` | Only for code that cannot run under test — every use is listed below |

Every `# pragma: no cover` in the measured source:

| Location | Why it cannot run under test |
|---|---|
| `classifier/gmail_client.py` — `except ImportError` in `_require_google_libs` | Only reached when the Google client libraries are not installed |
| `classifier/rules_v2_engine.py` — five trailing `raise ValueError(...)` lines for an unknown field or comparator | The schema check rejects those rules before the engine evaluates them |

Do **not** omit a file or add a pragma to get under the floor — cover the
code with fakes or unit tests. If you add a pragma, add it to the table
above with the reason.

## Color thresholds in the report

- Green ≥90%
- Yellow ≥70%
- Red &lt;70%
