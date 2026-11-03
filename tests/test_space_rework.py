"""Generic invariants and frozen whole-order opportunity challenges."""
from dataclasses import replace
from pathlib import Path

import pytest

from palletizing_algorithm import structural as s
from palletizing_algorithm.residual_space import support_deck_regions


def test_closed_hole_survives_rigid_translation_mirror_and_axis_exchange():
    # Ring corners share edges computed through different float expressions.
    rectangles = ((0.,100.,0.,20.),(0.,20.,20.,100.),
                  (20.,100.,80.,100.),(80.,100.,20.,80.))
    for dx,dy in ((0,0),(13.123456789,27.654321),(600.1,90.2)):
        moved = tuple((a+dx,b+dx,c+dy,d+dy) for a,b,c,d in rectangles)
        assert s._closed_area(moved,0)==pytest.approx(3600,abs=1e-6)
        assert s._closed_area(tuple((-b,-a,c,d) for a,b,c,d in moved),0)==pytest.approx(3600,abs=1e-6)
        assert s._closed_area(tuple((c,d,a,b) for a,b,c,d in moved),0)==pytest.approx(3600,abs=1e-6)


def test_topology_resolves_roundoff_without_closing_a_real_channel():
    def ring(channel):
        return ((0.,100.,0.,20.),(0.,20.,20.+channel,100.),
                (20.,100.,80.,100.),(80.,100.,20.,80.))
    assert s._closed_area(ring(1e-13),0)==pytest.approx(3600,abs=1e-5)
    assert s._closed_area(ring(1e-4),0)==0


def test_shared_decks_include_ground_pocket_and_true_upper_platform():
    geometry = ((0.,800.,0.,250.,0.,180.),(0.,790.,590.,1000.,0.,180.))
    regions = support_deck_regions(geometry,1000,1000,10)
    assert any(z==0 and x<=800 and y<=260 and x+w>=1000 and y+h>=580
               for z,x,y,w,h in regions)
    assert any(z==180 for z,*_ in regions)
    assert not any(z==0 for z,*_ in support_deck_regions(geometry,1000,1000,10,1))


def test_deck_bounds_are_not_a_union_support_certificate():
    from palletizing_algorithm.packing import calculate_support
    from palletizing_algorithm.models import Placement
    boxes = [Placement(1,i+1,'BASE',i+1,x,0,0,100,200,100,0,1.)
             for i,x in enumerate((0,300))]
    geometry = tuple((b.x,b.right,b.y,b.front,b.z,b.top) for b in boxes)
    assert any(z==100 and w==400 for z,x,y,w,h in support_deck_regions(geometry,400,200,0))
    assert calculate_support(0,0,100,400,200,boxes)[0]==pytest.approx(.5)


def test_open_regions_span_obstacle_cuts_in_both_directions():
    from palletizing_algorithm.residual_space import open_rectangles
    regions=open_rectangles(1000,1000,((290,570,385,815),(570,1000,385,665)),0)
    assert (0.,0.,1000.,385.) in regions
    assert (0.,0.,290.,1000.) in regions


def reference(name):
    from palletizing_viewer.result_adapter import packing_result_from_contract as load
    return load(Path(__file__).parents[1]/'tests/fixtures/evidence/strict_before'/(name+'.json'))


@pytest.mark.parametrize('name,index,cut,merge,maximum_pallets,maximum_height',[
    ('normal14',0,6,False,1,320),
    ('field78',2,13,False,3,860),
    ('normal100',2,8,True,3,1400),
])
def test_general_complete_suffix_covers_known_opportunities(name,index,cut,merge,maximum_pallets,maximum_height):
    # Coordinates/identities here are frozen diagnostic test data, NEVER
    # imported into production. All actual placements are generated normally.
    from collections import Counter
    from palletizing_algorithm import quality as q,validate_result
    from palletizing_algorithm.platform_completion import suffix_candidates
    before=reference(name)
    alternatives=[q.consider(before,plans,'test_platform_suffix') for plans in
                  suffix_candidates(before,index,cut,lambda:None,merge)]
    assert alternatives
    after=min(alternatives,key=q.score)
    assert after is not before and not validate_result(after) and not q.check_floor(after)
    assert after.pallet_count<=maximum_pallets and after.pallets[index].used_height<=maximum_height
    assert q.score(after)[:-1]<q.score(before)[:-1]
    assert Counter((b.order_id,b.box_index) for p in after.pallets for b in p.placements)==Counter(
        (b.order_id,b.box_index) for p in before.pallets for b in p.placements)
    assert after.pallets[:index]==before.pallets[:index]


