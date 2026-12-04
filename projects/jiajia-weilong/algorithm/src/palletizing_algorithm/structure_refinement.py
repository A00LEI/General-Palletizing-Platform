"""Bounded support-interface reseating and complete terminal-batch rebuilding.

No SKU names, display numbers or order-specific dimensions participate in the
strategy. Intermediate geometries are proposals only: all actual production
constraints and MoveL paths are replayed on the complete transaction.
"""
from dataclasses import replace
import math

from .models import PalletPlan

EPS = 1e-7
FACE_EVENT_LIMIT = 24
CLOSURE_LIMIT = 2
BASE_LIMIT = 4
SEED_LIMIT = 4
GEOMETRY_LIMIT = 16
PATH_LIMIT = 3


def _key(box):
    return box.order_id, box.box_index


def cap_exposure(plan, pallet, gap):
    """Height-weighted exposed lateral area, not a mass/dynamic safety model."""
    boxes = plan.placements
    total = sum(b.volume for b in boxes) or 1.0
    score = 0.0
    for b in boxes:
        contact = 0.0
        for peer in boxes:
            if peer is b:
                continue
            oz = min(b.top,peer.top)-max(b.z,peer.z)
            if oz <= EPS:
                continue
            if abs(max(peer.x-b.right,b.x-peer.right)-gap) <= EPS:
                contact += oz*max(0.0,min(b.front,peer.front)-max(b.y,peer.y))
            if abs(max(peer.y-b.front,b.y-peer.front)-gap) <= EPS:
                contact += oz*max(0.0,min(b.right,peer.right)-max(b.x,peer.x))
        area = 2*(b.length+b.width)*b.height
        score += b.volume*(b.z/pallet.max_height)*(1-min(1.0,contact/max(area,EPS)))
    return round(score/total,10)


def _reseat(plan, root, dx, dy, reference):
    """Move one lower face, then re-seat affected descendants independently."""
    from . import packing as p
    old = plan.placements
    changed = {root.sequence: replace(root,x=root.x+dx,y=root.y+dy,transition_pose_value=None)}
    descendants = p._support_descendant_sequences(root,old)
    for child in sorted((b for b in old if b.sequence in descendants and b is not root),
                        key=lambda b:(b.z,b.sequence)):
        parents = [changed[b.sequence] for b in old if b.sequence in changed
                   and abs(b.top-child.z)<=EPS and p._footprints_overlap(b,child)]
        if not parents:
            continue
        previous = [changed.get(b.sequence,b) for b in old if b.sequence<child.sequence]
        options = {(child.x,child.y)}
        for parent in parents:
            options.update(((parent.x,parent.y),(parent.right-child.length,parent.front-child.width),
                ((parent.x+parent.right-child.length)/2,(parent.y+parent.front-child.width)/2)))
        candidates = []
        for x,y in sorted(options):
            trial = replace(child,x=x,y=y,transition_pose_value=None)
            if (x < -EPS or y < -EPS or trial.right > reference.pallet.length+EPS
                    or trial.front > reference.pallet.width+EPS):
                continue
            if any(not p._boxes_respect_gap(trial,b,reference.box_gap) for b in previous):
                continue
            support,_ = p.calculate_support(x,y,child.z,child.length,child.width,previous)
            if support < reference.support_ratio_threshold-EPS:
                continue
            aligned = any(abs(trial.length-b.length)<=EPS and abs(trial.width-b.width)<=EPS
                          and abs(trial.x-b.x)<=EPS and abs(trial.y-b.y)<=EPS for b in parents)
            candidates.append(((-round(support,8),not aligned,abs(x-child.x)+abs(y-child.y),y,x),trial))
        if not candidates:
            return None
        changed[child.sequence] = min(candidates,key=lambda pair:pair[0])[1]
    boxes = [changed.get(b.sequence,b) for b in old]
    # Future boxes outside the moved support closure may now intersect it;
    # normal all-box geometry replay, not the prefix test above, decides.
    return p._refresh_fixed_plan_geometry(plan.pallet_id,boxes,reference.pallet,
        reference.support_ratio_threshold,reference.box_gap,reference.gripper)


