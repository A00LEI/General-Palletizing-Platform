"""Versioned complete-candidate policy; no project/order/box-number exceptions.

Geometry legality stays in packing/approach. This module owns translation
normalisation, structural admission, complete quality ordering and commit.
Partial search states must NOT be rejected using this complete-plan floor.
"""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from functools import lru_cache
import math
import time
from typing import NamedTuple

from .models import PalletPlan

VERSION = 'complete-quality-v1.3'
STRATEGY_VERSION = 'completed_candidate_lifecycle_v7'
HEIGHT_MODEL = 'crown_and_lateral_interface_height_v1'
HEIGHT_RESOLUTION_MM = 1.0
COLUMN_MIN_BOXES = 2
MAX_UNBRACED_RATIO = 1.0
UPPER_NEUTRAL_MM = 25.0
EPS = 1e-7
_SESSION=ContextVar('complete_quality_summary',default=None)
_REPAIRING=ContextVar('provisional_floor_repair',default=False)
_PHASE_OBSERVER=ContextVar('qualification_phase_observer',default=None)
FLOOR_REPAIR_BRANCH_LIMIT=2


def begin_session():
    return _SESSION.set({'counts':Counter(),'commits':[],'rehab_seen':set(),'tick':None,
                         'completion_cache':{}})


def set_tick(callback):
    value=_SESSION.get()
    if value is not None:
        value['tick']=callback


def end_session(token):
    _SESSION.reset(token)


def session_summary():
    value=_SESSION.get()
    return {'counts':dict(value['counts']),'commits':list(value['commits'])} if value else {}


@contextmanager
def phase(name):
    observer=_PHASE_OBSERVER.get()
    start=time.perf_counter() if observer is not None else 0.
    try:
        yield
    finally:
        if observer is not None:
            observer[name]=observer.get(name,0.)+time.perf_counter()-start


def count_event(name,amount=1):
    value=_SESSION.get()
    if value is not None:
        value['counts'][name]+=amount


class QualityFloorError(RuntimeError):
    code = 'quality_floor_unmet'


def _center_metrics(boxes, pallet):
    if not boxes:
        return (0.0, 0.0, 0.0)
    volume=sum(b.volume for b in boxes)
    base=[b for b in boxes if b.z<=EPS] or list(boxes)
    area=sum(b.length*b.width for b in base)
    centers=[(sum((b.x+b.length/2)*b.volume for b in boxes)/volume,
              sum((b.y+b.width/2)*b.volume for b in boxes)/volume),
             (sum((b.x+b.length/2)*b.length*b.width for b in base)/area,
              sum((b.y+b.width/2)*b.length*b.width for b in base)/area)]
    distances=[((x-pallet.length/2)/pallet.length)**2+
               ((y-pallet.width/2)/pallet.width)**2 for x,y in centers]
    margins=(((min(b.x for b in boxes)+max(b.right for b in boxes)-pallet.length)/pallet.length)**2+
        ((min(b.y for b in boxes)+max(b.front for b in boxes)-pallet.width)/pallet.width)**2)
    return (round(max(distances),10),round(sum(distances),10),round(margins,10))


@lru_cache(maxsize=1024)
def _normal_boxes(boxes,pallet):
    if not boxes:
        return boxes
    left,right=min(b.x for b in boxes),max(b.right for b in boxes)
    back,front=min(b.y for b in boxes),max(b.front for b in boxes)
    if left < -EPS or back < -EPS or right>pallet.length+EPS or front>pallet.width+EPS:
        return boxes  # Do not repair an illegal candidate by hiding its bounds error.
    volume=sum(b.volume for b in boxes)
    base=[b for b in boxes if b.z<=EPS] or list(boxes)
    area=sum(b.length*b.width for b in base)
    vc=(sum((b.x+b.length/2)*b.volume for b in boxes)/volume,
        sum((b.y+b.width/2)*b.volume for b in boxes)/volume)
    bc=(sum((b.x+b.length/2)*b.length*b.width for b in base)/area,
        sum((b.y+b.width/2)*b.length*b.width for b in base)/area)
    centers=((left+right)/2,(back+front)/2),vc,bc,((vc[0]+bc[0])/2,(vc[1]+bc[1])/2)
    alternatives=[]
    for cx,cy in centers:
        dx=min(pallet.length-right,max(-left,pallet.length/2-cx))
        dy=min(pallet.width-front,max(-back,pallet.width/2-cy))
        # The same absolute representatives arise for every translated member
        # of this geometry family; never add 'current position' as a candidate.
        nl,nb=round(left+dx,6),round(back+dy,6)
        positions=[]
        shape=[]
        for b in boxes:
            x,y=nl+round(b.x-left,9),nb+round(b.y-back,9)
            positions.append((x,y))
            shape.append(_ShapeBox(b.sequence,x,y,b.z,b.length,b.width,b.height))
        signature=tuple((round(x,6),round(y,6)) for x,y in positions)
        alternatives.append((_center_metrics(shape,pallet),signature,positions))
    # Compare the same four representatives with light immutable geometry.
    # Allocate full placements/translated poses ONLY for the selected one.
    positions=min(alternatives,key=lambda row:row[:2])[2]
    return tuple(replace(b,x=x,y=y,
        transition_pose_value=((b.transition_pose[0]+x-b.x,b.transition_pose[1]+y-b.y,*b.transition_pose[2:])
            if b.transition_pose_value is not None else None)) for b,(x,y) in zip(boxes,positions))


