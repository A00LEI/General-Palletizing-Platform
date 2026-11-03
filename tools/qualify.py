"""Paired, unlimited eight-order extraction qualification. Append-only runs."""
import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
FIX=ROOT/'tests/fixtures/accepted'
OUT=ROOT/'runtime/qualification'

def read(p):return json.loads(p.read_text(encoding='utf8'))
def save(p,data):
    p.parent.mkdir(parents=True,exist_ok=True)
    if p.exists():raise RuntimeError('Refuse to overwrite evidence: '+str(p))
    p.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf8')

def geometry(result):
    return [[(b.order_id,b.box_index,b.sequence,b.origin,(b.length,b.width,b.height),
        b.rotation_z_deg,b.transition_pose,b.placement_pose,b.support_ratio,b.load_path_support_ratio)
        for b in plan.placements] for plan in result.pallets]

def child(case,variant,run):
    source=ROOT/('runtime/extraction/source/algorithm/src' if variant=='baseline' else 'algorithm/src')
    sys.path.insert(0,str(source))
    # Baseline reader is copied, pure-Python and evaluated only in this sandbox.
    sys.path.insert(1,str(ROOT/'runtime/extraction/source/viewer/src'))
    from palletizing_algorithm import parse_plan_request,plan_order,validate_result,result_to_contract,quality as q
    from palletizing_algorithm import structural as s
    from palletizing_viewer.result_adapter import packing_result_from_contract as load
    request=read(FIX/case/'input.json')
    pallet,orders,settings,tool=parse_plan_request(request)
    assert settings.time_limit_seconds is settings.max_search_nodes is None
    assert settings.strict_construction_height
    start=time.perf_counter()
    result=plan_order(pallet,orders,settings=settings,gripper=tool)
    elapsed=time.perf_counter()-start
    errors=validate_result(result)
    assert not errors,errors
    assert not q.check_floor(result)
    assert all(s.open_entry_certificate(p,tool) for p in result.pallets)
    accepted=load(FIX/case/'accepted.json')
    assert not validate_result(accepted)
    quality=q.score(result)[:-1]
    dest=OUT/f'{case}_{variant}_{run}'
    save(dest/'result.json',result_to_contract(result))
    metrics=dict(case=case,variant=variant,run=run,seconds=elapsed,
        boxes=result.box_count,pallets=result.pallet_count,heights=[p.used_height for p in result.pallets],
        quality=quality,accepted_quality=q.score(accepted)[:-1],
        accepted_quality_pass=quality<=q.score(accepted)[:-1],
        geometry_sha256=hashlib.sha256(json.dumps(geometry(result),ensure_ascii=False).encode()).hexdigest(),
        accepted_geometry_sha256=hashlib.sha256(json.dumps(geometry(accepted),ensure_ascii=False).encode()).hexdigest(),
        settings=asdict(settings),gripper=tool.to_dict(),hard_errors=errors,
        min_support=min(b.support_ratio for p in result.pallets for b in p.placements),
        min_chain_support=min(b.load_path_support_ratio for p in result.pallets for b in p.placements))
    save(dest/'metrics.json',metrics)
    print(json.dumps({k:metrics[k] for k in ('case','variant','seconds','heights','accepted_quality_pass')}),flush=True)

def suite(rounds):
    manifest=read(FIX/'manifest.json')
    env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1',PYTHONIOENCODING='utf-8',PYTHONHASHSEED='0',
        PALLETIZING_PLATFORM_ROOT=str(ROOT),TEMP=str(ROOT/'runtime/temp'),TMP=str(ROOT/'runtime/temp'))
    for n in range(1,rounds+1):
        for case in manifest['cases']:
            for variant in (('baseline','candidate') if n%2 else ('candidate','baseline')):
                if (OUT/f'{case}_{variant}_{n}/metrics.json').is_file():continue
                subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),'--child',case,variant,str(n)],cwd=ROOT,env=env,check=True)
    rows=[]
    for case in manifest['cases']:
        before=[read(OUT/f'{case}_baseline_{n}/metrics.json') for n in range(1,rounds+1)]
        after=[read(OUT/f'{case}_candidate_{n}/metrics.json') for n in range(1,rounds+1)]
        b=statistics.median(x['seconds'] for x in before);a=statistics.median(x['seconds'] for x in after)
        rows.append(dict(case=case,baseline_seconds=b,candidate_seconds=a,ratio=a/b,
            timing_pass=a/b<=1.1,identical_geometry=len({x['geometry_sha256'] for x in before+after})==1,
            accepted_quality_pass=all(x['accepted_quality_pass'] for x in after),
            pallets=after[0]['pallets'],heights=after[0]['heights']))
    summary=dict(rounds=rounds,cases=rows,median_ratio=statistics.median(x['ratio'] for x in rows),
        passed=all(x['timing_pass'] and x['identical_geometry'] and x['accepted_quality_pass'] for x in rows),
        prior_exceptions='Original strict baseline: case_03 +11.27%, case_04 +22.87%; previously approved exceptions retained, not reset.')
    save(OUT/f'summary_{rounds}.json',summary)
    print(json.dumps(summary,indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--child',nargs=3);parser.add_argument('--rounds',type=int,default=3)
    args=parser.parse_args()
    if args.child:child(args.child[0],args.child[1],int(args.child[2]))
    else:suite(args.rounds)