def _closure_options(plan, reference, tick):
    from . import packing as p, structural as s
    events = set()
    for root in plan.placements:
        if root.z <= EPS:
            continue
        for peer in plan.placements:
            if peer.sequence==root.sequence or peer.z>root.z+EPS:
                continue
            for dx,dy in s._contact_offsets(root,peer,reference.box_gap):
                distance=abs(dx)+abs(dy)
                if EPS < distance <= p.ADAPTIVE_FACE_GAP_LIMIT_MM+EPS:
                    events.add((round(distance,6),root.sequence,round(dx,6),round(dy,6)))
    old = {_key(b):b for b in plan.placements}
    by_sequence={b.sequence:b for b in plan.placements}
    rows=[]
    for distance,seq,dx,dy in sorted(events)[:FACE_EVENT_LIMIT]:
        tick()
        candidate=_reseat(plan,by_sequence[seq],dx,dy,reference)
        if candidate is None:
            continue
        # A closure is an intermediate seed, not a committed improvement.
        # Reserve interface moves that also align/support their descendants;
        # do not displace every simple face-connected layer as a rigid body.
        moved=[b for b in candidate.placements if b.origin!=old[_key(b)].origin]
        if len(moved)<2:
            continue
        support_gain=sum(b.support_ratio-old[_key(b)].support_ratio for b in candidate.placements)
        alignment=sum(1 for b in moved if b.sequence!=seq)
        rows.append(((-round(support_gain,8),-alignment,distance,seq,dx,dy),candidate,
                     {b.sequence for b in moved}))
    return sorted(rows,key=lambda row:row[0])


def _bases(plan, reference, tick):
    rows=_closure_options(plan,reference,tick)
    result=[plan]
    used=set()
    cumulative=plan
    for _rank,candidate,moved in rows:
        if used & moved:
            continue
        result.append(candidate)
        # Replay disjoint exact-face events against the current transaction,
        # so paired structures get checked even if only one was reported.
        root_seq=_rank[3]
        root=next(b for b in cumulative.placements if b.sequence==root_seq)
        joint=_reseat(cumulative,root,_rank[4],_rank[5],reference)
        if joint is not None:
            cumulative=joint
            used.update(moved)
        if len(used) and len(result)>=CLOSURE_LIMIT+1:
            break
    if cumulative is not plan:
        result.append(cumulative)
    unique={pkey:base for base in result for pkey in [tuple(
        (_key(b),b.origin,b.rotation_z_deg) for b in base.placements)]}
    return list(unique.values())[:BASE_LIMIT]


def _has_isolated_tail(plan,reference):
    from .structural import _has_lateral_contact
    if not plan.placements:
        return False
    sku=plan.placements[-1].order_id
    batch=[b for b in plan.placements if b.order_id==sku]
    if len(batch)<2 or len({b.z for b in batch})<2:
        return False
    low=min(b.z for b in batch)
    isolated=any(b.z>low+EPS and not any(peer is not b and abs(peer.z-b.z)<=EPS
                 and _has_lateral_contact(b,peer,reference.box_gap) for peer in batch) for b in batch)
    return isolated or bool(_row_seeds(batch,[b for b in plan.placements if b.order_id!=sku],reference))


def _row_seeds(tail,fixed,reference):
    """Extend existing supported rows symmetrically; check real union later."""
    from . import packing as p
    groups={}
    for b in tail:
        for axis,coordinate in ((0,b.y),(1,b.x)):
            groups.setdefault((b.z,b.rotation_z_deg,axis,coordinate),[]).append(b)
    rows=[]
    for (z,rotation,axis,_coordinate),members in sorted(groups.items()):
        if len(members)<2:
            continue
        sample=members[0]
        span=sample.length if axis==0 else sample.width
        starts=sorted(b.x if axis==0 else b.y for b in members)
        if any(abs(b-a-span-reference.box_gap)>EPS for a,b in zip(starts,starts[1:])):
            continue
        supports=[b for b in fixed if abs(b.top-z)<=EPS and any(p._footprints_overlap(b,c) for c in members)]
        if not supports:
            continue
        lo=min(b.x if axis==0 else b.y for b in supports)
        hi=max(b.right if axis==0 else b.front for b in supports)
        count=min(len(tail),int(((hi-lo)/reference.support_ratio_threshold+reference.box_gap)
                               /(span+reference.box_gap)+EPS))
        if count<=len(members):
            continue
        width=count*span+(count-1)*reference.box_gap
        center=(starts[0]+starts[-1]+span)/2
        start=center-width/2
        slots=tuple((start+i*(span+reference.box_gap),sample.y,rotation) if axis==0
                    else (sample.x,start+i*(span+reference.box_gap),rotation) for i in range(count))
        rows.append((z,slots,count,1.0))
    return sorted(set(rows),key=lambda option:(-option[2],option[0],option[1]))


