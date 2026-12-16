#!/usr/bin/env python3
"""CLI: learn sender-domain rules from "+tag" feedback forwards.

Forward a message to shawnbecker.recruiting+<tag>@gmail.com (tags in
rules/feedback_tags.yaml, e.g. +political) to say "this belongs in that
category". This script reads those forwards from the hub, finds each
ORIGINAL sender in the quoted forward, and reports which sender domains
rules.yaml doesn't already file there.

Default is a dry run: report only, nothing in Gmail or rules.yaml changes.
With --apply it (1) adds the NEW domains to the category's existing sender
rule in rules/rules.yaml (text insert, comments preserved, re-validated),
and (2) labels each processed forward Category/<category> and archives it.
Review the git diff, run pytest, then commit — that review is the approval
step. Subject phrases are listed for a human; they are never auto-applied.

Usage:
    python scripts/learn_from_feedback.py                    # dry run, last 30 days
    python scripts/learn_from_feedback.py --newer-than 7 --json
    python scripts/learn_from_feedback.py --apply            # then: git diff rules/rules.yaml && pytest
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from classifier import gmail_client  # noqa: E402
from classifier import feedback_learner as fl  # noqa: E402
from classifier.rules_engine import RulesEngine  # noqa: E402

RULES_PATH = REPO_ROOT / "rules" / "rules.yaml"


def collect_items(service, cfg, *, newer_than_days: int, limit: int) -> list[fl.FeedbackItem]:
    items: list[fl.FeedbackItem] = []
    for tag, category in cfg["tags"].items():
        query = fl.tag_query(cfg["hub_address"], tag, newer_than_days)
        for message_id in gmail_client.list_message_ids(service, query=query, limit=limit):
            raw = gmail_client.fetch_message(service, message_id)
            from_addr, subject = fl.parse_forwarded_original(raw.body_plain or raw.snippet)
            items.append(
                fl.FeedbackItem(
                    message_id=message_id,
                    tag=tag,
                    category=category,
                    original_from=from_addr,
                    original_subject=subject,
                )
            )
    return items


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--account", default="recruiting_funnel", choices=sorted(gmail_client.ACCOUNTS.keys()))
    ap.add_argument("--newer-than", type=int, default=30, metavar="DAYS")
    ap.add_argument("--limit", type=int, default=200, help="Max forwards read per tag")
    ap.add_argument("--apply", action="store_true", help="Write NEW domains to rules.yaml and label the forwards")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--credentials", type=str, default=None)
    ap.add_argument("--token", type=str, default=None)
    args = ap.parse_args(argv)

    cfg = fl.load_config()
    service = gmail_client.get_gmail_service(
        args.account,
        credentials_path=Path(args.credentials) if args.credentials else None,
        token_path=Path(args.token) if args.token else None,
    )
    items = collect_items(service, cfg, newer_than_days=args.newer_than, limit=args.limit)
    proposal = fl.build_proposal(items, RulesEngine(), cfg)

    if args.json:
        print(json.dumps(
            {
                "domains": [asdict(d) for d in proposal.domains],
                "phrases": proposal.phrases,
                "unparsed": [asdict(u) for u in proposal.unparsed],
            },
            indent=2,
        ))
    else:
        print(fl.format_report(proposal))

    if not args.apply:
        if any(d.status == "new" for d in proposal.domains):
            print("\nDry run — rerun with --apply to add the NEW domains.", file=sys.stderr)
        return 0

    text = RULES_PATH.read_text()
    changed = []
    for tag, category in cfg["tags"].items():
        new = proposal.new_domains(category)
        if new:
            text = fl.apply_domain_rules(text, category, new, source_tag=tag)
            changed.extend(new)
    if changed:
        RULES_PATH.write_text(text)
        print(f"\nAdded {len(changed)} domain(s) to rules/rules.yaml: {', '.join(changed)}", file=sys.stderr)
        print("Next: git diff rules/rules.yaml && python -m pytest -q, then commit.", file=sys.stderr)

    label_ids: dict[str, str] = {}
    for item in items:
        if item.category not in label_ids:
            label_ids[item.category] = gmail_client.get_or_create_label(service, f"Category/{item.category}")
        gmail_client.label_and_archive(service, item.message_id, label_ids[item.category])
    print(f"Labeled and archived {len(items)} feedback forward(s).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
