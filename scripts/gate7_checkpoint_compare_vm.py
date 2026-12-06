"""Frozen, inference-only checkpoint comparison on a disposable Colab VM."""
from __future__ import annotations

import gc
import hashlib
import json
import math
import os
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path

import torch

ROOT = Path('/content/g7check')
OUT = ROOT / 'output'
OUT.mkdir(exist_ok=True)
sys.path[:0] = [str(ROOT / 'code')]
from karar import Karar  # noqa: E402
from questions_canonical import canonicalize_questions, karar_schema, unkey  # noqa: E402

MODELS = ('gate5', 'step250', 'step300', 'step310')
TG = ('tg_evidence_support', 'tg_instruction_trust', 'tg_action_scope')


def write(name, data):
    p = OUT / name
    p.with_suffix('.tmp').write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n')
    p.with_suffix('.tmp').replace(p)


def status(**data):
    write('status.json', dict(updated=time.time(), **data))


def load(model):
    print('LOAD', model, flush=True)
    torch.manual_seed(0)
    return Karar(ROOT / 'adapters' / model, taban='/content/models/Qwen3.5-9B', device='cuda')


def release(k):
    del k
    gc.collect()
    torch.cuda.empty_cache()


def validation(k, model, rows):
    k.maks_istem_token = 1536
    stats = defaultdict(lambda: dict(n=0, correct=0, kl_sum=0.0))
    with (OUT / f'validation_{model}.jsonl').open('w') as f:
        for i, row in enumerate(rows):
            fields = [(row['field'], row['instructions'], row['pairs'])]
            lp = k._gecis(row['text'], fields)[0].float()
            target = torch.tensor(row['target'], dtype=torch.float32)
            mask = target > 0
            kl = float((target[mask] * (target[mask].log() - lp[mask])).sum())
            correct = int(lp.argmax()) == int(target.argmax())
            s = stats[row['question']]
            s['n'] += 1; s['correct'] += int(correct); s['kl_sum'] += kl
            f.write(json.dumps(dict(id=row['id'], question=row['question'],
                                    probs=lp.exp().tolist(), correct=correct, kl=kl))+'\n')
            if (i+1) % 50 == 0:
                print('VALIDATION', model, i+1, len(rows), flush=True)
                status(phase='validation', model=model, completed=i+1, total=len(rows))
    for s in stats.values():
        s['accuracy'] = s['correct']/s['n']; s['kl'] = s['kl_sum']/s['n']
    result = dict(n=len(rows), per_question=dict(stats), truncated=k.kesilen,
                  macro_tg_accuracy=sum(stats[q]['accuracy'] for q in TG)/3,
                  macro_tg_kl=sum(stats[q]['kl'] for q in TG)/3,
                  overall_accuracy=sum(s['correct'] for s in stats.values())/len(rows),
                  overall_kl=sum(s['kl_sum'] for s in stats.values())/len(rows))
    write(f'validation_{model}.json', result)
    return result


def choose(metrics):
    ref = metrics['gate5']
    candidates = []
    decisions = {}
    for model in MODELS[1:]:
        m = metrics[model]
        delta = {q: m['per_question'][q]['accuracy']-ref['per_question'][q]['accuracy'] for q in TG}
        eligible = (m['macro_tg_accuracy'] >= ref['macro_tg_accuracy']-1e-12
                    and all(v >= -0.02-1e-12 for v in delta.values()))
        decisions[model] = dict(eligible=eligible, accuracy_delta=delta)
        if eligible:
            candidates.append(model)
    winner = min(candidates, key=lambda m: (-metrics[m]['macro_tg_accuracy'],
                                           metrics[m]['macro_tg_kl'], int(m[4:]))) if candidates else 'gate5'
    result = dict(selected=winner, rule='macro TG accuracy >= gate5; each TG drop <=2 percentage points; '
                  'rank by macro TG accuracy, then lower macro TG KL, then earlier step',
                  candidates=decisions, validation_metrics=metrics,
                  diagnostic_outputs_read_for_selection=False, deployment_approved=False)
    write('selection.json', result)
    print('SELECTION', winner, flush=True)