def test_full_suffix_cancellation_and_budget_keep_the_certified_incumbent():
    from palletizing_algorithm import packing as p
    from palletizing_algorithm.platform_completion import improve_suffixes
    before=reference('normal14')
    geometry=[b.origin for b in before.pallets[0].placements]
    def cancelled(): raise p.OptimizationCancelled()
    with pytest.raises(p.OptimizationCancelled): improve_suffixes(before,cancelled)
    def exhausted(): raise p.OptimizationBudgetExceeded('node_limit')
    after=improve_suffixes(before,exhausted)
    assert after.termination_reason=='node_limit' and after.pallets==before.pallets
    assert [b.origin for b in before.pallets[0].placements]==geometry


def test_path_failure_cannot_commit_a_promising_complete_transaction(monkeypatch):
    from palletizing_algorithm import repacking as r
    from palletizing_algorithm.approach import ApproachPathError
    from palletizing_algorithm.platform_completion import improve_suffixes
    before=reference('normal14')
    def blocked(*a,**kw): raise ApproachPathError('test blocked whole suffix')
    monkeypatch.setattr(r,'assign_transition_poses',blocked)
    assert improve_suffixes(before,lambda:None) is before


def test_support_and_tool_settings_are_part_of_the_geometry_cache():
    from palletizing_algorithm import packing as p
    from palletizing_algorithm.platform_completion import _actions
    before=reference('normal14')
    order=replace(before.orders[1],quantity=8)
    state=p._SearchState((p._SearchPallet(tuple(before.pallets[0].placements[:6])),),(8,))
    _actions.cache_clear()
    for support in (.9,.95):
        for tool in (before.gripper,replace(before.gripper,length=before.gripper.length+10)):
            _actions(state,order,before.pallet,support,before.box_gap,tool)
    assert _actions.cache_info().misses==4


@pytest.mark.parametrize('name,index,cut,quantity',[
    ('normal14',0,6,8),('field78',2,13,12),('normal100',2,8,2),
])
def test_lazy_argmin_and_pocket_seeds_equal_the_eager_oracle(name,index,cut,quantity):
    from palletizing_algorithm import packing as p
    from palletizing_algorithm import platform_completion as c
    before=reference(name)
    original=before.pallets[index].placements[cut:]
    order=replace(next(o for o in before.orders if o.order_id==original[0].order_id),quantity=quantity)
    initial=p._SearchState((p._SearchPallet(tuple(before.pallets[index].placements[:cut])),),(quantity,))
    # Check more than the first action: follow each distinct family, including
    # partial support and mixed rotations. No heuristic quality cutoff is used.
    for mode in c.COMPLETION_MODES:
        state=initial
        while state.remaining[0]:
            args=(state,order,before.pallet,before.support_ratio_threshold,before.box_gap,before.gripper)
            eager=c._actions(*args)
            expected=min(eager,key=lambda item:c._action_key(item,state,mode,order)) if eager else None
            assert c._best_action(*args,mode)==expected
            if expected is None: break
            seeds={}
            for option,next_state in eager:
                seeds.setdefault((option[0],option[2],tuple(s[2] for s in option[1])),next_state)
            assert c._first_seeds(*args)==tuple(list(seeds.values())[:8])
            state=expected[1]


@pytest.mark.parametrize('name,index,cut,quantity',[
    ('normal14',0,6,8),('field78',2,13,12),('normal100',2,8,2),
])
def test_support_area_bound_preserves_the_eager_diversity_representatives(name,index,cut,quantity):
    from palletizing_algorithm import packing as p,quality as q
    from palletizing_algorithm import platform_completion as c
    before=reference(name)
    order=replace(next(o for o in before.orders if o.order_id==before.pallets[index].placements[cut].order_id),quantity=quantity)
    states=c.complete_batch(before.pallets[index].placements[:cut],order,before,lambda:None)
    plans=[p.PalletPlan(index+1,list(s.pallets[0].placements)) for s in states]
    future=[replace(order,quantity=quantity+1)]
    for plan in plans:
        assert -c._future_capacity(plan,before,future)<=c._capacity_bound(plan,before,future)
    values=list({p._placement_geometry_key(plan.placements):plan for plan in plans}.values())
    keys=(lambda v:(v.used_height,q.plan_key(v,before.pallet,before.box_gap)),
          lambda v:q.plan_key(v,before.pallet,before.box_gap),
          lambda v:(c._future_capacity(v,before,future),v.used_height,p._placement_geometry_key(v.placements)))
    expected=[]
    for key in keys:
        winner=min(values,key=key)
        if winner not in expected: expected.append(winner)
    for plan in sorted(values,key=keys[0]):
        if len(expected)>=c.SUFFIX_BEAM: break
        if plan not in expected: expected.append(plan)
    assert c._beam(plans,before,future)==expected


def test_shared_2d_template_cache_does_not_merge_real_sku_identity():
    from palletizing_algorithm import Order,PalletSpec
    from palletizing_algorithm.layer_blocks import generate_sku_layer_blocks,_generate_sku_layer_blocks_cached
    pallet=PalletSpec(1000,800,1500)
    first=Order('REAL-A',395,290,220,12)
    second=Order('REAL-B',395,290,170,3)
    for order in (first,second):
        expected=_generate_sku_layer_blocks_cached(pallet,order,0.,8,12)
        assert generate_sku_layer_blocks(pallet,order,box_gap=0,max_boxes=8,limit=12)==expected
    assert first.order_id!=second.order_id and first.height!=second.height


