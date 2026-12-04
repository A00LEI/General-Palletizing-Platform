"""Bounded adjacent-SKU platform exchange and complete boundary comparisons."""
from dataclasses import replace

from .models import PalletPlan
from .construction import HEIGHT_RULE

EPS=1e-7
WINDOW_BOX_LIMIT=12
OPTION_LIMIT=12
BEAM_LIMIT=3
PATH_LIMIT=3
BOUNDARY_BOX_LIMIT=40
BOUNDARY_TRIAL_LIMIT=4


def compare_shared_base(reference,serial_result,tick):
    """A local success may hide a better multi-action repair. Compare COMPLETE
    repairs from the shared input, and independently certified pallet choices.
    No second search; this runs only if batch refill actually changed geometry.
    """
    from . import packing as p, structure_refinement as structure
    from .repacking import _score
    from .quality import consider
    alternate=structure.improve_structure(reference,tick)
    best=consider(serial_result,alternate.pallets,'shared_base_alternate')
    for source in (serial_result,alternate):
        if len(source.pallets)!=len(best.pallets):
            continue
        for index,plan in enumerate(source.pallets):
            if plan is best.pallets[index]:
                continue
            plans=list(best.pallets)
            plans[index]=plan
            candidate=replace(best,pallets=plans)
            # Paths are per pallet and already certified. Replay ALL hard
            # constraints, including cross-pallet SKU identity and continuity.
            if _score(candidate)<_score(best):
                best=consider(best,candidate.pallets,'shared_base_pallet')
    if alternate.termination_reason!='completed':
        best=replace(best,termination_reason=alternate.termination_reason)
    return best


def _slots_contact(option,fixed,gap,order):
    """Cheap exact side targets rank within equal height/count alternatives."""
    _z,slots,_n,_fill=option
    contact=0.0
    for x,y,rotation in slots:
        l,w=(order.length,order.width) if rotation==0 else (order.width,order.length)
        for b in fixed:
            oz=min(_z+order.height,b.top)-max(_z,b.z)
            if oz<=EPS:
                continue
            if abs(max(b.x-x-l,x-b.right)-gap)<=EPS:
                contact+=oz*max(0.0,min(y+w,b.front)-max(y,b.y))
            if abs(max(b.y-y-w,y-b.front)-gap)<=EPS:
                contact+=oz*max(0.0,min(x+l,b.right)-max(x,b.x))
    return contact


def _window_candidates(before,reference,tick):
    from . import packing as p,batch_refill as batch,structure_refinement as structure
    blocks=[]
    for b in before.placements:
        if not blocks or blocks[-1][0].order_id!=b.order_id:
            blocks.append([])
        blocks[-1].append(b)
    if len(blocks)<3 or sum(map(len,blocks[-2:]))>WINDOW_BOX_LIMIT:
        return
    window=blocks[-2:]
    # Avoid reconstructing healthy single-level adjacent batches.
    if len({b.z for group in window for b in group})<2:
        return
    fixed=before.placements[:-sum(map(len,window))]
    beam=[fixed]
    for original in window:
        order=replace(next(o for o in reference.orders if o.order_id==original[0].order_id),quantity=len(original))
        expanded=[]
        for prefix in beam:
            state=p._SearchState((p._SearchPallet(tuple(prefix)),),(len(original),))
            options=batch._options(state,order,reference)
            options=sorted(options,key=lambda option:(option[0],-option[2],
                -_slots_contact(option,prefix,reference.box_gap,order),option[1]))
            seen=set()
            attempts=0
            for option in options:
                signature=(option[0],option[1])
                if signature in seen:
                    continue
                seen.add(signature)
                tick()
                attempts+=1
                seed=batch._place(state,order,option,reference)
                if seed is not None:
                    completed=batch._fill_dense(seed,order,reference,tick)
                    if completed is not None:
                        ids=iter(sorted(b.box_index for b in original))
                        boxes=prefix+[replace(b,pallet_id=before.pallet_id,sequence=len(prefix)+i+1,
                            box_index=next(ids),transition_pose_value=None) for i,b in
                            enumerate(completed.pallets[0].placements[len(prefix):])]
                        plan=p._refresh_fixed_plan_geometry(before.pallet_id,boxes,reference.pallet,
                            reference.support_ratio_threshold,reference.box_gap,reference.gripper)
                        if plan is not None:
                            expanded.append(plan)
                if attempts>=OPTION_LIMIT:
                    break
        if not expanded:
            return
        unique={p._placement_geometry_key(plan.placements):plan for plan in expanded}
        chosen=sorted(unique.values(),key=lambda plan:structure._quality(plan,reference))[:BEAM_LIMIT]
        beam=[plan.placements for plan in chosen]
    for boxes in beam:
        yield PalletPlan(before.pallet_id,boxes)


