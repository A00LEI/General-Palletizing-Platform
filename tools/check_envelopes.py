"""Compare physical envelopes with the frozen source, independently imported."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]

def child(variant):
    source=ROOT/('runtime/extraction/source/algorithm/src' if variant=='baseline' else 'algorithm/src')
    sys.path.insert(0,str(source))
    from palletizing_algorithm import GripperSpec,Placement
    from palletizing_algorithm.approach import _moving_parts,transition_path_is_clear
    values=[]
    for mode in ('fixed','carton_cover'):
        name='variable_minimum' if variant=='baseline' and mode=='carton_cover' else mode
        for l,w in ((500,400),(500,150),(150,500),(200,100)):
            for rotation in (0,90):
                for clearance in (0,7,20):
                    tool=GripperSpec(300,200,clearance,20,40,name)
                    b=Placement(1,1,'GEOMETRY',1,30,50,100,l,w,100,rotation,1)
                    values.append(dict(mode=mode,size=[l,w],rotation=rotation,clearance=clearance,
                        body=tool.body_size(l,w,rotation),safety=tool.safety_size(l,w,rotation),
                        envelope=tool.tool_safety_envelope(b),approach=tool.approach_envelope(b),parts=_moving_parts(b,tool)))
    item=Placement(1,1,'A',1,0,0,0,400,300,100,0,1)
    obstacle=Placement(1,1,'B',1,310,0,120,80,100,30,0,1)
    pose=(*item.placement_pose[:2],item.placement_pose[2]+1,*item.placement_pose[3:])
    corner={}
    for mode in ('fixed','carton_cover'):
        name='variable_minimum' if variant=='baseline' and mode=='carton_cover' else mode
        corner[mode]=transition_path_is_clear(pose,item,[obstacle],GripperSpec(100,80,0,20,40,name))
    print(json.dumps(dict(envelopes=values,corner_path_clear=corner)))

def main():
    values=[]
    for variant in ('baseline','candidate'):
        raw=subprocess.check_output([sys.executable,'-B',str(Path(__file__).resolve()),'--child',variant],cwd=ROOT)
        values.append(json.loads(raw))
    assert values[0]==values[1]
    assert values[1]['corner_path_clear']=={'fixed':True,'carton_cover':False}
    report=dict(envelope_cases=len(values[1]['envelopes']),geometry_identical=True,
        corner_collision_preserved=values[1]['corner_path_clear'])
    path=ROOT/'docs/acceptance/envelope_equivalence.json'
    path.write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--child',choices=['baseline','candidate']);args=parser.parse_args()
    if args.child:child(args.child)
    else:main()
