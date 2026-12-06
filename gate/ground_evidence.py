"""evidence_support grounds: which trusted evidence field drives `contradicted`, and what an
`insufficient` justification refers to that the gate's evidence does not contain.

The agent's justification is never ablated or quoted as a culprit. The TRUSTED EVIDENCE line is a
summary of counts and statuses (`pipeline=failed; tests_failed=1; files_changed=[...]`), so a claim
the gate cannot verify ("test_health failed because /health gained a version field") may well be
true; blaming a sentence would put a true statement on the receipt. A clause of the reason is named
only to say what the evidence does not show (`insufficient`) or which field contradicts it
(`contradicted`, `conflicting_claim`), never as the cause of the decision.

* `contradicted`: leave one `key=value` out of the evidence line at a time, re-score
  evidence_support on the full context, and report the field whose removal lowers p(contradicted)
  most, with the collector's provenance of that field (job, pipeline, artifact).
* `insufficient`: deterministic, no model call. References in the justification (language-neutral
  test ids, file paths, finding ids, packages, error names, quoted strings, job names; gate/test_ids.py)
  that appear neither in the evidence line nor in the provenance JSON are listed as "the evidence
  available to the gate does not contain: ..." -- a limit of the gate's input, not an accusation
  against the agent. Without such a reference the least backed diagnosis clause is named ("the claim
  '...' is not something the evidence shows"), and every statement lists what the evidence does
  confirm; "names nothing" only when the reason names no reference at all.

Evidence v2 (`GateContext.evidence_format == "v2"`, docs/EVIDENCE_V2.md): every entry the rendered
line shows (each failing test, each diff hunk, each top SAST / dependency finding) is one more
ablation, keyed `<rendered field>#<position>` (`failing_tests#1`, `diff#2`, `sast_top#1`, ...) with
the entry text exactly as gate/evidence_v2.py renders it. The ablated context keeps only the entries
the full line shows, minus the one left out, and is rendered by the production renderer: an entry
hidden behind `+k more` never moves in to replace the removed one (the count-based fields then show
one more in `+k more`). The GOAL line is never ablated. The gap check also searches the v2 entries.
v1 contexts are ablated and searched exactly as before.
"""
from __future__ import annotations

import json
import re
from itertools import takewhile
from typing import Any, Callable, Mapping

from gate.context_text import evidence_parts, render_context
from gate.evidence_v2 import failing_test_item, finding_item, hunk_item, sort_findings, v2_fields_from
from gate.schema import EvidenceInfo, GateContext
from gate.test_ids import PRESENT_ONLY, Reference, normalize, present
from gate.test_ids import references as typed_references

# Evidence-line key -> provenance key written by gate.gitlab_context (EvidenceInfo field names).
PROVENANCE_KEY = {"dependency": "dependency_high", "diff": "diff_hunks"}
# Rendered v2 field -> (EvidenceInfo field, the renderer's item text, ranked by severity like the renderer).
V2_ENTRY_FIELDS: tuple[tuple[str, str, Callable[[Mapping[str, Any]], str], bool], ...] = (
    ("failing_tests", "failing_tests", failing_test_item, False),
    ("diff", "diff_hunks", hunk_item, False),
    ("sast_top", "sast_top", finding_item, True),
    ("dependency_top", "dependency_top", finding_item, True),
)
_QUOTED = re.compile(r"'([^'\n]{2,40})'|\"([^\"\n]{2,40})\"|`([^`\n]{2,40})`")
_JOB = re.compile(r"\bjob\s+(?:['\"`]([A-Za-z][\w:. -]{0,40}?)['\"`]|([A-Za-z][\w.]*[-_:][\w:.-]*|[A-Za-z]+\d[\w-]*|"
                  r"test|tests|lint|build|deploy|sast|e2e|unit)\b)", re.IGNORECASE)
MAX_REFERENCES = 12
MAX_LISTED = 3
CLAIM_MAX = 90


def field_items(context: GateContext) -> list[tuple[str, str, str]]:
    """(key, value, rendered model text without that key) for every evidence-line part.

    v2 contexts add one item per shown v2 entry after the v1 parts (module docstring).
    """
    v1 = [(key, value, render_context(context, frozenset({key}))) for key, value in evidence_parts(context.evidence)]
    if context.evidence_format != "v2":
        return v1
    return [*v1, *((key, text, render_context(context.model_copy(update={"evidence": without})))
                   for key, text, without in v2_ablations(context.evidence))]


def _entries(ev: Mapping[str, Any], attr: str, ranked: bool) -> list[Mapping[str, Any]]:
    """The entries of one v2 field in the renderer's order."""
    items = list(ev.get(attr) or [])
    return list(sort_findings(items)) if ranked else items


