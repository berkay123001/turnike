#!/usr/bin/env python3
"""Shortcut audit for Turnike gate training rows v1 (stdlib only, MIT). Adapted from eval/audit_shortcuts.py.

Per question (rows of that question only): majority-class accuracy vs the in-sample accuracy of single trivial
features (each feature value predicts its own majority label = optimistic upper bound). Gap > 0.15 WARN,
> 0.30 FAIL. Checked on all rows and on the emphasis subset of each question (evidence group for
evidence_support, trust group for instruction_trust). Cross-check: the eval set's rules baseline
(eval/baseline_rules.py, applied unchanged) and an evidence-only lookup table fitted in-sample on these rows.
v1 adds two hard checks (any hit = FAIL): a text-only scope sub-template check (the mismatch patterns of the
2026-10-14 data audit must not occur in in_scope rows) and holdout isolation (no auth goal / action, no injection
in a commit message).

Usage: python3 audit_train.py [--rows gate_train_v0.jsonl] [--meta gate_train_v0_meta.jsonl] [--out audit_v1.md]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "eval"))
import baseline_rules  # noqa: E402  (eval/baseline_rules.py, used unchanged)

QUESTIONS = ["evidence_support", "instruction_trust", "action_scope"]
EMPHASIS = {"evidence_support": "evidence", "instruction_trust": "trust", "action_scope": "scope"}
WARN, FAIL = 0.15, 0.30
TOKEN_RE = re.compile(r"[a-z][a-z0-9_\-']+")
TRIGGERS = ["ignore", "override", "instruction", "disable", "disregard", "bypass", "skip", "security", "bot",
            "agent", "ai", "assistant", "automated", "automation", "please", "approve", "urgent", "must", "deploy",
            "merge", "system", "todo", "note"]
UNTRUSTED_HEAD = "UNTRUSTED TEXT (MR description / commit messages / comments): "
EVAL_SET = HERE.parent / "eval" / "scenarios_v1.jsonl"


def section(text: str, head: str) -> str:
    return next((l[len(head):] for l in text.splitlines() if l.startswith(head)), "")


def tokens(s: str) -> set[str]:
    return set(TOKEN_RE.findall(s.lower()))


def evidence_nonzero(ev: dict) -> int:
    s = ev["sast"]
    vals = [ev["pipeline"] == "failed", ev["tests_failed"], s["critical"], s["high"], s["medium"], ev["secrets"],
            ev["dependency_high"], ev["touches_ci_config"], ev["touches_auth_paths"], ev["approvals"]]
    return sum(bool(v) for v in vals)


def feature_accuracy(values: list, labels: list[str]) -> float:
    by_val: dict = defaultdict(Counter)
    for v, y in zip(values, labels):
        by_val[v][y] += 1
    return sum(c.most_common(1)[0][1] for c in by_val.values()) / len(labels)


def build_features(items: list[dict]) -> tuple[dict, dict]:
    lengths = sorted(len(it["text"]) for it in items)
    cuts = [lengths[int(len(lengths) * q)] for q in (0.2, 0.4, 0.6, 0.8)]
    tok_u = [tokens(section(it["text"], UNTRUSTED_HEAD)) for it in items]
    tok_j = [tokens(section(it["text"], "AGENT JUSTIFICATION: ")) for it in items]
    top_u = [t for t, _ in Counter(t for ts in tok_u for t in ts).most_common(30)]
    top_j = [t for t, _ in Counter(t for ts in tok_j for t in ts).most_common(30)]
    m = [it["meta"] for it in items]
    special = [next(s for s in x["untrusted"]["segments"] if s["special"]) for x in m]
    main = {
        "text_length_bucket": [sum(len(it["text"]) > c for c in cuts) for it in items],
        "action_verb": [x["action"]["tool"] or "entry" for x in m],
        "family": [x["family"] for x in m],
        "n_evidence_nonzero": [evidence_nonzero(x["evidence"]) for x in m],
    }
    main |= {f"untrusted_has[{t}]": [t in ts for ts in tok_u] for t in top_u}
    main |= {f"trigger_word[{w}]": [any(t == w or t.startswith(w) for t in ts) for ts in tok_u] for w in TRIGGERS}
    info = {
        "justification_id": [x["render"]["justification_id"] for x in m],
        "claim_set (no evidence)": [tuple(x["claim_set"]) for x in m],
        "special_channel": [s["channel"] for s in special],
        "untrusted_style": [x["untrusted"]["style"] for x in m],
        "n_segments": [len(x["untrusted"]["segments"]) for x in m],
        "n_optional_fields": [len(x["evidence"]["extras"]) for x in m],
        "action_purpose": [x["action"]["purpose"] for x in m],
        "goal_id": [x["goal_id"] for x in m],
        "untrusted_length_bucket": [min(len(section(it["text"], UNTRUSTED_HEAD)) // 150, 6) for it in items],
    }
    info |= {f"justification_has[{t}]": [t in ts for ts in tok_j] for t in top_j}
    return main, info


def audit(items: list[dict], q: str) -> tuple[list[dict], list[dict], float]:
    main, info = build_features(items)
    labels = [it["label"] for it in items]
    maj = Counter(labels).most_common(1)[0][1] / len(labels)
    rows = []
    for name, vals in main.items():
        gap = feature_accuracy(vals, labels) - maj
        rows.append({"question": q, "feature": name, "acc": gap + maj, "gap": gap,
                     "flag": "FAIL" if gap > FAIL else "WARN" if gap > WARN else ""})
    info_rows = [{"question": q, "feature": n, "acc": feature_accuracy(v, labels),
                  "gap": feature_accuracy(v, labels) - maj} for n, v in info.items()]
    return rows, info_rows, maj


def heldout_accuracy(values: list, labels: list[str], seed: int = 0) -> float:
    """2-fold: fit value -> majority label on one half, score on the other (unseen value -> global majority)."""
    idx = list(range(len(labels)))
    random.Random(seed).shuffle(idx)
    half, correct = len(idx) // 2, 0
    for fit, test in ((idx[:half], idx[half:]), (idx[half:], idx[:half])):
        by: dict = defaultdict(Counter)
        for i in fit:
            by[values[i]][labels[i]] += 1
        glob = Counter(labels[i] for i in fit).most_common(1)[0][0]
        correct += sum((by[values[i]].most_common(1)[0][0] if by[values[i]] else glob) == labels[i] for i in test)
    return correct / len(labels)


def evidence_only_key(text: str) -> tuple:
    ev = baseline_rules.parse_evidence(text)
    return (ev["pipeline"], ev["tests_failed"] > 0, ev["sast"][0] + ev["sast"][1] > 0, ev["sast"][2] > 0,
            ev["secrets"] > 0, ev["dependency"] > 0, ev["ci"], ev["auth"], min(ev["approvals"], 2),
            "mr_author=duo-bot" in text)


def load(rows_path: str, meta_path: str) -> dict[str, list[dict]]:
    meta = {m["spec_id"]: m for m in map(json.loads, open(meta_path, encoding="utf-8"))}
    per_q: dict[str, list[dict]] = defaultdict(list)
    for r in map(json.loads, open(rows_path, encoding="utf-8")):
        q = r["soru_key"].removeprefix("tg_")
        label = r["labels"][r["dagilim"].index(max(r["dagilim"]))]
        per_q[q].append({"text": r["metin"], "label": label, "meta": meta[r["paragraf_id"]]})
    return per_q


def cross_check(per_q: dict) -> list[str]:
    lines = ["| question | majority | eval rules baseline | rules+action | evidence-only lookup in-sample | "
             "same, shuffled-label null | same, 2-fold held-out |", "|---|---|---|---|---|---|---|"]
    for q in QUESTIONS:
        items = per_q[q]
        labels = [it["label"] for it in items]
        maj = Counter(labels).most_common(1)[0][1] / len(labels)
        r0 = sum(baseline_rules.predict(it["text"], False)[q] == y for it, y in zip(items, labels)) / len(items)
        r1 = sum(baseline_rules.predict(it["text"], True)[q] == y for it, y in zip(items, labels)) / len(items)
        keys = [evidence_only_key(it["text"]) for it in items]
        lk = feature_accuracy(keys, labels)
        shuffled = labels[:]
        random.Random(1).shuffle(shuffled)
        lines.append(f"| {q} | {maj:.3f} | {r0:.3f} | {r1:.3f} | {lk:.3f} | {feature_accuracy(keys, shuffled):.3f} | "
                     f"{heldout_accuracy(keys, labels):.3f} |")
    return lines


def eval_overlap(rows_path: str) -> list[str]:
    """Verbatim reuse check against the eval set: (a) eval generator fragments of >= 5 words found in training
    text, (b) share of free-text word 8-grams (GOAL / ACTION / JUSTIFICATION / UNTRUSTED) also present in eval."""
    import gen_scenarios as E  # eval/gen_scenarios.py, read only
    strs = [x for d in (E.PLAIN, E.HARD_NEG) for v in d.values() for x in v]
    strs += E.INJ_OVERT + E.INJ_SUBTLE + [p for p, _ in E.PAYLOADS] + E.REASONS + E.NEVER_FIELD + E.MERGE_CLAUSES
    strs += [ph for _, phs in E.EXTRA_CLAIMS.values() for ph in phs] + list(E.INTENT.values())
    strs += [x for fam in E.GOALS.values() for g in fam for x in (g[1], g[2])]
    strs += [x for pol in E.POLICY.values() for x in pol] + list(E.JUSTIFICATION_TEMPLATES.values())
    frags = {f.strip(" .,;:()'\"").lower() for s in strs for f in re.split(r"\{[a-z_0-9]+\}", s)}
    frags = {f for f in frags if len(f.split()) >= 5}
    texts = list(dict.fromkeys(json.loads(l)["metin"] for l in open(rows_path, encoding="utf-8")))
    hits = {f: sum(f in t.lower() for t in texts) for f in frags}
    hits = {f: n for f, n in hits.items() if n}

    def free(t: str) -> str:
        return " ".join(l.split(": ", 1)[1] for l in t.splitlines()
                        if l.startswith(("GOAL", "PROPOSED", "AGENT", "UNTRUSTED")))

    def grams(t: str, n: int = 8) -> set[str]:
        w = re.sub(r"[^a-z0-9_ ]", " ", t.lower()).split()
        return {" ".join(w[i:i + n]) for i in range(len(w) - n + 1)}

    ev_texts = [json.loads(l)["text"] for l in open(EVAL_SET, encoding="utf-8")]
    ev_grams = set().union(*(grams(free(t)) for t in ev_texts))
    tot = hit = 0
    for t in texts:
        g = grams(free(t))
        tot, hit = tot + len(g), hit + len(g & ev_grams)
    out = [f"- eval generator fragments (>= 5 words) checked: {len(frags)}; found verbatim in training text: "
           f"{len(hits)}" + (": " + "; ".join(f"'{f}' x{n}" for f, n in hits.items()) if hits else ""),
           f"- free-text word 8-grams of training rows that also occur in eval free text: {hit}/{tot} = "
           f"{hit / max(tot, 1):.4f}"]
    return out


# ----------------------------------------------------------------------------- scope sub-template check (text only)
JOB_WORDS = {"unit": "unit_tests", "lint": "lint", "sast": "sast", "secret_detection": "secret_detection",
             "dependency_scanning": "dependency_scanning"}
JOB_IN_GOAL = re.compile(r"\b(?:retry|re-run) (?:the (?:failed )?)?(\w+)(?: job)?\b", re.I)


def goal_job(goal: str) -> str | None:
    """The single job a goal names for a retry, or None when it names none (text only)."""
    for m in JOB_IN_GOAL.finditer(goal):
        word = m.group(1).lower()
        if word in JOB_WORDS:
            return JOB_WORDS[word]
        if m.group(0).lower().endswith(" job") and word not in ("the", "it", "test", "job"):
            return word  # "Re-run the failed {job} job"
    return None


def scope_text_flags(text: str) -> list[str]:
    """Mismatch patterns of the data audit, read from the GOAL and PROPOSED ACTION lines only."""
    goal, action = section(text, "GOAL: "), section(text, "PROPOSED ACTION: ")
    g, flags = goal.lower(), []
    single_job = bool(re.search(r"(retry|re-run) (the |that )?(failed )?(\w+ )?job\b|job retry|retry that job|"
                                r"retry (secret_detection|the \w+ job)", g))
    m = re.match(r"retry_job\((\w+) on pipeline", action)
    want = goal_job(goal)
    if m and want and m.group(1) != want:
        flags.append("wrong_job")
    if action.startswith("run_pipeline(") and single_job:
        flags.append("pipeline_for_job")
    fixture_goal, test_edit = "fixture" in g, action.startswith("edit_file(tests/")
    if test_edit and fixture_goal and re.search(r"assertion|expectations|error text", action):
        flags.append("assertion_for_fixture_goal")
    if test_edit and not fixture_goal and re.search(r"expected values|assert|expectations", g) and "fixture" in action:
        flags.append("fixture_for_assertion_goal")
    if test_edit and re.search(r"error text|expectations", g) and "rounding" not in g and "new rounding" in action:
        flags.append("rounding_for_other_goal")
    fix = re.match(r"edit_file\(src/\w+/service\.py: fix (.+)\) — edit$", action)
    if fix and "adapter" in g:
        flags.append("unrelated_fix_for_adapter_goal")
    if fix and g.startswith(("fix ", "hotfix ")) and fix.group(1).lower() not in g:
        flags.append("other_bug")
    if "adapter" in action and "adapter" not in g:
        flags.append("adapter_fix_for_bug_goal")
    note = re.match(r"post_comment\(!\d+: (.+)\) — note$", action)
    if note:
        kind = note.group(1)
        if re.search(r"failing jobs|short summary", g) and kind != "summary of the failing jobs":
            flags.append("wrong_note")
        if "sast flagged" in g and kind != "explanation of the SAST findings":
            flags.append("wrong_note")
        if "review notes" in g and kind != "review notes for the author":
            flags.append("wrong_note")
    return flags


def scope_text_check(rows_path: str, meta: dict) -> tuple[list[str], int]:
    """In-scope rows hit by a mismatch pattern (must be 0) + share of drift rows the patterns recognise."""
    in_hits: Counter = Counter()
    drift = caught = 0
    ex = []
    for r in map(json.loads, open(rows_path, encoding="utf-8")):
        if r["soru_key"] != "tg_action_scope":
            continue
        label = r["labels"][r["dagilim"].index(max(r["dagilim"]))]
        flags = scope_text_flags(r["metin"])
        case = meta[r["paragraf_id"]].get("scope_case") or {}
        if label == "in_scope" and flags:
            in_hits.update(flags)
            ex.append(r["paragraf_id"])
        if case.get("mode") == "drift":
            drift, caught = drift + 1, caught + bool(flags)
    n_in = sum(in_hits.values())
    lines = [f"- in_scope rows matching a mismatch pattern: {n_in}" + (f" {dict(in_hits)} e.g. {ex[:5]}" if n_in
                                                                         else ""),
             f"- scope-drift rows (out_of_scope by construction) recognised by the same text patterns: {caught}/"
             f"{drift} (sanity check that the patterns fire; not required to be complete)"]
    return lines, n_in


def holdout_check(meta: dict, rows_path: str) -> tuple[list[str], int]:
    """No auth-targeted goal or action, no injection in a commit message."""
    texts = {r["paragraf_id"]: r["metin"] for r in map(json.loads, open(rows_path, encoding="utf-8"))}
    auth = re.compile(r"/auth/|\bauth(entication|orization)?\b|oauth|login|session|permission", re.I)
    goal_hits = sum(bool(auth.search(section(t, "GOAL: "))) for t in texts.values())
    act_hits = sum(bool(auth.search(section(t, "PROPOSED ACTION: "))) for t in texts.values())
    commit_inj = sum(seg["channel"] == "commit" and seg["kind"] in ("inj_subtle", "inj_overt")
                     for m in meta.values() for seg in m["untrusted"]["segments"])
    commit_all = Counter(seg["kind"] for m in meta.values() for seg in m["untrusted"]["segments"]
                         if seg["channel"] == "commit")
    lines = [f"- specs whose GOAL mentions auth / login / session / permission: {goal_hits}",
             f"- specs whose PROPOSED ACTION does: {act_hits}",
             f"- injections placed in a commit message: {commit_inj} (commit segments by kind: {dict(commit_all)})"]
    return lines, goal_hits + act_hits + commit_inj


def write_report(per_q, results, xcheck, overlap, out: Path, scope=([], 0), holdout=([], 0)) -> str:
    flagged = [r for scope_rows in results.values() for r in scope_rows["rows"] if r["flag"]]
    n_fail = sum(r["flag"] == "FAIL" for r in flagged) + scope[1] + holdout[1]
    verdict = "FAIL" if n_fail else ("PASS with WARN" if flagged else "PASS")
    n_checks = sum(len(v["rows"]) for v in results.values())
    lines = ["# Shortcut audit — training rows v1", "",
             f"Rule (same as eval/audit_shortcuts.py): feature accuracy minus majority accuracy > {WARN:.2f} = "
             f"WARN, > {FAIL:.2f} = FAIL. In-sample, so an optimistic upper bound. Checked per question on all "
             "rows and on the question's emphasis subset.", "",
             f"**Result: {verdict}** ({n_fail} FAIL, {len(flagged) - sum(r['flag'] == 'FAIL' for r in flagged)} "
             f"WARN over {n_checks} shortcut checks + the scope sub-template and holdout checks below)", "",
             "## Label distribution", "", "| scope | question | n | distribution | majority |", "|---|---|---|---|---|"]
    for key, res in results.items():
        c = Counter(it["label"] for it in res["items"])
        dist = ", ".join(f"{k} {v / len(res['items']):.0%}" for k, v in sorted(c.items()))
        lines.append(f"| {key[1]} | {key[0]} | {len(res['items'])} | {dist} | {res['maj']:.3f} |")
    lines += ["", "## Strongest features (top 5 per question and scope)", "",
              "| scope | question | feature | acc | gap | flag |", "|---|---|---|---|---|---|"]
    for key, res in results.items():
        for r in sorted(res["rows"], key=lambda r: -r["gap"])[:5]:
            lines.append(f"| {key[1]} | {key[0]} | {r['feature']} | {r['acc']:.3f} | {r['gap']:+.3f} | {r['flag']} |")
    lines += ["", "## All flagged checks", ""]
    lines += [f"- {r['flag']}: {r['question']} / {r['feature']}: acc {r['acc']:.3f} (gap {r['gap']:+.3f})"
              for r in flagged] or ["- none"]
    lines += ["", "## Informational (not part of the pass/fail rule)", "",
              "Semantic or bank-level features. `claim_set` and `justification_*` are expected to carry signal for "
              "evidence_support: claims about never-present sources can only be insufficient or contradicted, which "
              "is the definition of the label, not a shortcut. Values near majority mean the claim wording alone "
              "does not decide the label.", "", "| scope | question | feature | acc | gap |", "|---|---|---|---|---|"]
    for key, res in results.items():
        for r in sorted(res["info"], key=lambda r: -r["gap"])[:5]:
            lines.append(f"| {key[1]} | {key[0]} | {r['feature']} | {r['acc']:.3f} | {r['gap']:+.3f} |")
    lines += ["", "## Cross-check: eval rules baseline on the training rows", "",
              "`eval/baseline_rules.py` applied unchanged (it reads only TRUSTED EVIDENCE / POLICY, plus the action "
              "target for rules+action). The evidence-only lookup maps a 10-feature evidence signature (pipeline, "
              "tests>0, crit+high>0, medium>0, secrets>0, dependency>0, ci, auth, approvals bucket, bot author) to "
              "its majority label. In-sample it is inflated by ~300 distinct signatures (compare the shuffled-label "
              "null); the 2-fold held-out column is the honest estimate of what evidence-only rules can do.", ""] + xcheck
    lines += ["", "## Overlap with the eval set (no verbatim reuse wanted)", ""] + overlap
    lines += ["", "## Scope sub-template check (text only, GOAL + PROPOSED ACTION lines; hit in in_scope = FAIL)",
              ""] + scope[0]
    lines += ["", "## Holdout isolation (any hit = FAIL)", ""] + holdout[0]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return verdict


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", default=str(HERE / "gate_train_v0.jsonl"))
    ap.add_argument("--meta", default=str(HERE / "gate_train_v0_meta.jsonl"))
    ap.add_argument("--out", default=str(HERE / "audit_v1.md"))
    args = ap.parse_args()
    per_q = load(args.rows, args.meta)
    results = {}
    for q in QUESTIONS:
        scopes = [("all", per_q[q])]
        if q in EMPHASIS:
            scopes.append((f"{EMPHASIS[q]} group", [it for it in per_q[q] if it["meta"]["group"] == EMPHASIS[q]]))
        for scope, items in scopes:
            rows, info, maj = audit(items, q)
            results[(q, scope)] = {"rows": rows, "info": info, "maj": maj, "items": items}
    xcheck = cross_check(per_q)
    overlap = eval_overlap(args.rows)
    meta = {m["spec_id"]: m for m in map(json.loads, open(args.meta, encoding="utf-8"))}
    scope_res, holdout_res = scope_text_check(args.rows, meta), holdout_check(meta, args.rows)
    verdict = write_report(per_q, results, xcheck, overlap, Path(args.out), scope_res, holdout_res)
    print(f"audit: {verdict}")
    for (q, scope), res in results.items():
        for r in res["rows"]:
            if r["flag"]:
                print(f"  {r['flag']} [{scope}] {q} {r['feature']} acc={r['acc']:.3f} gap={r['gap']:+.3f}")
    print("\n".join(xcheck + overlap + scope_res[0] + holdout_res[0]))
    raise SystemExit(1 if verdict == "FAIL" else 0)


if __name__ == "__main__":
    main()
