"""Exercise the frozen selection function without loading models or GPU code."""
import ast
from copy import deepcopy
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]/'scripts/gate7_checkpoint_compare_vm.py'
TG = ('tg_evidence_support','tg_instruction_trust','tg_action_scope')


def selection(metrics):
    tree=ast.parse(SOURCE.read_text())
    choose=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='choose')
    outputs={}
    scope={'TG':TG,'MODELS':('gate5','step250','step300','step310'),
           'write':lambda name,data: outputs.update({name:data})}
    exec(compile(ast.Module(body=[choose],type_ignores=[]),str(SOURCE),'exec'),scope)
    scope['choose'](metrics)
    return outputs['selection.json']


def metrics():
    m={'per_question':{q:{'accuracy':0.9} for q in TG},
       'macro_tg_accuracy':0.9,'macro_tg_kl':0.1}
    return {name:deepcopy(m) for name in ('gate5','step250','step300','step310')}


def test_tie_prefers_earlier_checkpoint():
    assert selection(metrics())['selected']=='step250'


def test_better_macro_with_severe_question_regression_is_ineligible():
    m=metrics()
    m['step310']['macro_tg_accuracy']=0.95
    m['step310']['per_question'][TG[0]]['accuracy']=0.87
    r=selection(m)
    assert not r['candidates']['step310']['eligible']
    assert r['selected']=='step250'


def test_no_eligible_checkpoint_keeps_gate5():
    m=metrics()
    for k in ('step250','step300','step310'):m[k]['macro_tg_accuracy']=0.899
    assert selection(m)['selected']=='gate5'


def test_exact_two_point_loss_is_allowed():
    m=metrics()
    m['step310']['per_question'][TG[0]]['accuracy']=0.88
    m['step310']['macro_tg_accuracy']=0.91
    assert selection(m)['selected']=='step310'


def test_lower_kl_breaks_accuracy_tie():
    m=metrics();m['step300']['macro_tg_kl']=0.09
    assert selection(m)['selected']=='step300'


def test_diagnostic_results_never_authorize_deployment():
    r=selection(metrics())
    assert r['diagnostic_outputs_read_for_selection'] is False
    assert r['deployment_approved'] is False