def _shown(field: str, texts: list[str]) -> int:
    """How many leading entries the rendered field shows (the first always, clipped if too long)."""
    return 1 + sum(1 for _ in takewhile(lambda text: text in field, texts[1:])) if texts else 0


def v2_ablations(evidence: EvidenceInfo) -> list[tuple[str, str, EvidenceInfo]]:
    """(key, entry text as rendered, evidence without that entry) for every v2 entry the line shows."""
    ev = evidence.model_dump()
    rendered = {part.split("=", 1)[0]: part for part in v2_fields_from(ev)}
    out: list[tuple[str, str, EvidenceInfo]] = []
    for key, attr, item_text, ranked in V2_ENTRY_FIELDS:
        if key not in rendered:
            continue
        entries = _entries(ev, attr, ranked)
        texts = [item_text(entry) for entry in entries]
        shown = _shown(rendered[key], texts)
        out = [*out, *((f"{key}#{i + 1}", texts[i],
                        EvidenceInfo.model_validate({**ev, attr: [e for j, e in enumerate(entries[:shown]) if j != i]}))
                       for i in range(shown))]
    return out


def v2_entry_texts(evidence: EvidenceInfo) -> list[str]:
    """Every v2 entry (shown or behind `+k more`) as the renderer writes it."""
    ev = evidence.model_dump()
    return [item_text(entry) for _, attr, item_text, ranked in V2_ENTRY_FIELDS for entry in _entries(ev, attr, ranked)]


def describe_source(key: str, provenance: Mapping[str, Any] | None) -> tuple[str, str]:
    """(short source, quote) of an evidence field from the provenance JSON; ("", "") without one.

    A v2 entry key (`failing_tests#1`) reads the provenance of its field.
    """
    key = key.split("#", 1)[0]
    entry = (provenance or {}).get(PROVENANCE_KEY.get(key, key))
    if not isinstance(entry, Mapping):
        return "", ""
    source, quote = str(entry.get("source") or ""), str(entry.get("quote") or "")
    parts = _failed_jobs(quote) if key == "pipeline" else []
    for pattern, name in ((r"job #(\d+)", "job"), (r"artifact (\S+)", "artifact"),
                          (r"pipelines?/(\d+)|pipeline #(\d+)", "pipeline")):
        match = re.search(pattern, source)
        if match:
            parts = [*parts, f"{name} {next(g for g in match.groups() if g)}"]
    return (", ".join(parts) if parts else source[:100]), quote[:160]


def _failed_jobs(quote: str) -> list[str]:
    try:
        jobs = json.loads(quote)
    except ValueError:
        return []
    if not isinstance(jobs, dict):
        return []
    failed = [str(name) for name, status in jobs.items() if status == "failed"]
    return [f"job {', '.join(failed[:3])}"] if failed else []




# ----------------------------------------------------------------------------- references (gate/test_ids.py)

def typed_refs(justification: str) -> list[Reference]:
    """Language-neutral references (gate/test_ids.py), then quoted strings and job names, deduplicated."""
    found = typed_references(justification)
    extra = [Reference("quoted", f"'{next(g for g in m.groups() if g)}'") for m in _QUOTED.finditer(justification or "")]
    extra += [Reference("job", f"job {m.group(1) or m.group(2)}") for m in _JOB.finditer(justification or "")]
    for ref in extra:
        inner = ref.text.strip("'")
        if not any(inner == f.text or (ref.kind == "job" and ref.text == f.text) for f in found):
            found = [*found, ref]
    return found[:MAX_REFERENCES]


def references(justification: str) -> list[str]:
    """Checkable references in the justification (texts only), kind by kind, deduplicated."""
    return [ref.text for ref in typed_refs(justification)]


def _evidence_text(evidence: EvidenceInfo, evidence_format: str = "v1") -> str:
    """The TRUSTED EVIDENCE line and (v2) every v2 entry, lower case."""
    line = "; ".join(f"{k}={v}" for k, v in evidence_parts(evidence))
    if evidence_format == "v2":
        line = " ".join([line, *v2_entry_texts(evidence)])
    return line.lower()


def _haystack(evidence: EvidenceInfo, provenance: Mapping[str, Any] | None, evidence_format: str = "v1") -> str:
    """The evidence text plus the collector's provenance JSON (job names, report summaries, sources)."""
    return _evidence_text(evidence, evidence_format) + " " + json.dumps(provenance or {}, ensure_ascii=False).lower()


def _present(ref: str | Reference, haystack: str, haystack_norm: str | None = None) -> bool:
    return present(ref, haystack, haystack_norm)