def _rebuild(base, reference, tick):
    from . import packing as p, batch_refill as batch
    sku=base.placements[-1].order_id
    tail=[b for b in base.placements if b.order_id==sku]
    fixed=[b for b in base.placements if b.order_id!=sku]
    if len(tail)<2 or not fixed or base.placements[-len(tail):]!=tail:
        return
    order=replace(next(o for o in reference.orders if o.order_id==sku),quantity=len(tail))
    # Geometry construction is not robot execution: a high seed may be laid
    # out first, then lower same-SKU slots filled, before the COMPLETE batch is
    # sorted and certified under the original strict-height setting.
    proposal_reference=replace(reference,strict_construction_height=False)
    state=p._SearchState((p._SearchPallet(tuple(fixed)),),(len(tail),))
    options=batch._options(state,order,proposal_reference,lower_than=max(b.z for b in tail))
    seeds=_row_seeds(tail,fixed,reference)[:2]
    for option in batch._diverse_seeds(options):
        # A representative for each platform height precedes count variants.
        if not any(v[0]==option[0] for v in seeds):
            seeds.append(option)
    seeds += [o for o in batch._diverse_seeds(options) if o not in seeds]
    for option in seeds[:SEED_LIMIT]:
        tick()
        seed=batch._place(state,order,option,proposal_reference)
        if seed is None:
            continue
        # Preserve useful lower slots before filling the remaining vacancies;
        # a higher row seed must not erase two already-good lower end slots.
        for b in sorted(tail,key=lambda b:(b.z,b.sequence)):
            if not seed.remaining[0] or b.z>=option[0]-EPS:
                break
            kept=batch._place(seed,order,(b.z,((b.x,b.y,b.rotation_z_deg),),1,1),proposal_reference)
            if kept is not None:
                seed=kept
        completed=batch._fill_dense(seed,order,proposal_reference,tick)
        if completed is None:
            continue
        geometry=sorted(completed.pallets[0].placements[len(fixed):],
                        key=lambda b:(b.z,math.hypot(b.x+b.length/2,b.y+b.width/2),b.y,b.x,b.rotation_z_deg))
        identities=iter(sorted(b.box_index for b in tail))
        rebuilt=[replace(b,pallet_id=base.pallet_id,sequence=len(fixed)+i+1,
                         box_index=next(identities),transition_pose_value=None) for i,b in enumerate(geometry)]
        plan=p._refresh_fixed_plan_geometry(base.pallet_id,fixed+rebuilt,reference.pallet,
            reference.support_ratio_threshold,reference.box_gap,reference.gripper)
        if plan is not None:
            yield plan


def _physical(before,after,reference):
    from .quality import improves_plan
    return improves_plan(before,after,reference.pallet,reference.box_gap)


def _quality(plan,reference):
    from .quality import plan_key
    return plan_key(plan,reference.pallet,reference.box_gap)


def improve_structure(reference,tick):
    from . import packing as p, structural as s
    from .repacking import _accept_geometry,_score
    from .quality import consider
    best=reference
    try:
        for index in range(len(best.pallets)):
            before=best.pallets[index]
            if len(before.placements)<3:
                continue
            bases=_bases(before,best,tick)
            isolated=_has_isolated_tail(before,best)
            if len(bases)==1 and not isolated:
                continue
            p._diagnostic_count('structure_refinement_pallets')
            candidates=[]
            seen=set()
            for base in bases:
                alternatives=[base]
                if isolated or base is not before:
                    alternatives.extend(_rebuild(base,best,tick))
                for plan in alternatives:
                    tick()
                    key=p._placement_geometry_key(plan.placements)
                    if key in seen or len(seen)>=GEOMETRY_LIMIT:
                        continue
                    seen.add(key)
                    if not _physical(before,plan,best) or _quality(plan,best)>=_quality(before,best):
                        continue
                    proposals=list(best.pallets)
                    proposals[index]=plan
                    if _score(replace(best,pallets=proposals))>=_score(best):
                        continue
                    candidates.append(plan)
            candidates.sort(key=lambda plan:_quality(plan,best))
            for plan in candidates[:PATH_LIMIT]:
                tick()
                p._diagnostic_count('structure_refinement_path_replays')
                proposals=list(best.pallets)
                proposals[index]=plan
                checked=consider(best,proposals,'support_reseat')
                if checked is best:
                    continue
                scheduled=checked.pallets[index]
                s._record_change(before,scheduled,checked,'support_reseat_and_complete_batch')
                p._diagnostic_count('structure_refinement_commits')
                best=checked
                break
    except p.OptimizationBudgetExceeded as exc:
        best=replace(best,termination_reason=exc.reason)
    return best
