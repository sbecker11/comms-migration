"""Turn "+tag" feedback forwards into proposed rules/rules.yaml changes.

Shawn forwards a message to `<hub>+<tag>@gmail.com` to say "this belongs in
Category/<category>". On a forward, the visible sender is Shawn himself, so
everything useful is in the quoted original: this module parses the
innermost forwarded header block, buckets the original senders by
registrable domain, checks each against the CURRENT rules engine, and
returns a proposal. `apply_domain_rules` then inserts the accepted domains
into the category's existing sender rule in rules.yaml as text, so comments
and ordering are preserved, and re-validates the result before returning.

Pure functions only (no Gmail calls) so it is fully unit-testable; the CLI
in scripts/learn_from_feedback.py does the I/O.
"""

from __future__ import annotations

import re
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Iterable

import yaml

from classifier import rules_v2_engine

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "rules" / "feedback_tags.yaml"

# Apple Mail ("Begin forwarded message:") and Gmail ("---------- Forwarded
# message ---------") both emit a header block of `From:` / `Subject:` lines.
_FORWARD_MARKER = re.compile(
    r"^\s*(?:>\s*)*(?:Begin forwarded message:|-{5,}\s*Forwarded message\s*-{5,})\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_HEADER_LINE = re.compile(r"^\s*(?:>\s*)*(From|Subject):\s*(.+?)\s*$", re.IGNORECASE)

# Two-label public suffixes common enough to matter for sender domains.
_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "edu"}

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "have", "i", "in", "is", "it", "me", "my", "of", "on", "or", "our",
    "re", "fwd", "fw", "so", "that", "the", "this", "to", "we", "will",
    "with", "you", "your",
}


@dataclass
class FeedbackItem:
    message_id: str
    tag: str
    category: str
    original_from: str  # bare address, "" if no forward block was found
    original_subject: str


@dataclass
class DomainProposal:
    category: str
    domain: str
    count: int
    current_category: str | None
    status: str  # new | already_covered | conflict | freemail | below_threshold
    examples: list[str] = field(default_factory=list)


@dataclass
class Proposal:
    domains: list[DomainProposal]
    phrases: dict[str, list[tuple[str, int]]]  # category -> [(phrase, count)]
    unparsed: list[FeedbackItem]

    def new_domains(self, category: str) -> list[str]:
        return [d.domain for d in self.domains if d.category == category and d.status == "new"]


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    with path.open() as fh:
        cfg = yaml.safe_load(fh) or {}
    cfg.setdefault("tags", {})
    cfg.setdefault("min_domain_count", 1)
    cfg.setdefault("min_phrase_count", 3)
    cfg.setdefault("protected_categories", [])
    cfg.setdefault("freemail_domains", [])
    return cfg


def tag_query(hub_address: str, tag: str, newer_than_days: int) -> str:
    local, _, domain = hub_address.partition("@")
    return f'deliveredto:"{local}+{tag}@{domain}" newer_than:{newer_than_days}d'


def parse_forwarded_original(body: str) -> tuple[str, str]:
    """Return (bare from address, subject) of the INNERMOST forwarded message.

    Nested forwards (Obra -> scbboston -> hub) produce several header
    blocks; the last one is the real original. Returns ("", "") when the
    body holds no forward marker.
    """
    markers = list(_FORWARD_MARKER.finditer(body or ""))
    if not markers:
        return "", ""
    block = body[markers[-1].end():]
    from_addr = subject = ""
    for line in block.splitlines()[:15]:
        m = _HEADER_LINE.match(line)
        if not m:
            continue
        key, value = m.group(1).lower(), m.group(2)
        if key == "from" and not from_addr:
            from_addr = parseaddr(value)[1].lower()
        elif key == "subject" and not subject:
            subject = value
        if from_addr and subject:
            break
    return from_addr, subject


def registrable_domain(address: str) -> str:
    domain = address.rpartition("@")[2].lower().strip(".")
    labels = domain.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) >= 2 else domain


def subject_phrases(subject: str) -> set[str]:
    words = [w for w in re.findall(r"[a-z0-9$']+", subject.lower())]
    phrases: set[str] = set()
    for n in (2, 3):
        for i in range(len(words) - n + 1):
            gram = words[i : i + n]
            if gram[0] in _STOPWORDS or all(w in _STOPWORDS for w in gram):
                continue
            phrases.add(" ".join(gram))
    return phrases