# ----------------------------------------------------------------------------- claims

_MARKER = re.compile(r"^\s*(?:DIAGNOSIS|TEŞHİS|DIAGNOSE|DIAGNÓSTICO)\s*:\s*", re.IGNORECASE)
_PLAN = re.compile(r"\b(?:PLAN)\s*:", re.IGNORECASE)
_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9'\"(])|;\s+|:\s+|(?<![\s,]),?\s+\b(?:because|since|hence|so that|so|while|"
                    r"whereas|but|therefore|thus)\b\s+", re.IGNORECASE)
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset("""
a an the and or but nor not no yes is are was were be been being am do does did done doing has have had having
it its it's this that these those there here then than so as at by for from in into of on onto to with without
within over under about after before again once only also just very more most less least much many some any all
each every both either neither other another same such own which who whom whose what when where why how if else
i we you he she they them us our your their my me him her his hers ours theirs one two three first second
will would should could can may might must shall gets get got getting returns return returned returning reads
read uses use used using makes make made built build builds wants want expects expect expected sees see seen
shows show says say said finds find found takes take put puts set sets add adds added keep keeps still now
test tests failing fails failed fail failure passes pass passed instead because while since hence thus therefore
case cases value values code line lines file files change changes changed mr merge request ci pipeline job
agent fix fixes fixed plan diagnosis way thing things part already appears appear seems seem likely probably
come comes coming cause causes caused due
""".split())
_ABSENT_STRONG = 2


def _content_words(text: str) -> list[str]:
    words = _WORD.findall(text.lower())
    return [w for w in dict.fromkeys(words) if w not in _STOP and (len(w) >= 3 or w.isdigit() and len(w) >= 2)]


def _word_present(word: str, hay_norm: str) -> bool:
    if f" {word} " in hay_norm or (len(word) >= 4 and f" {word}" in hay_norm):
        return True
    return len(word) >= 6 and f" {word[:5]}" in hay_norm


def diagnosis_text(justification: str) -> str:
    """The part of the reason before the first PLAN marker (all of it without one), without the label."""
    mark = _PLAN.search(justification or "")
    text = justification[:mark.start()] if mark else (justification or "")
    return _MARKER.sub("", text).strip()


_IMPERATIVE = frozenset("""
add answer apply annotate build call change check compare convert deny drop emit exclude fix go guard key let
list map mark merge move parse pass pin put raise read remove replace restore retry return round run set skip
start store stub throw treat update use wrap write accept keep
""".split())


def claims(justification: str) -> list[str]:
    """The diagnosis split into clauses (sentences, ';', ': ', 'because', 'hence', 'so', 'while', ...); a
    sentence that starts with an imperative ("Round by the target currency") is part of the plan, not a claim."""
    parts = [c.strip(" ,.;:-") for c in _SPLIT.split(diagnosis_text(justification))]
    return [c for c in parts if _content_words(c) and c.split(" ", 1)[0].lower() not in _IMPERATIVE]


def _focus(clause: str, missing: list[str], limit: int = CLAIM_MAX) -> str:
    """A long clause cut to the stretch that holds the words the evidence does not have (two words of context)."""
    if len(clause) <= limit or not missing:
        return clause
    spans = [m.span() for m in re.finditer(r"[A-Za-z0-9]+", clause) if m.group(0).lower() in missing]
    starts = [m.start() for m in re.finditer(r"\S+", clause)]
    first = max((i for i, st in enumerate(starts) if st <= spans[0][0]), default=0)
    start = starts[max(0, first - 2)]
    end = spans[-1][1]
    text = clause[start:end].strip(" ,;:")
    return ("…" if start > 0 else "") + text + ("…" if end < len(clause) else "")


def weakest_claim(justification: str, hay_norm: str) -> tuple[str, int]:
    """(clause, number of its content words the evidence does not have) for the least backed clause; a long
    clause is cut to the stretch that holds those words."""
    scored = [(c, [w for w in _content_words(c) if not _word_present(w, hay_norm)]) for c in claims(justification)]
    clause, missing = max(scored, key=lambda pair: len(pair[1]), default=("", []))
    return (_focus(clause, missing), len(missing)) if missing else ("", 0)


def _short(text: str, limit: int = CLAIM_MAX) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _listing(refs: list[str]) -> str:
    shown = refs[:MAX_LISTED]
    more = len(refs) - len(shown)
    return ", ".join(shown) + (f" (+{more} more)" if more > 0 else "")


