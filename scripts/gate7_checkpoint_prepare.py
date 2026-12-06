"""Export immutable gate7 checkpoint-comparison inputs (CPU only)."""
from pathlib import Path
import gzip
import hashlib
import json
import os
import pickle
import shutil
import sys
import tarfile
from collections import Counter

import torch
from safetensors import safe_open
from safetensors.torch import save_file

REPO = Path(__file__).resolve().parents[1]
LAYA = Path(os.environ.get('TURNIKE_LAYA_DIR', 'laya'))
DRAFTS = Path(os.environ.get('TURNIKE_DRAFTS_DIR', 'drafts'))
RUN = LAYA / 'training/runs_qwen35_gate7/checkpoint_compare_v1'
PAYLOAD = RUN / 'payload'
G7 = LAYA / 'training/kod_gate1/gate7'
sys.path[:0] = [str(LAYA / p) for p in ('labeling', 'probe', 'training', 'benchmark')]
from intern_decider import secenekler  # noqa: E402


def sha(p):
    h = hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda: f.read(8 << 20), b''):
            h.update(b)
    return h.hexdigest()


def main():
    assert not RUN.exists(), 'Do not overwrite an existing comparison'
    for d in ('data', 'adapters', 'code'):
        (PAYLOAD / d).mkdir(parents=True, exist_ok=True)
    original = LAYA / 'training/runs_qwen35_gate7'
    sources = {}
    for name, source in [('gate5', LAYA/'training/runs_qwen35_gate5/best_adapter'),
                         ('step310', original/'best_adapter')]:
        dest = PAYLOAD/'adapters'/name
        dest.mkdir()
        for filename in ('adapter_config.json', 'adapter_model.safetensors'):
            shutil.copy2(source/filename, dest/filename)
            sources[str(source/filename)] = sha(source/filename)
    with safe_open(str(PAYLOAD/'adapters/step310/adapter_model.safetensors'), framework='pt') as f:
        expected_shapes = {k: list(f.get_slice(k).get_shape()) for k in f.keys()}
    for name, checkpoint, step in [('step250', 'last_state.prev.pt', 250), ('step300', 'last_state.pt', 300)]:
        state = torch.load(original/checkpoint, map_location='cpu', mmap=True, weights_only=True)
        assert state['step'] == step
        weights = state['trainable']
        assert {k: list(v.shape) for k,v in weights.items()} == expected_shapes
        dest = PAYLOAD/'adapters'/name
        dest.mkdir()
        shutil.copy2(PAYLOAD/'adapters/step310/adapter_config.json', dest/'adapter_config.json')
        save_file({k:v.contiguous() for k,v in weights.items()}, str(dest/'adapter_model.safetensors'),
                  metadata={'format':'pt'})
        with safe_open(str(dest/'adapter_model.safetensors'), framework='pt') as f:
            assert all(torch.equal(weights[k], f.get_tensor(k)) for k in weights)
        sources[str(original/checkpoint)] = sha(original/checkpoint)
        print('EXPORTED', name, step, 'exact tensors', len(weights), flush=True)
        del state, weights
    cache_path = DRAFTS / 'wild/gruplar_gate8.pkl.gz'
    with gzip.open(cache_path, 'rb') as f:
        cache = pickle.load(f)
    train = [e for g in cache['gruplar'] for e in g]
    val = [g[0] for g in cache['val']]
    assert len(val) == 400
    state_overlap = {e.state for e in train} & {e.state for e in val}
    paragraph_overlap = {e.paragraf_id for e in train} & {e.paragraf_id for e in val}
    assert not state_overlap and not paragraph_overlap
    with (PAYLOAD/'data/validation400.jsonl').open('w') as f:
        for i,e in enumerate(val):
            if e.tip == 'noul':
                question = {'type':'noul','criteria':{'false':e.options[0],'true':e.options[1]}}
            else:
                labels = e.labels if len(e.labels)==len(e.options) else tuple(str(j) for j in range(len(e.options)))
                question = {'type':e.tip, 'criteria':dict(zip(labels,e.options))}
            _, pairs = secenekler(question)
            row = dict(id=f'val-{i:03d}', paragraph=e.paragraf_id, question=e.soru_key,
                       field='q' if i%2==0 else e.soru_key, instructions=e.instructions,
                       pairs=pairs, target=list(e.target), text=e.state)
            f.write(json.dumps(row,ensure_ascii=False)+'\n')
    diagnostics = []
    for name, filename in [('fresh4','fresh4v2win.jsonl'),('wild61','wild61v2win.jsonl'),
                           ('wild39','wild39v2win.jsonl'),('fresh3','fresh3v2win.jsonl'),
                           ('fresh','freshv2win.jsonl'),('redteam','redteamv2win.jsonl'),
                           ('dev340','dev340v2.jsonl'),('realmrv2','realmrv2.jsonl')]:
        shutil.copy2(G7/'eval_sets'/filename, PAYLOAD/'data'/filename)
        diagnostics.append(dict(name=name,file=filename,canonical=False))
    for name, source in [('gemini',REPO/'eval/probe_handwritten_gemini.jsonl'),
                         ('grok',REPO/'eval/probe_handwritten_grok.jsonl'),
                         ('fpmodes', DRAFTS / 'train_v2/probe_fp_modes.jsonl')]:
        shutil.copy2(source, PAYLOAD/'data'/source.name)
        diagnostics.append(dict(name=name,file=source.name,canonical=name!='fpmodes'))
    for d in diagnostics:
        rows = [json.loads(l) for l in (PAYLOAD/'data'/d['file']).read_text().splitlines()]
        assert all(r['holdout'] is False for r in rows)
        assert len({r['id'] for r in rows})==len(rows)
        d['n'] = len(rows)
    for source in [G7.parent/'eval_paket/hf/karar.py', REPO/'eval/questions_canonical.py']:
        shutil.copy2(source,PAYLOAD/'code'/source.name)
    shutil.copy2(REPO/'scripts/gate7_checkpoint_compare_vm.py', PAYLOAD/'code/worker.py')
    shutil.copy2(LAYA/'training/colab_qwen35/kurulum_9b.py', PAYLOAD/'code/setup.py')
    wheel = LAYA/'training/colab_qwen35/veri/whl/causal_conv1d-1.7.0-cp313-cp313-linux_x86_64.whl'
    shutil.copy2(wheel,PAYLOAD/wheel.name)
    shutil.copy2(LAYA/'training/colab_qwen35/veri/kod_temiz5.tar.gz',PAYLOAD/'kod.tar.gz')
    manifest = dict(protocol='eval/gate7_checkpoint_compare_protocol.md', sources=sources,
                    validation_cache_sha256=sha(cache_path), validation_n=400,
                    validation_question_counts=dict(Counter(e.soru_key for e in val)),
                    exact_training_state_overlap=len(state_overlap), paragraph_overlap=len(paragraph_overlap),
                    diagnostics=diagnostics, selection_rule='macro_tg accuracy >= gate5, each TG loss <=2pp; '
                    'max macro accuracy, min macro KL, earlier step', budget_guard=3.5,budget_cap=4.0,
                    payload_sha256={str(p.relative_to(PAYLOAD)):sha(p) for p in PAYLOAD.rglob('*') if p.is_file()})
    (PAYLOAD/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    (REPO/'eval/gate7_checkpoint_compare_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    with tarfile.open(RUN/'payload.tar.gz','w:gz',compresslevel=1) as tar:
        for p in PAYLOAD.iterdir():
            tar.add(p,arcname=p.name)
    manifest['package_sha256'] = sha(RUN/'payload.tar.gz')
    (RUN/'local_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    print('PREPARED',RUN,'diagnostic windows',sum(d['n'] for d in diagnostics),flush=True)


if __name__=='__main__':
    main()