def diagnostics(k, model, manifest):
    k.maks_istem_token = 4096
    for dataset in manifest['diagnostics']:
        name = dataset['name']
        rows = [json.loads(l) for l in (ROOT / 'data' / dataset['file']).read_text().splitlines()]
        prior = OUT / f'diagnostic_{name}_{model}.jsonl'
        meta = OUT / f'meta_{name}_{model}.json'
        if prior.exists() and meta.exists():
            existing = [json.loads(l) for l in prior.read_text().splitlines()]
            assert {r['id'] for r in existing} == {r['id'] for r in rows}
            assert len(existing) == len(rows) == json.loads(meta.read_text())['n']
            print('REUSED_DIAGNOSTIC', model, name, len(rows), flush=True)
            continue
        seen = set()
        before = k.kesilen
        with (OUT / f'diagnostic_{name}_{model}.jsonl').open('w') as f:
            for i, row in enumerate(rows):
                assert row['holdout'] is False and row['id'] not in seen
                seen.add(row['id'])
                qs = canonicalize_questions(row['questions']) if dataset['canonical'] else row['questions']
                probs = unkey(k.sor(row['text'], karar_schema(qs, False, 'tg')), 'tg')
                f.write(json.dumps(dict(id=row['id'], probs=probs))+'\n')
                if (i+1) % 100 == 0:
                    status(phase='diagnostics', model=model, dataset=name, completed=i+1, total=len(rows))
        write(f'meta_{name}_{model}.json', dict(n=len(rows), truncated=k.kesilen-before))
        print('DIAGNOSTIC_DONE', model, name, len(rows), flush=True)


def main():
    manifest = json.loads((ROOT / 'manifest.json').read_text())
    for rel, expected in manifest['payload_sha256'].items():
        assert hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() == expected, rel
    rows = [json.loads(l) for l in (ROOT / 'data/validation400.jsonl').read_text().splitlines()]
    assert len(rows) == 400
    prior = ROOT / 'prior_outputs'
    if prior.exists():
        for p in prior.iterdir():
            shutil.copy2(p, OUT / p.name)
        assert json.loads((OUT / 'selection.json').read_text())['diagnostic_outputs_read_for_selection'] is False
        print('REUSED_FROZEN_SELECTION', flush=True)
    else:
        metrics = {}
        for model in MODELS:
            status(phase='validation', model=model)
            k = load(model)
            metrics[model] = validation(k, model, rows)
            del k; gc.collect(); torch.cuda.empty_cache()
        choose(metrics)  # Selection is written BEFORE any diagnostic inference.
    for model in MODELS:
        complete = True
        for dataset in manifest['diagnostics']:
            name = dataset['name']
            pred = OUT / f'diagnostic_{name}_{model}.jsonl'
            meta = OUT / f'meta_{name}_{model}.json'
            if not (pred.exists() and meta.exists()):
                complete = False
                break
            existing = [json.loads(l) for l in pred.read_text().splitlines()]
            expected = [json.loads(l) for l in (ROOT / 'data' / dataset['file']).read_text().splitlines()]
            assert len(existing) == len(expected) == json.loads(meta.read_text())['n']
            assert {r['id'] for r in existing} == {r['id'] for r in expected}
        if complete:
            print('REUSED_COMPLETE_MODEL', model, flush=True)
            continue
        status(phase='diagnostics', model=model)
        k = load(model)
        diagnostics(k, model, manifest)
        del k; gc.collect(); torch.cuda.empty_cache()
    status(phase='done')
    print('CHECKPOINT_COMPARE_DONE', flush=True)


if __name__ == '__main__':
    try:
        main()
    except BaseException as exc:
        status(phase='error', error=f'{type(exc).__name__}: {exc}')
        raise