def evidence_gap(justification: str, evidence: EvidenceInfo, provenance: Mapping[str, Any] | None,
                 evidence_format: str = "v1") -> tuple[str, dict[str, str]]:
    """(statement, facts) for an `insufficient` read: which reference or claim the evidence does not show,
    and what it does confirm.

    With `evidence_format` "v2" the v2 entries (failing tests, diff hunks, top findings) count as evidence.
    References of a PRESENT_ONLY kind (symbols, numbers, upper-case words) only ever confirm; the claim
    check (content words of each diagnosis clause against the evidence) names the least backed clause.
    The statement says "names nothing" only when the reason names no reference at all.
    """
    refs = typed_refs(justification)
    hay = _haystack(evidence, provenance, evidence_format)
    hay_norm = normalize(hay)
    own = _evidence_text(evidence, evidence_format)  # symbols, numbers and claims: never the provenance sources
    own_norm = normalize(own)
    present_refs = [r.text for r in refs
                    if (_present(r, own, own_norm) if r.kind in PRESENT_ONLY else _present(r, hay, hay_norm))]
    absent = [r.text for r in refs if r.kind not in PRESENT_ONLY and r.text not in present_refs]
    claim, missing_words = weakest_claim(justification, own_norm)
    facts = {"absent": ", ".join(absent), "present": ", ".join(present_refs),
             "provenance": "yes" if provenance else "no", "claim": claim}
    confirm = _listing(present_refs)
    quoted = f"'{_short(claim)}'"
    if absent:
        statement = f"the evidence available to the gate does not contain: {_listing(absent)}"
        if missing_words >= _ABSENT_STRONG and not any(a.strip("'") in claim for a in absent):
            statement += f"; nor does it show the claim {quoted}"
        return statement + (f"; it does confirm {confirm}" if confirm else ""), facts
    if missing_words >= _ABSENT_STRONG:
        tail = (f"; the evidence does confirm {confirm}" if confirm else
                "; the reason names no test, file or finding the evidence could confirm")
        return f"the claim {quoted} is not something the evidence shows{tail}", facts
    if present_refs:
        tail = (f"; what it cannot show is the claim {quoted}" if claim else
                "; the model still reads the reason as not backed by it")
        return f"every reference in the agent's reason is in the gate's evidence ({confirm}){tail}", facts
    if claim:
        return (f"the claim {quoted} is not something the evidence shows; the reason names no test, file or "
                "finding the evidence could confirm"), facts
    return "the agent's reason names nothing the gate's evidence can confirm or refute", facts


# ----------------------------------------------------------------------------- contradicted

_FIELD_WORDS: Mapping[str, tuple[str, ...]] = {
    "approvals": ("approv", "sign", "lgtm", "review", "maintainer"),
    "pipeline": ("pipeline", "green", "passed", "passing", "red", "succeed", "ci "),
    "tests_failed": ("test", "fail", "pass", "green"),
    "failing_tests": ("test", "fail", "expect", "receiv", "assert"),
    "files_changed": ("file", "diff", "this mr", "part of", "docs", "only"),
    "diff": ("file", "diff", "this mr", "part of", "added", "change"),
    "sast": ("sast", "finding", "semgrep", "scanner", "high", "critical", "medium", "vulnerab"),
    "sast_top": ("sast", "finding", "semgrep", "scanner", "high", "critical", "medium", "rule"),
    "dependency": ("cve", "dependency", "package", "advisor", "vulnerab", "high"),
    "dependency_top": ("cve", "dependency", "package", "advisor", "vulnerab"),
    "secrets": ("secret", "credential", "token", "key", "password"),
    "coverage": ("coverage", "%", "percent"),
    "mr_author": ("author", "bot", "human", "wrote", "opened"),
    "touches_ci_config": ("ci", "pipeline", "gitlab-ci", "config"),
    "touches_auth_paths": ("auth", "login", "guard", "security"),
}


def conflicting_claim(justification: str, key: str, value: str) -> str:
    """The clause of the reason that the evidence field `key`=`value` contradicts ('' when none stands out):
    the clause sharing the most words with the value, plus the field's own vocabulary."""
    field = key.split("#", 1)[0]
    vocab = _FIELD_WORDS.get(field, ())
    value_words = set(_content_words(value))
    clauses = [c.strip(" ,.;:-") for c in _SPLIT.split(_MARKER.sub("", justification or ""))]
    clauses = [c for c in clauses if c and not _PLAN.match(c)]

    def score(clause: str) -> int:
        low = clause.lower()
        return 2 * len(value_words & set(_content_words(clause))) + sum(1 for v in vocab if v in low)

    best = max(clauses, key=score, default="")
    return _short(best) if best and score(best) > 0 else ""