def normalize_plan(plan,pallet):
    boxes=_normal_boxes(tuple(plan.placements),pallet)
    if all(abs(a.x-b.x)<=EPS and abs(a.y-b.y)<=EPS for a,b in zip(boxes,plan.placements)):
        return plan
    return PalletPlan(plan.pallet_id,list(boxes))


def normalize_result(result):
    plans=[normalize_plan(q,result.pallet) for q in result.pallets]
    return result if all(a is b for a,b in zip(plans,result.pallets)) else replace(result,pallets=plans)


def _side_area(a,b,gap):
    oz=min(a.top,b.top)-max(a.z,b.z)
    if oz<=EPS:
        return 0.0
    area=0.0
    if abs(max(b.x-a.right,a.x-b.right)-gap)<=EPS:
        area+=oz*max(0,min(a.front,b.front)-max(a.y,b.y))
    if abs(max(b.y-a.front,a.y-b.front)-gap)<=EPS:
        area+=oz*max(0,min(a.right,b.right)-max(a.x,b.x))
    return area


class _ShapeBox(NamedTuple):
    sequence: int
    x: float
    y: float
    z: float
    length: float
    width: float
    height: float

    @property
    def right(self):
        return self.x+self.length

    @property
    def front(self):
        return self.y+self.width

    @property
    def top(self):
        return self.z+self.height

    @property
    def volume(self):
        return self.length*self.width*self.height


def _shape_metrics(boxes,pallet,gap):
    # Path assignment refreshes poses/risk/support annotations, not physical
    # shape. They must not invalidate the quadratic geometric metric cache.
    geometry=tuple(_ShapeBox(b.sequence,b.x,b.y,b.z,b.length,b.width,b.height) for b in boxes)
    return _shape_metrics_cached(geometry,pallet,gap)


@lru_cache(maxsize=2048)
def _shape_metrics_cached(boxes,pallet,gap):
    from .structural import material_score
    chains={}
    side={b.sequence:0.0 for b in boxes}
    for i,b in enumerate(boxes):
        for peer in boxes[i+1:]:
            contact=_side_area(b,peer,gap)
            side[b.sequence]+=contact
            side[peer.sequence]+=contact
    volume=sum(b.volume for b in boxes) or 1.0
    exposure=sum(b.volume*(b.z/pallet.max_height)*
        (1-min(1.0,side[b.sequence]/(2*(b.length+b.width)*b.height))) for b in boxes)/volume
    violations=[]
    for b in sorted(boxes,key=lambda b:(b.z,b.sequence)):
        parents=[peer for peer in boxes if abs(peer.top-b.z)<=EPS
            and abs(peer.x-b.x)<=EPS and abs(peer.y-b.y)<=EPS
            and abs(peer.length-b.length)<=EPS and abs(peer.width-b.width)<=EPS]
        chain=max((chains[c.sequence] for c in parents),key=len,default=())+(b,)
        chains[b.sequence]=chain
        if len(chain)<COLUMN_MIN_BOXES or chain[0].z<=EPS:
            continue
        ids={c.sequence for c in chain}
        braced=max([chain[0].z]+[min(c.top,peer.top) for c in chain for peer in boxes
            if peer.sequence not in ids and _side_area(c,peer,gap)>EPS])
        ratio=(b.top-braced)/min(b.length,b.width)
        if ratio>MAX_UNBRACED_RATIO+EPS:
            violations.append((b.sequence,round(ratio,8)))
    material=material_score(boxes,pallet,gap)
    upper=[b for b in boxes if b.z>EPS]
    uv=sum(b.volume for b in upper)
    imbalance=0.0
    if uv:
        ux=sum((b.x+b.length/2)*b.volume for b in upper)/uv
        uy=sum((b.y+b.width/2)*b.volume for b in upper)/uv
        imbalance=max(0.,math.hypot(ux-pallet.length/2,uy-pallet.width/2)-UPPER_NEUTRAL_MM)/max(pallet.length,pallet.width)
    # A complete-plan, dimensional soft merit, NOT a physical safety theorem:
    # a marginal roof reduction must not buy an exposed/poorly supported cap.
    # Unlike a volume average, the worst roof cannot be diluted by unrelated
    # cartons. Ground cartons carry no elevated-cap surcharge. Real support is
    # recomputed from geometry, never trusted from stale proposal annotations.
    from .packing import calculate_support
    crown=max((b.top for b in boxes),default=0.)
    free_area=sum(max(0.,2*(b.length+b.width)*b.height-side[b.sequence]) for b in boxes)
    for b in boxes:
        if b.z<=EPS:
            continue
        free_height=max(0.,b.height-side[b.sequence]/(2*(b.length+b.width)))
        support,_=calculate_support(b.x,b.y,b.z,b.length,b.width,boxes)
        crown=max(crown,b.top+free_height+b.height*(1-support))
    # The crown protects the worst terminal shape; the surface term protects
    # all other lateral interfaces so a sub-mm crown gain cannot erase real
    # closures elsewhere. Divide mm^2 by the fixed pallet perimeter (mm),
    # not by box count/volume, which would dilute a bad tail in a large order.
    # Do not add every lower box's missing base area here: that would rank
    # tiny non-governing support gains ahead of coherent upper centering.
    # Non-governing support remains in the existing later support tiers.
    adjusted=crown+free_area/(2*(pallet.length+pallet.width))
    return (len(violations),tuple(violations),material,round(exposure,9),
            round(imbalance,6),round(adjusted,9))


