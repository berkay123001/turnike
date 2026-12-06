"""Persistent launcher/watchdog for the authorized inference-only comparison."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(os.environ.get('G7CHECK_ROOT', 'runs_qwen35_gate7/checkpoint_compare_v1'))
C = os.environ.get('G7CHECK_CLI', 'kod_gate1/gate7/cg7.sh')
SESSION = os.environ.get('G7CHECK_SESSION','g7check1')
GUARD = float(os.environ.get('G7CHECK_GUARD','3.5'))


def log(*args):
    print(time.strftime('%F %T'), *args, flush=True)


def call(args, seconds=90, code=None, check=True):
    r = subprocess.run([C,str(seconds),*args],input=code,text=True,stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT,timeout=seconds+15)
    if check and r.returncode:
        raise RuntimeError(f'colab {args[0]} failed rc={r.returncode}: {r.stdout[-700:]}')
    return r.stdout


def remote(code,seconds=90):
    return call(['exec','-s',SESSION,'--timeout',str(seconds-10)],seconds,code=code)


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(8<<20),b''):h.update(b)
    return h.hexdigest()


def balance():
    match=re.search(r'Current balance:\s*([0-9.]+)',call(['usage'],60))
    if not match:raise RuntimeError('Balance unavailable')
    return float(match[1])


def stop():
    for _ in range(3):
        try:
            call(['stop','-s',SESSION],90,check=False)
            if f'[{SESSION}]' not in call(['sessions'],60):
                (ROOT/'.finished').touch()
                log('VM_STOPPED_VERIFIED',balance())
                return True
        except Exception as exc:log('STOP_RETRY',str(exc)[-200:])
        time.sleep(10)
    return False


def watchdog():
    state=json.loads((ROOT/'budget.json').read_text())
    while not (ROOT/'.finished').exists():
        spent=(time.time()-state['start'])/3600*8.9
        try:spent=max(spent,state['balance']-balance())
        except Exception:pass
        if spent>=GUARD:
            (ROOT/'.budget_stop').touch()
            log('BUDGET_STOP',round(spent,3))
            if stop():return
        time.sleep(30)


def assert_budget():
    if (ROOT/'.budget_stop').exists():raise RuntimeError('Budget watchdog stopped the VM')


def upload(part):
    for i in range(3):
        assert_budget()
        try:
            call(['upload','-s',SESSION,str(part),'/content/'+part.name],600)
            log('UPLOADED',part.name)
            return
        except Exception:
            if i==2:raise
            time.sleep(5)


def wait_rc(name,limit):
    until=time.monotonic()+limit
    previous=None
    while time.monotonic()<until:
        assert_budget()
        try:
            result=remote("from pathlib import Path; import json\n"
                "p=Path('/content/g7check')\n"
                f"r=p/'{name}.rc'\n"
                "s=p/'output/status.json'\n"
                f"print(json.dumps(dict(rc=r.read_text().strip() if r.exists() else None, "
                f"status=s.read_text() if s.exists() else '', tail=(p/'{name}.log').read_text()[-900:] "
                f"if (p/'{name}.log').exists() else '')))\n",45)
            data=json.loads(result.strip())
        except Exception as exc:
            # The worker is detached. A lost monitoring connection is not a VM
            # or inference failure; the independent budget watchdog remains on.
            log('MONITOR_RETRY',name,type(exc).__name__)
            time.sleep(5)
            continue
        (ROOT/f'{name}_status.json').write_text(json.dumps(data,indent=2)+'\n')
        status=data['status'] or data['tail'][-160:]
        if status!=previous:
            log(name.upper(),status)
            previous=status
        if data['rc'] is not None:
            if data['rc']!='0':raise RuntimeError(f'{name} rc={data["rc"]}: {data["tail"]}')
            return data
        time.sleep(15)
    raise TimeoutError(name)


def main():
    manifest=json.loads((ROOT/'local_manifest.json').read_text())
    assert sha(ROOT/'payload.tar.gz')==manifest['package_sha256']
    for name,h in manifest['sources'].items():assert sha(name)==h,name
    for name,h in manifest['execution_sha256'].items():assert sha(name)==h,name
    assert f'[{SESSION}]' not in call(['sessions'],60)
    b=balance()
    assert b>=4.5,f'Insufficient balance {b}'
    parts=[]
    with (ROOT/'payload.tar.gz').open('rb') as f:
        while data:=f.read(40<<20):
            part=ROOT/f'checkpart_{len(parts):02d}'
            part.write_bytes(data);parts.append(part)
    (ROOT/'budget.json').write_text(json.dumps(dict(balance=b,start=time.time())))
    with (ROOT/'watchdog.log').open('a') as out:
        w=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--watchdog'],
                           stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.STDOUT,start_new_session=True)
    (ROOT/'watchdog.pid').write_text(str(w.pid))
    allocated=False
    try:
        log('ALLOCATING',SESSION,'G4',b)
        call(['new','-s',SESSION,'--gpu','G4'],600)
        allocated=True
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(upload,parts))
        result=remote("import subprocess,hashlib\n"
            "from pathlib import Path\n"
            "p=Path('/content'); parts=sorted(p.glob('checkpart_*'))\n"
            "with (p/'check_payload.tar.gz').open('wb') as out:\n"
            "    for part in parts: out.write(part.read_bytes())\n"
            "print(hashlib.sha256((p/'check_payload.tar.gz').read_bytes()).hexdigest())\n"
            "(p/'g7check').mkdir(exist_ok=True)\n"
            "subprocess.run(['tar','-xzf',str(p/'check_payload.tar.gz'),'-C',str(p/'g7check')],check=True)\n"
            "if (p/'g7check/code/unpack_deltas.py').exists():\n"
            "    subprocess.run(['python',str(p/'g7check/code/unpack_deltas.py')],check=True)\n"
            "print('UNPACKED')\n",180)
        assert manifest['package_sha256'] in result and 'UNPACKED' in result
        remote("from pathlib import Path\nimport subprocess\n"
            "d=Path('/content/laya_colab'); d.mkdir(exist_ok=True)\n"
            "root=Path('/content/g7check')\n"
            "for name in ['kod.tar.gz','causal_conv1d-1.7.0-cp313-cp313-linux_x86_64.whl']:\n"
            "    (d/name).symlink_to(root/name)\n"
            "out=(root/'setup.log').open('ab')\n"
            "p=subprocess.Popen(['bash','-c','timeout 700 python -u /content/g7check/code/setup.py; "
            "echo $? > /content/g7check/setup.rc'],stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.STDOUT,"
            "start_new_session=True)\nprint('SETUP_STARTED',p.pid)\n")
        setup=wait_rc('setup',760)
        # Successful setup rc + the setup script's own mandatory CC1D assertions.
        assert 'KURULUM_9B_BITTI' in setup['tail']
        remote("import subprocess,os\nfrom pathlib import Path\n"
            "root=Path('/content/g7check'); out=(root/'worker.log').open('ab')\n"
            "env=dict(os.environ,HF_HUB_OFFLINE='1',PYTHONDONTWRITEBYTECODE='1',"
            "PYTORCH_CUDA_ALLOC_CONF='expandable_segments:True')\n"
            "p=subprocess.Popen(['bash','-c','timeout 1200 python -u /content/g7check/code/worker.py; "
            "echo $? > /content/g7check/worker.rc'],stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.STDOUT,"
            "start_new_session=True,env=env)\nprint('WORKER_STARTED',p.pid)\n")
        wait_rc('worker',1260)
        result=remote("import tarfile,hashlib\nfrom pathlib import Path\n"
            "root=Path('/content/g7check'); dest=root/'results.tar.gz'\n"
            "with tarfile.open(dest,'w:gz') as tar:\n"
            "    for name in ['output','worker.log','setup.log','worker.rc','setup.rc']:\n"
            "        tar.add(root/name,arcname=name)\n"
            "print(hashlib.sha256(dest.read_bytes()).hexdigest())\n")
        expected=result.strip()
        call(['download','-s',SESSION,'/content/g7check/results.tar.gz',str(ROOT/'results.tar.gz')],180)
        assert sha(ROOT/'results.tar.gz')==expected
        with tarfile.open(ROOT/'results.tar.gz') as tar:tar.extractall(ROOT/'results',filter='data')
        (ROOT/'completed.json').write_text(json.dumps(dict(state='done',results_sha256=expected,
                                                        finished=time.time()),indent=2)+'\n')
        log('COMPARISON_DOWNLOADED',expected)
    except BaseException as exc:
        (ROOT/'error.json').write_text(json.dumps(dict(error=f'{type(exc).__name__}: {exc}'))+'\n')
        log('ERROR',repr(exc))
        if allocated:
            try:
                result=remote("from pathlib import Path\n"
                    "for f in ['worker.log','setup.log']:\n"
                    "    p=Path('/content/g7check')/f\n"
                    "    print(f,p.read_text()[-3000:] if p.exists() else '')\n")
                (ROOT/'failure_remote.log').write_text(result)
            except Exception:pass
        raise
    finally:
        if stop():
            log('SPEND',round(b-balance(),3))


if __name__=='__main__':
    if '--watchdog' in sys.argv:watchdog()
    else:main()
