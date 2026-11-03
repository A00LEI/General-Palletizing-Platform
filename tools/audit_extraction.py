"""Read-only source verification and portable test migration inventory."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess

ROOT=Path(__file__).resolve().parents[1]

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def load(p):return json.loads(p.read_text(encoding='utf8'))
def save(p,value):
    p.resolve().relative_to(ROOT)
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf8')

def tests(folder):
    result={}
    for path in folder.glob('test_*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf8'))):
            if isinstance(node,ast.FunctionDef) and node.name.startswith('test_'):
                result[path.name+'::'+node.name]=node.lineno
    return result

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--source',type=Path,required=True);args=parser.parse_args()
    snapshot=load(ROOT/'runtime/extraction/source_manifest.json')
    supplements=load(ROOT/'runtime/extraction/supplementary_manifest.json')
    frozen=dict(snapshot['files'])
    for name,digest in supplements.items():
        if name in frozen and frozen[name]!=digest:
            raise RuntimeError('Conflicting source snapshots: '+name)
        frozen[name]=digest
    changed=[name for name,digest in frozen.items()
        if not (args.source/name).is_file() or sha(args.source/name)!=digest]
    env=dict(os.environ,GIT_OPTIONAL_LOCKS='0')
    status=subprocess.check_output(['git','-c','core.fsmonitor=false','status','--porcelain=v1','-uall'],cwd=args.source,env=env)
    status_unchanged=status==(ROOT/'runtime/extraction/git_status.txt').read_bytes()
    data=dict(date='2026-11-03',frozen_files_checked=len(frozen),changed_files=changed,
        git_status_unchanged=status_unchanged,source_unchanged=not changed and status_unchanged)
    save(ROOT/'docs/acceptance/source_verification.json',data)
    old=tests(ROOT/'runtime/extraction/source/tests');new=tests(ROOT/'tests')
    save(ROOT/'docs/acceptance/test_inventory.json',dict(retained_test_functions=len(old.keys()&new.keys()),
        removed_or_renamed=sorted(old.keys()-new.keys()),new_or_renamed=sorted(new.keys()-old.keys()),
        rationale='Project/device/packaging tests excluded; generic service/UI tests split or replaced; source fixtures anonymized without weakening geometry assertions.'))
    print(json.dumps(data))
    if not data['source_unchanged']:raise SystemExit(1)

if __name__=='__main__':main()
