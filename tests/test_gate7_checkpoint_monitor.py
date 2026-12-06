"""A monitoring connection failure must not stop detached inference."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace

def test_connection_loss_is_retried(tmp_path):
    source=Path(__file__).resolve().parents[1]/'scripts/gate7_checkpoint_launch.py'
    tree=ast.parse(source.read_text())
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='wait_rc')
    responses=iter([RuntimeError('Connection was lost.'),json.dumps(dict(rc='0',status='done',tail='ok'))])
    calls=[]
    def remote(*args):
        calls.append(args)
        response=next(responses)
        if isinstance(response,Exception):raise response
        return response
    scope=dict(ROOT=tmp_path,json=json,remote=remote,assert_budget=lambda:None,log=lambda *a:None,
               time=SimpleNamespace(monotonic=lambda:0,sleep=lambda _:None))
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'),scope)
    result=scope['wait_rc']('worker',1)
    assert result['rc']=='0' and len(calls)==2