def _exchange(reference,tick):
    from . import packing as p,structure_refinement as structure,structural as physical
    from .repacking import _accept_geometry,_score
    from .quality import consider
    best=reference
    tick=_checkpoint(tick,lambda:best)
    for index in range(len(best.pallets)):
        before=best.pallets[index]
        candidates=[]
        for plan in _window_candidates(before,best,tick):
            if not structure._physical(before,plan,best) or structure._quality(plan,best)>=structure._quality(before,best):
                continue
            proposals=list(best.pallets)
            proposals[index]=plan
            if _score(replace(best,pallets=proposals))>=_score(best):
                continue
            candidates.append(plan)
        candidates.sort(key=lambda plan:structure._quality(plan,best))
        for plan in candidates[:PATH_LIMIT]:
            tick()
            p._diagnostic_count('adjacent_sku_window_path_replays')
            proposals=list(best.pallets)
            proposals[index]=plan
            checked=consider(best,proposals,'platform_window')
            if checked is best:
                continue
            after=checked.pallets[index]
            physical._record_change(before,after,checked,'adjacent_sku_platform_exchange')
            best=checked
            break
    return best


def _continuation_candidates(reference,index,tick):
    """Whole following pallet rebuild: never freeze boxes above removed bases."""
    from . import packing as p
    left,right=reference.pallets[index:index+2]
    if not left.placements or not right.placements or len(right.placements)>BOUNDARY_BOX_LIMIT:
        return
    sku=left.placements[-1].order_id
    prefix=[]
    for b in right.placements:
        if b.order_id!=sku:
            break
        prefix.append(b)
    if not prefix:
        return
    tail=[b for b in left.placements if b.order_id==sku]
    original_order=next(o for o in reference.orders if o.order_id==sku)
    order=replace(original_order,quantity=len(tail)+len(prefix))
    state=p._SearchState((p._SearchPallet(tuple(left.placements)),),(len(prefix),))
    targets=sorted({1, min(2,len(prefix)), max(1,len(prefix)//2), len(prefix)})[:BOUNDARY_TRIAL_LIMIT]
    taken=0
    for goal in targets:
        while taken<goal:
            tick()
            candidates=p._best_candidates_for_order(state,order,reference.pallet,reference.support_ratio_threshold,
                reference.box_gap,gripper=reference.gripper,search_strategy='hybrid',
                strict_construction_height=reference.strict_construction_height)
            candidates=[c for c in candidates if c.pallet_index==0]
            if not candidates:
                return
            state=p._place_candidate(state,min(candidates,key=lambda c:c.local_score),(order,),0)
            taken+=1
        old_indices=iter(b.box_index for b in prefix[:taken])
        boxes=list(left.placements)+[replace(b,pallet_id=left.pallet_id,box_index=next(old_indices),
            transition_pose_value=None) for b in state.pallets[0].placements[len(left.placements):]]
        next_left=PalletPlan(left.pallet_id,boxes)
        remaining=right.placements[taken:]
        batches=[]
        for b in remaining:
            if not batches or batches[-1][0].order_id!=b.order_id:
                batches.append([])
            batches[-1].append(b)
        orders=tuple(replace(next(o for o in reference.orders if o.order_id==b[0].order_id),quantity=len(b)) for b in batches)
        fresh=p._SearchState((),tuple(o.quantity for o in orders))
        for j in range(len(orders)):
            tick()
            fresh=p._place_whole_order_greedily(fresh,orders,j,reference.pallet,reference.support_ratio_threshold,
                reference.box_gap,reference.gripper,True,'hybrid',reference.strict_construction_height)
        if len(fresh.pallets)>1:
            continue
        plans=list(reference.pallets[:index])+[next_left]
        mapping={b[0].order_id:[x.box_index for x in b] for b in batches}
        for q in fresh.pallets:
            plans.append(PalletPlan(right.pallet_id,[replace(b,pallet_id=right.pallet_id,
                box_index=mapping[b.order_id][b.box_index-1],transition_pose_value=None) for b in q.placements]))
        for old in reference.pallets[index+2:]:
            pid=len(plans)+1
            plans.append(old if pid==old.pallet_id else PalletPlan(pid,[replace(b,pallet_id=pid) for b in old.placements]))
        yield plans


def _boundary_quality_ok(before,after,index):
    from .repacking import _score
    return _score(after)<_score(before)


def _continue(reference,tick):
    from . import packing as p, structural as physical
    from .repacking import _accept_geometry,_score
    from .quality import consider
    best=reference
    tick=_checkpoint(tick,lambda:best)
    for index in range(len(reference.pallets)-1):
        if index+1>=len(best.pallets):
            break
        proposals=[]
        for plans in _continuation_candidates(best,index,tick):
            candidate=replace(best,pallets=plans)
            if _boundary_quality_ok(best,candidate,index):
                proposals.append(candidate)
        proposals.sort(key=_score)
        for proposed in proposals[:PATH_LIMIT]:
            tick()
            checked=consider(best,proposed.pallets,'pallet_boundary')
            if checked is not best:
                p._diagnostic_count('cross_pallet_continuation_commits')
                best=checked
                break
    return best


def _checkpoint(tick,completed):
    from . import packing as p
    def check():
        try:
            tick()
        except p.OptimizationBudgetExceeded as exc:
            exc.completed_result=completed()
            raise
    return check


def improve_windows(reference,tick):
    """Preserve a certified complete fallback on any failed or exhausted trial."""
    from . import packing as p
    best=reference
    try:
        best=_exchange(best,tick)
        best=_continue(best,tick)
    except p.OptimizationBudgetExceeded as exc:
        best=replace(getattr(exc,'completed_result',best),termination_reason=exc.reason)
    return replace(best,construction_height_rule=HEIGHT_RULE)