def plan_key(plan,pallet,gap):
    plan=normalize_plan(plan,pallet)
    boxes=tuple(plan.placements)
    metrics=_shape_metrics(boxes,pallet,gap)
    return _plan_key(plan,pallet,boxes,metrics)


def _plan_key(plan,pallet,boxes,metrics):
    from .packing import _placement_geometry_key
    count=max(1,len(boxes))
    floor,_details,material,exposure,imbalance,adjusted=metrics
    return (floor,round(adjusted/HEIGHT_RESOLUTION_MM),round(plan.used_height/HEIGHT_RESOLUTION_MM),
        material[0],exposure,material[1],int(imbalance>0),
        -round(sum(b.support_ratio for b in boxes)/count,5),
        -round(sum(b.load_path_support_ratio for b in boxes)/count,5),
        (*_center_metrics(boxes,pallet),imbalance),_placement_geometry_key(boxes))


def score_plans(plans,pallet,gap):
    plans=[normalize_plan(q,pallet) for q in plans]
    shapes=[tuple(q.placements) for q in plans]
    metrics=[_shape_metrics(boxes,pallet,gap) for boxes in shapes]
    keys=[_plan_key(plan,pallet,boxes,values) for plan,boxes,values in zip(plans,shapes,metrics)]
    boxes=[b for q in plans for b in q.placements]
    count=max(1,len(boxes))
    return (sum(k[0] for k in keys),len(plans),
        round(sum(row[5] for row in metrics)/HEIGHT_RESOLUTION_MM),
        round(max((row[5] for row in metrics),default=0)/HEIGHT_RESOLUTION_MM),
        round(sum(q.used_height for q in plans)/HEIGHT_RESOLUTION_MM),
        round(max((q.used_height for q in plans),default=0)/HEIGHT_RESOLUTION_MM),
        round(sum(k[3] for k in keys),8),
        round(sum(k[4]*sum(b.volume for b in q.placements) for k,q in zip(keys,plans))/
              max(1,sum(b.volume for b in boxes)),9),
        round(sum(k[5] for k in keys),8),
        round(sum(k[6] for k in keys),6),
        -round(sum(b.support_ratio for b in boxes)/count,5),
        -round(sum(b.load_path_support_ratio for b in boxes)/count,5),
        tuple(k[9] for k in keys),tuple(k[10] for k in keys))


def adjusted_heights(result):
    return [_shape_metrics(tuple(q.placements),result.pallet,result.box_gap)[5] for q in result.pallets]


def construction_potential(result):
    """Seed-only lower roof potential; never a final quality acceptance rule."""
    return (len(result.pallets),sum(q.used_height for q in result.pallets),
            max((q.used_height for q in result.pallets),default=0.))


def score(result):
    return score_plans(result.pallets,result.pallet,result.box_gap)


def improves_plan(before,after,pallet,gap):
    return plan_key(after,pallet,gap)[:-1]<plan_key(before,pallet,gap)[:-1]