def build_proposal(items: Iterable[FeedbackItem], engine: Any, cfg: dict[str, Any]) -> Proposal:
    """`engine` only needs `.classify(from_address, subject=...)` -> obj with `.category` or None."""
    protected = set(cfg["protected_categories"])
    freemail = {d.lower() for d in cfg["freemail_domains"]}
    min_domain = int(cfg["min_domain_count"])
    min_phrase = int(cfg["min_phrase_count"])

    by_domain: dict[tuple[str, str], list[FeedbackItem]] = defaultdict(list)
    phrase_counts: dict[str, Counter] = defaultdict(Counter)
    unparsed: list[FeedbackItem] = []

    for item in items:
        if not item.original_from:
            unparsed.append(item)
            continue
        by_domain[(item.category, registrable_domain(item.original_from))].append(item)
        phrase_counts[item.category].update(subject_phrases(item.original_subject))

    domains: list[DomainProposal] = []
    for (category, domain), group in sorted(by_domain.items()):
        sample = group[0]
        match = engine.classify(sample.original_from, subject=sample.original_subject)
        current = match.category if match else None
        if domain in freemail:
            status = "freemail"
        elif current == category:
            status = "already_covered"
        elif current in protected:
            status = "conflict"
        elif len(group) < min_domain:
            status = "below_threshold"
        else:
            status = "new"
        domains.append(
            DomainProposal(
                category=category,
                domain=domain,
                count=len(group),
                current_category=current,
                status=status,
                examples=[f"{g.original_from} | {g.original_subject[:70]}" for g in group[:3]],
            )
        )

    phrases = {
        cat: [(p, n) for p, n in counts.most_common() if n >= min_phrase][:15]
        for cat, counts in phrase_counts.items()
    }
    return Proposal(domains=domains, phrases=phrases, unparsed=unparsed)


def _domain_expression(domain: str, indent: str) -> str:
    pattern = r"@([\w-]+\.)*" + re.escape(domain).replace(r"\-", "-") + "$"
    return (
        f"{indent}- field: from_url_pattern\n"
        f"{indent}  comparator: matches\n"
        f"{indent}  value: '{pattern}'\n"
    )


def apply_domain_rules(
    rules_text: str,
    category: str,
    domains: list[str],
    *,
    source_tag: str,
    today: date | None = None,
    validate: bool = True,
) -> str:
    """Insert from_url_pattern expressions for `domains` into the first
    active `combinator: any` rule whose action is `add_label: <category>`
    and which already matches on from_url_pattern. Raises ValueError if no such rule exists
    (add one by hand first — the learner never invents rules or ordering).
    """
    if not domains:
        return rules_text
    lines = rules_text.splitlines(keepends=True)
    rule_starts = [i for i, ln in enumerate(lines) if re.match(r"^  - description:", ln)]
    rule_starts.append(len(lines))

    for start, end in zip(rule_starts, rule_starts[1:]):
        block = lines[start:end]
        text = "".join(block)
        if not re.search(rf"^\s+add_label:\s*{re.escape(category)}\s*$", text, re.MULTILINE):
            continue
        if re.search(r"^\s+active:\s*false\s*$", text, re.MULTILINE):
            continue
        if "from_url_pattern" not in text:
            continue
        # Only an OR-list of senders can take another sender; adding one to a
        # combinator: all rule (e.g. the +political forward rule) would never match.
        if not re.search(r"^\s+combinator:\s*any\s*$", text, re.MULTILINE):
            continue
        action_idx = next(
            (start + j for j, ln in enumerate(block) if re.match(r"^    action:\s*$", ln)), None
        )
        expr_line = next((ln for ln in block if re.match(r"^\s+- field:", ln)), None)
        if action_idx is None or expr_line is None:
            continue
        indent = expr_line[: len(expr_line) - len(expr_line.lstrip())]
        stamp = (today or date.today()).isoformat()
        insert = f"{indent}# Learned {stamp} from +{source_tag} feedback forwards (scripts/learn_from_feedback.py).\n"
        insert += "".join(_domain_expression(d, indent) for d in sorted(set(domains)))
        new_text = "".join(lines[:action_idx]) + insert + "".join(lines[action_idx:])
        if validate:
            _validate_rules_text(new_text)
        return new_text

    raise ValueError(
        f"No active rule with `add_label: {category}` and from_url_pattern expressions in rules.yaml"
    )


def _validate_rules_text(text: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
        fh.write(text)
        tmp = Path(fh.name)
    try:
        rules_v2_engine.load_rules(tmp)
    finally:
        tmp.unlink(missing_ok=True)


def format_report(proposal: Proposal) -> str:
    out: list[str] = []
    order = ["new", "conflict", "below_threshold", "freemail", "already_covered"]
    labels = {
        "new": "NEW — will be added with --apply",
        "conflict": "CONFLICT — engine says a protected category; review by hand",
        "below_threshold": "Below min_domain_count — waiting for more forwards",
        "freemail": "Freemail — never learned",
        "already_covered": "Already covered by rules.yaml",
    }
    if not proposal.domains and not proposal.unparsed:
        return "No tagged feedback forwards found."
    for status in order:
        rows = [d for d in proposal.domains if d.status == status]
        if not rows:
            continue
        out.append(f"\n## {labels[status]} ({len(rows)})")
        for d in rows:
            cur = d.current_category or "unresolved"
            out.append(f"- [{d.category}] {d.domain} x{d.count} (rules today: {cur})")
            for ex in d.examples:
                out.append(f"    {ex}")
    for cat, phrases in proposal.phrases.items():
        if phrases:
            out.append(f"\n## Subject phrases seen in +{cat} forwards (report only)")
            out.extend(f"- \"{p}\" x{n}" for p, n in phrases)
    if proposal.unparsed:
        out.append(f"\n## No forwarded original found ({len(proposal.unparsed)}) — forward, don't redirect")
        out.extend(f"- {u.message_id}" for u in proposal.unparsed[:10])
    return "\n".join(out).lstrip("\n")
