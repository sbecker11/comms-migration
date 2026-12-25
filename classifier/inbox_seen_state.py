"""Persistent "already classified" record for the inbox pass (see
`classifier/run.py`'s `classify_and_act`).

A message that is labeled but not archived stays in the inbox, so every run
used to fetch and re-label it. On `recruiting_funnel` that was about 150
messages an hour; the run used up Gmail's per-minute quota after roughly 96 of
them, the rest were deferred every hour, and the job-tracker step that ran
next found no quota left (2026-12-23 and 2026-12-24: triage processed 0
messages in every hourly cycle).

A message recorded here is skipped without a Gmail call. The record belongs
to one version of the rules: it carries a fingerprint of the rules files, and
a different fingerprint empties it, so a rule change is applied to the whole
inbox once.

One JSON file per account (`rules/.inbox_seen.<account>.json`, gitignored —
same pattern as `spam_sweep_state`): the fingerprint and the message ids,
newest last, capped at `MAX_ENTRIES`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from classifier.rules_engine import DEFAULT_ACTIONS_PATH, DEFAULT_RULES_PATH, DEFAULT_SENDERS_PATH

REPO_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = REPO_ROOT / "rules"
MAX_ENTRIES = 5000


def state_path(account: str) -> Path:
    return STATE_DIR / f".inbox_seen.{account}.json"


def rules_fingerprint(paths: tuple[Path, ...] | None = None) -> str:
    """Hash of the rules files' contents; a missing file counts as empty."""
    digest = hashlib.sha256()
    for path in paths or (DEFAULT_SENDERS_PATH, DEFAULT_RULES_PATH, DEFAULT_ACTIONS_PATH):
        digest.update(path.name.encode("utf-8"))
        try:
            digest.update(path.read_bytes())
        except OSError:
            pass
    return digest.hexdigest()


def load_seen(account: str, fingerprint: str, path: Path | None = None) -> list[str]:
    """Ids classified under this fingerprint; empty when the rules changed."""
    p = path or state_path(account)
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    if not isinstance(data, dict) or data.get("rules_fingerprint") != fingerprint:
        return []
    ids = data.get("ids")
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def save_seen(account: str, fingerprint: str, ids: list[str], path: Path | None = None) -> None:
    p = path or state_path(account)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({"rules_fingerprint": fingerprint, "ids": ids[-MAX_ENTRIES:]}, indent=1),
        encoding="utf-8",
    )
