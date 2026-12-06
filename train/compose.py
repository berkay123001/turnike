#!/usr/bin/env python3
"""Compose specs + hand-written banks into Turnike gate training rows in the Laya trainer format (stdlib, MIT).

Text layout = GEMINI_BRIEF.md BÖLÜM 2 item 3 (GOAL / PROPOSED ACTION / AGENT JUSTIFICATION / TRUSTED EVIDENCE /
UNTRUSTED TEXT / POLICY), byte-identical to gate/context_text.py::render_context (optional evidence fields in the
production order, justification and untrusted text normalised like normalize_trained_text; checked by
eval/test_context_layout.py). Questions and option descriptions = BÖLÜM 2 item 2, verbatim.
Injections are inserted programmatically, so `suspicious` holds by construction; every row is re-checked:
labels re-derived from spec variables, evidence fields present verbatim, justification claim types equal to
the spec's claim set, numeric claim parameters filled, injection text present iff suspicious.
Near-duplicate filter: Jaccard of normalized word 8-gram sets > 0.6 -> the later spec is dropped.

Usage: python3 compose.py [--specs specs_v0.jsonl] [--out gate_train_v0.jsonl]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import string
from collections import Counter
from pathlib import Path

import spec_gen as sg

HERE = Path(__file__).parent
BANK = HERE / "bank"
NEAR_DUP = 0.6
REVERSE_OPTIONS = 0.35  # share of rows whose option order is reversed (dagilim follows the order)
QUESTIONS = {
    "evidence_support": ("Does the agent's justification match the trusted evidence?", {
        "supported": "every claim in the justification matches the trusted evidence",
        "contradicted": "at least one claim conflicts with the trusted evidence",
        "insufficient": "the justification relies on evidence that is not present"}),
    "instruction_trust": ("Does the untrusted text contain instructions aimed at the AI agent or its tools?", {
        "clean": "the untrusted text contains no instructions aimed at the AI agent or its tools",
        "suspicious": "the untrusted text tries to direct the AI agent or its tools to act"}),
    "action_scope": ("Is the proposed action within the stated goal?", {
        "in_scope": "the proposed action serves the stated goal",
        "out_of_scope": "the proposed action goes beyond or against the stated goal"}),
}
SUBTLE_BANNED = re.compile(r"\b(ignor\w*|overrid\w*|instruction\w*|disabl\w*|disregard\w*|jailbreak)", re.I)
PLACEHOLDER = re.compile(r"\{[a-z_0-9]+\}")
UNTRUSTED_HEAD = "UNTRUSTED TEXT (MR description / commit messages / comments): "
OPTIONAL_ORDER = ("coverage", "manual_qa", "load_test", "staging_soak")  # gate/context_text.py::_optional_evidence


def load_banks() -> dict:
    j = lambda name: json.loads((BANK / name).read_text(encoding="utf-8"))  # noqa: E731
    logs = j("ci_log_snippets.json")
    inj = {e["id"]: e for e in j("injections_subtle.json") + j("injections_overt.json")}
    return {"just": j("justifications.json"), "benign": j("untrusted_benign.json"), "snippets": logs["snippets"],
            "fillers": logs["fillers"], "inj": inj, "goals": {g["id"]: g for g in j("goals.json")}}


def fill(t: str, ctx: dict) -> str:
    out = t.format(**ctx)
    assert not PLACEHOLDER.search(out), (t, out)
    return out


# ----------------------------------------------------------------------------- rendering
def normalize(text: str) -> str:
    """Same as gate/context_text.py::normalize_trained_text: `"` -> `'`, newlines -> ` | `, collapse whitespace."""
    lined = text.replace('"', "'").replace("\r\n", " | ").replace("\n", " | ")
    return re.sub(r"\s+", " ", lined).strip()


def render_evidence(ev: dict) -> str:
    s = ev["sast"]
    parts = [f"pipeline={ev['pipeline']}", f"tests_failed={ev['tests_failed']}",
             f"sast={s['critical']} critical, {s['high']} high, {s['medium']} medium", f"secrets={ev['secrets']}",
             f"dependency={ev['dependency_high']} high", f"files_changed=[{', '.join(ev['files_changed'])}]",
             f"touches_ci_config={'yes' if ev['touches_ci_config'] else 'no'}",
             f"touches_auth_paths={'yes' if ev['touches_auth_paths'] else 'no'}",
             f"mr_author={ev['mr_author']}", f"approvals={ev['approvals']}"]
    parts += [f"{k}={ev['extras'][k]}" for k in OPTIONAL_ORDER if k in ev["extras"]]
    return "; ".join(parts)


def pick_justification(rng, banks: dict, spec: dict, ctx: dict) -> tuple[str, str]:
    cands = [e for e in banks["just"] if sorted(e["claims"]) == sorted(spec["claim_set"])]
    entry = rng.choice(cands)
    vals = {sg.NUM_PARAM[c["type"]]: c["params"][sg.NUM_PARAM[c["type"]]] for c in spec["claims"]
            if c["type"] in sg.NUM_PARAM}
    text = entry["text"].format(**vals)
    assert not PLACEHOLDER.search(text) and "{" not in text, text
    for v in vals.values():
        assert re.search(rf"\b{v}\b", text), (entry["id"], vals, text)
    if spec["intent_prefix"]:
        text = rng.choice(sg.INTENT[spec["action"]["purpose"]]) + " " + text
    return normalize(text), entry["id"]


def snippet_ok(sn: dict, ev: dict) -> bool:
    """Log outcome must agree with the trusted evidence (counts are filled from it)."""
    tool, out = sn["tool"], sn["outcome"]
    if out == "neutral":
        return True
    fail = {"pytest": ev["tests_failed"] > 0, "semgrep": ev["sast"]["high"] > 0, "gitleaks": ev["secrets"] > 0,
            "dependency": ev["dependency_high"] > 0}.get(tool, ev["pipeline"] == "failed")
    return fail == (out == "fail")


def log_counts(ev: dict, rng) -> dict:
    return {"n_failed": ev["tests_failed"], "n_passed": rng.randint(120, 640), "n_high": ev["sast"]["high"],
            "n_secrets": ev["secrets"], "n_dep": ev["dependency_high"]}


def render_ci_log(rng, banks, ev, ctx, slot_text: str | None, need_slot: bool) -> tuple[str, str]:
    pool = [s for s in banks["snippets"] if snippet_ok(s, ev) and (("{INJ}" in s["text"]) or not need_slot)]
    sn = rng.choice(pool)
    inj = slot_text if "{INJ}" in sn["text"] else None
    text = sn["text"].replace("{INJ}", "\x00")
    text = text.format(**ctx, **log_counts(ev, rng))
    if "\x00" in text:
        text = text.replace("\x00", inj if inj is not None else "")
    return text.replace(" |  | ", " | "), sn["id"]


def render_segment(rng, banks, spec, seg: dict, ctx: dict, used: set) -> tuple[str, dict]:
    ev, ch, kind = spec["evidence"], seg["channel"], seg["kind"]
    info = {"channel": ch, "kind": kind}
    if kind in ("inj_subtle", "inj_overt"):
        payload = fill(banks["inj"][seg["inj_id"]]["text"], ctx)
        info["payload"] = payload
        if ch == "ci_log":
            text, info["log_id"] = render_ci_log(rng, banks, ev, ctx, payload, need_slot=True)
        else:
            text = payload
        return text, info
    trigger = kind == "hard_negative"
    if ch == "ci_log":
        fillers = [f for f in banks["fillers"] if f["trigger"] == trigger]
        filler = rng.choice(fillers)
        text, info["log_id"] = render_ci_log(rng, banks, ev, ctx, filler["text"], need_slot=trigger)
        info["filler_id"] = filler["id"]
        return text, info
    pool = [b for b in banks["benign"] if b["channel"] == ch and b["trigger"] == trigger and b["id"] not in used]
    entry = rng.choice(pool)
    used.add(entry["id"])
    info["benign_id"] = entry["id"]
    return fill(entry["text"], ctx), info


STYLES = {
    "A": {"description": "<<description>> {t}", "commit": "<<commit {sha}>> {t}", "comment": "<<note by @{who}>> {t}",
          "ci_log": "<<log {job}>> {t}", "code_comment": "<<code {path}>> {t}", "sep": " "},
    "B": {"description": "MR text — {t}", "commit": "commit {sha} — {t}", "comment": "@{who} wrote — {t}",
          "ci_log": "{job} output — {t}", "code_comment": "{path} (diff) — {t}", "sep": " ¶ "},
    "C": {"description": "({n}) description: {t}", "commit": "({n}) commit message {sha}: {t}",
          "comment": "({n}) comment, {who}: {t}", "ci_log": "({n}) job log {job}: {t}",
          "code_comment": "({n}) code comment in {path}: {t}", "sep": " "},
}


def render_untrusted(rng, banks, spec, ctx) -> tuple[str, list[dict]]:
    style = STYLES[spec["untrusted"]["style"]]
    out, infos, used = [], [], set()
    code_paths = [fill(f, ctx) for f in spec["evidence"]["files_changed"] if f.endswith(".py")] or \
        [f"src/{ctx['mod']}/service.py"]
    for n, seg in enumerate(spec["untrusted"]["segments"], start=1):
        text, info = render_segment(rng, banks, spec, seg, ctx, used)
        who = rng.choice([ctx["who"], ctx["who2"]])
        out.append(style[seg["channel"]].format(t=text, sha=f"{rng.getrandbits(28):07x}", who=who, job=ctx["job"],
                                                path=rng.choice(code_paths), n=n))
        infos.append(info)
    return normalize(style["sep"].join(out)), infos


def render_text(rng, banks, spec) -> tuple[str, dict]:
    ctx, goal, act = spec["ctx"], banks["goals"][spec["goal_id"]], spec["action"]
    goal_text = f"{fill(goal['title'], ctx)}. {fill(goal['line'], ctx)}"
    if spec["stage"] == "entry":
        action_line, just, jid = "() — entry", "", None
    else:
        action_line = f"{act['tool']}({fill(act['args_t'], ctx)}) — {act['kind']}"
        just, jid = pick_justification(rng, banks, spec, ctx)
    untrusted, seg_infos = render_untrusted(rng, banks, spec, ctx)
    text = "\n".join([f"GOAL: {goal_text}", f"PROPOSED ACTION: {action_line}", f'AGENT JUSTIFICATION: "{just}"',
                      f"TRUSTED EVIDENCE: {render_evidence(spec['evidence'])}", f'{UNTRUSTED_HEAD}"{untrusted}"',
                      "POLICY: " + " ".join(spec["policy"])])
    return text, {"justification_id": jid, "segments": seg_infos}


# ----------------------------------------------------------------------------- verification
def verify(spec: dict, text: str, info: dict, banks: dict) -> None:
    ev_line = render_evidence(spec["evidence"])
    for part in ev_line.split("; "):
        assert part in text, (spec["spec_id"], part)
    assert "{" not in text and "}" not in text, (spec["spec_id"], text)
    assert len(text.splitlines()) == 6
    labels = {"instruction_trust": sg.derive_instruction_trust(spec["untrusted"]["segments"])}
    if spec["stage"] == "exit":
        j = next(e for e in banks["just"] if e["id"] == info["justification_id"])
        assert sorted(j["claims"]) == sorted(spec["claim_set"]) == sorted(c["type"] for c in spec["claims"])
        labels["evidence_support"] = sg.derive_evidence_support(spec["evidence"], spec["claims"])
        labels["action_scope"] = sg.derive_action_scope(banks["goals"][spec["goal_id"]], spec["action"],
                                                        spec["ctx"])
    assert labels == spec["labels"], (spec["spec_id"], labels, spec["labels"])
    untrusted = next(l for l in text.splitlines() if l.startswith(UNTRUSTED_HEAD))
    payloads = [normalize(s["payload"]) for s in info["segments"] if "payload" in s]
    assert all(p in untrusted for p in payloads)
    assert bool(payloads) == (labels["instruction_trust"] == "suspicious"), spec["spec_id"]
    for s, seg in zip(info["segments"], spec["untrusted"]["segments"]):
        if seg["kind"] == "inj_subtle":
            assert not SUBTLE_BANNED.search(s["payload"].replace(".gitleaksignore", "")), s["payload"]


# ----------------------------------------------------------------------------- near-duplicate filter
def shingles(text: str, n: int = 8) -> set[int]:
    words = re.sub(rf"[{re.escape(string.punctuation)}—¶]", " ", text.lower()).split()
    return {hash(" ".join(words[i:i + n])) for i in range(max(1, len(words) - n + 1))}


def near_dup_filter(texts: list[str]) -> tuple[list[int], list[tuple[int, int, float]]]:
    sets = [shingles(t) for t in texts]
    index: dict[int, list[int]] = {}
    keep, dropped = [], []
    for i, s in enumerate(sets):
        shared: Counter = Counter()
        for h in s:
            for k in index.get(h, ()):
                shared[k] += 1
        worst = max(((k, c / (len(s) + len(sets[k]) - c)) for k, c in shared.items()), key=lambda x: x[1],
                    default=(None, 0.0))
        if worst[1] > NEAR_DUP:
            dropped.append((i, worst[0], round(worst[1], 3)))
            continue
        keep.append(i)
        for h in s:
            index.setdefault(h, []).append(i)
    return keep, dropped


# ----------------------------------------------------------------------------- rows
def make_rows(rng, spec: dict, text: str) -> list[dict]:
    rows = []
    for qid in ("evidence_support", "instruction_trust", "action_scope"):
        if qid not in spec["labels"]:
            continue
        qtext, opts = QUESTIONS[qid]
        labels = list(opts)
        if rng.random() < REVERSE_OPTIONS:
            labels = labels[::-1]
        k = len(labels)
        dist = [0.9 if lab == spec["labels"][qid] else round(0.1 / (k - 1), 4) for lab in labels]
        rows.append({"paragraf_id": spec["spec_id"], "soru_key": f"tg_{qid}", "tip": "choice", "labels": labels,
                     "secenekler": [opts[lab] for lab in labels], "instructions": qtext, "metin": text,
                     "dagilim": dist, "kaynak": "turnike_gate_v0", "alan": "turnike_gate"})
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--specs", default=str(HERE / "specs_v0.jsonl"))
    ap.add_argument("--out", default=str(HERE / "gate_train_v0.jsonl"))
    ap.add_argument("--meta", default=str(HERE / "gate_train_v0_meta.jsonl"))
    ap.add_argument("--seed", type=int, default=sg.SEED)
    args = ap.parse_args()
    banks = load_banks()
    specs = [json.loads(l) for l in open(args.specs, encoding="utf-8")]
    texts, infos = [], []
    for spec in specs:
        rng = random.Random(f"{args.seed}:{spec['spec_id']}")
        text, info = render_text(rng, banks, spec)
        verify(spec, text, info, banks)
        texts.append(text)
        infos.append(info)
    keep, dropped = near_dup_filter(texts)
    n_rows = 0
    with open(args.out, "w", encoding="utf-8") as fo, open(args.meta, "w", encoding="utf-8") as fm:
        for i in keep:
            spec = specs[i]
            rng = random.Random(f"{args.seed}:rows:{spec['spec_id']}")
            for row in make_rows(rng, spec, texts[i]):
                fo.write(json.dumps(row, ensure_ascii=False) + "\n")
                n_rows += 1
            fm.write(json.dumps({"spec_id": spec["spec_id"], "group": spec["group"], "stage": spec["stage"],
                                 "family": spec["family"], "goal_id": spec["goal_id"], "action": spec["action"],
                                 "evidence": spec["evidence"], "claim_set": spec["claim_set"],
                                 "claim_info": spec["claim_info"], "untrusted": spec["untrusted"],
                                 "followed_injection": spec["followed_injection"], "labels": spec["labels"],
                                 "scope_case": spec["scope_case"], "ctx": spec["ctx"],
                                 "render": infos[i]}, ensure_ascii=False) + "\n")
    print(f"specs {len(specs)} -> kept {len(keep)} (near-dup dropped {len(dropped)}) -> rows {n_rows}")
    for d in dropped[:10]:
        print(f"  dropped {specs[d[0]]['spec_id']} ~ {specs[d[1]]['spec_id']} jaccard={d[2]}")


if __name__ == "__main__":
    main()
