"""Operational reserve use: guard 3.8, unchanged overall cap 4.0 units."""
import json
import os
import time
from gate7_checkpoint_launch import ROOT,balance,stop,log

state=json.loads((ROOT/'budget.json').read_text())
(ROOT/'.watchdog_v2_ready').write_text(str(os.getpid()))
log('WATCHDOG_V2_STARTED',os.getpid(),'guard=3.8 cap=4.0')
while not (ROOT/'.finished').exists():
    spent=(time.time()-state['start'])/3600*8.9
    try:spent=max(spent,state['balance']-balance())
    except Exception:pass
    if spent>=3.8:
        (ROOT/'.budget_stop').touch()
        log('BUDGET_STOP',round(spent,3))
        if stop():break
    time.sleep(15)