def _repair_provisional(proposal):
    """A promising complete geometry is a repair seed, not a production commit.

    Admission applies after the existing bounded neighbourhoods, otherwise a
    healthy four-pallet incumbent can permanently hide a repairable three-pallet
    proposal. No second beam and no relaxed structural/safety requirements.
    """
    from . import packing as p,structure_refinement,planning_windows,structural
    value=_SESSION.get()
    signature=(tuple((b.order_id,b.box_index) for q in proposal.pallets for b in q.placements),score(proposal)[-1])
    if value is not None:
        if signature in value['rehab_seen'] or len(value['rehab_seen'])>=FLOOR_REPAIR_BRANCH_LIMIT:
            return proposal
        value['rehab_seen'].add(signature)
        value['counts']['provisional_floor_repair_attempts']+=1
    tick=(value or {}).get('tick') or (lambda:None)
    token=_REPAIRING.set(True)
    try:
        current=proposal
        for repair in (structure_refinement.improve_structure,planning_windows.improve_windows,
                       structural.repair_support_assemblies):
            tick()
            if repair is structural.repair_support_assemblies:
                # Rehabilitate the offending pallets only. The ordinary final
                # structural stage still visits all pallets once; doing it here
                # as well duplicates healthy-pallet work and can alter later
                # neighbourhood opportunities.
                ids={e['pallet_id'] for e in check_floor(current)}
                current=repair(current,tick,plan_indices={i for i,q in enumerate(current.pallets)
                    if q.pallet_id in ids})
            else:
                current=repair(current,tick)
            if current.termination_reason!='completed':
                raise p.OptimizationBudgetExceeded(current.termination_reason)
            if not check_floor(current):
                if value is not None:
                    value['counts']['provisional_floor_repair_admitted']+=1
                return current
        return current
    finally:
        _REPAIRING.reset(token)


def consider(reference,plans,source='candidate',*,repair_seed=False,complete=False):
    """Only shared commit point: normalize, rank, certify and rank again."""
    from . import packing as p
    from .repacking import _accept_geometry
    incumbent=reference
    summary=_SESSION.get()
    if summary is not None:
        summary['counts']['proposed_'+source]+=1
    # score() normalizes both operands before comparing. Certification below
    # normalizes changed pallets only, leaving unrelated certified paths intact.
    proposal=replace(reference,pallets=list(plans))
    # A same-count grouping may expose the boundary merge only at a later
    # neighbourhood. Preserve it when its count/height merit is promising;
    # structural admission still applies to the *completed* transaction.
    promising=construction_potential(proposal)<construction_potential(reference)
    if (repair_seed and not _REPAIRING.get() and promising
            and identity_matches(reference,proposal.pallets) and check_floor(proposal)):
        try:
            proposal=_repair_provisional(proposal)
        except p.OptimizationBudgetExceeded as exc:
            # Preserve the certified external incumbent, not the provisional
            # branch or a partially rebuilt pallet. Cancellation propagates.
            return replace(incumbent,termination_reason=exc.reason)
    if complete:
        from .candidate_completion import prepare
        tick=(summary or {}).get('tick') or (lambda:None)
        try:
            proposal=prepare(reference,proposal.pallets,tick)
        except p.OptimizationBudgetExceeded as exc:
            return replace(incumbent,termination_reason=exc.reason)
        if proposal is None:
            count_event('completion_certification_rejected')
            return incumbent
        if proposal.termination_reason!='completed':
            return replace(incumbent,termination_reason=proposal.termination_reason)
    before_key,proposed_key=score(reference),score(proposal)
    if proposed_key[:-1]>=before_key[:-1]:
        if summary is not None:
            summary['counts']['merit_rejected']+=1
        return incumbent
    checked=_accept_geometry(reference,proposal.pallets)
    if checked is None or score(checked)[:-1]>=before_key[:-1]:
        if summary is not None:
            summary['counts']['certification_or_replayed_merit_rejected']+=1
        return incumbent
    # An actual certified path, not a proxy pressure score, protects entry.
    from .structural import open_entry_certificate
    if not all(open_entry_certificate(q,checked.gripper) for q in checked.pallets
               if not any(q is old for old in reference.pallets)):
        return incumbent
    p._diagnostic_count('quality_commit_'+source)
    if summary is not None:
        summary['counts']['committed_'+source]+=1
        if len(summary['commits'])<16:
            after_key=score(checked)
            index=next(i for i,(a,b) in enumerate(zip(before_key[:-1],after_key[:-1])) if a!=b)
            summary['commits'].append(dict(source=source,winning_tier=index,
                before=before_key[index],after=after_key[index]))
    return checked


def check_floor(result):
    errors=[]
    for plan in result.pallets:
        _n,details,_mat,_exp,_imb,_height=_shape_metrics(tuple(plan.placements),result.pallet,result.box_gap)
        for seq,ratio in details:
            errors.append(dict(pallet_id=plan.pallet_id,sequence=seq,
                rule='elevated_unbraced_column',ratio=ratio,limit=MAX_UNBRACED_RATIO))
    return errors


def identity_matches(reference,plans):
    expected=Counter((o.order_id,i) for o in reference.orders for i in range(1,o.quantity+1))
    actual=Counter((b.order_id,b.box_index) for q in plans for b in q.placements)
    return expected==actual