def test_equivalent_region_cache_returns_identical_templates_and_coverage():
    import random
    from palletizing_algorithm import PalletSpec,Order
    from palletizing_algorithm.layer_blocks import generate_sku_layer_blocks,generate_region_layer_blocks
    rng=random.Random(2031)
    for gap in (0.,10.,30.):
        for _ in range(20):
            length,width=rng.choice(((395.,290.),(200.,240.),(550.,270.),(320.,230.)))
            order=Order('GEOMETRY',length,width,170,12)
            region=PalletSpec(rng.uniform(max(length,width),1300),rng.uniform(max(length,width),1100),1500)
            for n in (1,2,8):
                assert generate_region_layer_blocks(region,order,box_gap=gap,max_boxes=n,limit=12)==generate_sku_layer_blocks(
                    region,order,box_gap=gap,max_boxes=n,limit=12)
    for delta in (-1e-8,0.,1e-8):
        region=PalletSpec(800+delta,600+delta,1500)
        order=Order('BOUNDARY',200,300,100,8)
        assert generate_region_layer_blocks(region,order,box_gap=0,max_boxes=8,limit=12)==generate_sku_layer_blocks(
            region,order,box_gap=0,max_boxes=8,limit=12)


def test_immutable_state_hash_matches_original_dataclass_hash_and_incremental_updates():
    from palletizing_algorithm import packing as p
    before=reference('normal14')
    search=p._SearchPallet(tuple(before.pallets[0].placements[:6]))
    updated=search.with_placement(before.pallets[0].placements[6])
    clone=p._SearchPallet(updated.placements)
    assert search._hash_value is updated._hash_value is clone._hash_value is None
    assert clone==updated and hash(clone)==hash(updated)==hash((updated.placements,))
    assert hash(search)==hash((search.placements,))
    state=p._SearchState((updated,),(7,))
    assert hash(state)==hash((state.pallets,state.remaining))
    assert {state:'same'}[p._SearchState((clone,),(7,))]=='same'
    assert '_hash_value' not in state.__getstate__() and '_hash_value' not in updated.__getstate__()


def test_spawn_restores_state_hash_under_different_python_hash_seeds():
    import base64,os,pickle,subprocess,sys
    from palletizing_algorithm import packing as p
    before=reference('normal14')
    search=p._SearchPallet(tuple(before.pallets[0].placements[:6]))
    state=p._SearchState((search,),(8,))
    encoded=base64.b64encode(pickle.dumps(state)).decode('ascii')
    script=('import base64,pickle,sys; from palletizing_algorithm import packing as p; '
            's=pickle.loads(base64.b64decode(sys.argv[1])); '
            'c=p._SearchPallet(s.pallets[0].placements); '
            'assert s.pallets[0]==c and hash(s.pallets[0])==hash(c)==hash((c.placements,)); '
            't=p._SearchState((c,),s.remaining); '
            'assert s==t and hash(s)==hash(t)==hash((s.pallets,s.remaining)); '
            'assert {s:1}[t]==1')
    for seed in ('101','202'):
        env=dict(os.environ,PYTHONHASHSEED=seed,PYTHONPATH=str(Path(__file__).parents[1]/'algorithm/src'))
        subprocess.run([sys.executable,'-c',script,encoded],env=env,check=True,
                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))


@pytest.mark.parametrize('name,index,cut,n',[
    ('normal14',0,6,8),('field78',2,13,12),('normal100',2,8,2),('strict36',0,3,4)])
def test_geometry_hint_cache_is_exact_and_identity_independent(name,index,cut,n):
    from palletizing_algorithm import packing as p,batch_refill as batch
    from palletizing_algorithm.platform_completion import _geometry_options
    before=reference(name)
    original=before.pallets[index].placements
    prefix=tuple(original[:cut])
    order=replace(next(o for o in before.orders if o.order_id==original[cut].order_id),quantity=n)
    state=p._SearchState((p._SearchPallet(prefix),),(n,))
    expected=tuple(batch._options(state,order,before,shared_platforms=True))
    args=(tuple(sorted(state.pallets[0].geometry)),before.pallet,order.length,order.width,order.height,
          n,before.support_ratio_threshold,before.box_gap)
    assert _geometry_options(*args)==expected
    renamed=p._SearchState((p._SearchPallet(tuple(replace(b,order_id='OTHER_'+b.order_id)
                                               for b in reversed(prefix))),),(n,))
    assert tuple(batch._options(renamed,replace(order,order_id='DIFFERENT'),before,shared_platforms=True))==expected
