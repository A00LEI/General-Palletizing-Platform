"""Bounded shape-diverse SKU completion and atomic dependency-suffix proposals.

This module produces geometry only. It cannot submit a partial plan or relax
support, SKU continuity, construction height, tool access or continuous paths.
The common quality.consider outlet owns all final certification and commit.
"""
from dataclasses import replace
from functools import lru_cache
from itertools import islice, product
import math

from .models import PalletPlan

EPS = 1e-7
COMPLETION_MODES = ('height_cost', 'low_deck', 'narrow_x', 'narrow_y')
SUFFIX_BEAM = 3
PATH_LIMIT = 3
TRANSACTION_LIMIT = 1
EXCHANGE_SOURCE_LIMIT = 1
EXCHANGE_PATH_LIMIT = 3


def _span(boxes):
    return (max(b.right for b in boxes)-min(b.x for b in boxes),
            max(b.front for b in boxes)-min(b.y for b in boxes))


def _primary_key(option, state, mode, order, *, actual_increase=None):
    z,slots,n,_fill = option
    sizes=[(x,y,order.length if r==0 else order.width,
            order.width if r==0 else order.length) for x,y,r in slots]
    sx=max(x+l for x,y,l,w in sizes)-min(x for x,y,l,w in sizes)
    sy=max(y+w for x,y,l,w in sizes)-min(y for x,y,l,w in sizes)
    # _place permits a nominal/actual plane discrepancy <= EPS. Use a true
    # lower bound for lazy queries; final ranking keeps the physical height.
    increase=(max(0.,z+order.height-state.pallets[0].used_height-EPS)
              if actual_increase is None else actual_increase)
    # These are proposal orders, not additional complete-plan quality gates.
    if mode=='low_deck': primary=(z,-n)
    elif mode=='narrow_x': primary=(increase, sx,-n,z)
    elif mode=='narrow_y': primary=(increase, sy,-n,z)
    else: primary=(round(increase/n,8),-n,z)
    return primary


def _action_key(item, state, mode, order):
    option,completed=item
    added=completed.pallets[0].placements[len(state.pallets[0].placements):]
    support=min(b.support_ratio for b in added)
    increase=max(0.,completed.pallets[0].used_height-state.pallets[0].used_height)
    return (*_primary_key(option,state,mode,order,actual_increase=increase),-round(support,8),option[1])


def _reference(pallet,support,gap,gripper):
    from types import SimpleNamespace
    return SimpleNamespace(pallet=pallet,support_ratio_threshold=support,box_gap=gap,
                           gripper=gripper,strict_construction_height=True)


@lru_cache(maxsize=512)
def _option_groups(state,order,pallet,support,gap,gripper,extended=False):
    groups={}
    options=_geometry_options(tuple(sorted(state.pallets[0].geometry)),pallet,
                              order.length,order.width,order.height,state.remaining[0],support,gap,extended)
    for option in options:
        z,slots,n,_fill=option
        # Exactly the existing _state_key duplicate resolution (3 decimals),
        # retaining original option order inside each bucket. An invalid
        # predecessor NEVER eliminates a later legal representative.
        signature=(n,tuple((round(x,3),round(y,3),round(z,3),r)
                          for x,y,r in sorted(slots,key=lambda s:(s[1],s[0],s[2]))))
        groups.setdefault(signature,[]).append(option)
    return tuple(tuple(options) for options in groups.values())


@lru_cache(maxsize=2048)
def _geometry_options(geometry,pallet,length,width,height,remaining,support,gap,extended=False):
    """Geometry-only hints shared across identity/sequence-equivalent states.

    Sorting exact coordinates is safe here: options depend on deck geometry
    and the maximum prior bottom, NOT on SKU identity, tool paths or stored
    support annotations. Actual action validation still uses the real state.
    """
    from types import SimpleNamespace
    from .models import Order
    from . import batch_refill as batch
    search=SimpleNamespace(geometry=geometry,_construction_floor=max((b[4] for b in geometry),default=0.))
    state=SimpleNamespace(pallets=(search,),remaining=(remaining,))
    reference=_reference(pallet,support,gap,None)
    order=Order('__geometry_hint__',length,width,height,remaining)
    options=batch._options(state,order,reference,shared_platforms=True)
    if extended:
        options.extend(_independent_support_options(geometry,pallet,order,support,gap))
    return tuple(options)


def _independent_support_options(geometry,pallet,order,support,gap):
    """Keep partial-support landings on individual faces, not just their hull.

    Edge and centre alignments allow overhang towards either side while the
    carton remains inside the pallet. These are geometric proposals only;
    _resolve_group still checks the real group, tool and construction rules.
    No parent identity or agreement between rotations participates in ranking.
    """
    from . import packing as p
    floor=max((b[4] for b in geometry),default=0.)
    levels={}
    for x,right,y,front,_bottom,z in geometry:
        if z+order.height<floor-EPS or z+order.height>pallet.max_height+EPS:
            continue
        for length,width,_height,rotation in order.orientations():
            area=length*width
            if (min(length,right-x)*min(width,front-y)<area*support-EPS
                    or (length<=right-x+EPS and width<=front-y+EPS)
                    or length>pallet.length+EPS or width>pallet.width+EPS):
                continue
            xs={max(0.,min(pallet.length-length,v)) for v in
                (x,right-length,(x+right-length)/2)}
            ys={max(0.,min(pallet.width-width,v)) for v in
                (y,front-width,(y+front-width)/2)}
            for xx,yy in product(sorted(xs),sorted(ys)):
                overlap=(max(0.,min(right,xx+length)-max(x,xx))*
                         max(0.,min(front,yy+width)-max(y,yy)))
                if overlap<area*support-EPS:
                    continue
                if abs(p._landing_height(xx,xx+length,yy,yy+width,geometry)-z)>EPS:
                    continue
                levels.setdefault(z,{})[(xx,yy,rotation)]=(length,width)
    for z,slots in sorted(levels.items()):
        for slot in sorted(slots):
            yield z,(slot,),1,1.
        # Several separate supports may form one action. Retain both axis
        # directions so the first face cannot always consume its neighbour's
        # extension space. Exact group validation owns support and clearance.
        seen=set()
        for axis,direction in product((0,1),(-1,1)):
            kept=[]
            rows=sorted(slots.items(),key=lambda row:
                        (direction*row[0][axis],row[0][1-axis],row[0][2]))
            for (x,y,r),(length,width) in rows:
                if all(p._horizontal_gap_ok(x,x+length,y,y+width,
                           xx,xx+ll,yy,yy+ww,gap) for (xx,yy,_rr),(ll,ww) in kept):
                    kept.append(((x,y,r),(length,width)))
                    if len(kept)>=order.quantity:
                        break
            group=tuple(sorted(slot for slot,_size in kept))
            if len(group)>1 and group not in seen:
                seen.add(group)
                yield z,group,len(group),1.


@lru_cache(maxsize=4096)
def _resolve_group(state,order,pallet,support,gap,gripper,options):
    from . import batch_refill as batch
    reference=_reference(pallet,support,gap,gripper)
    for option in options:
        geometry=batch._place(state,order,option,reference)
        if geometry is not None:
            return option,geometry
    return None


@lru_cache(maxsize=2048)
def _best_action(state,order,pallet,support,gap,gripper,mode,extended=False):
    """Exact lazy argmin of eager actions, NOT a new heuristic pruning gate.

    All option groups remain eligible. Geometry can only be skipped once its
    cheap primary lower bound is strictly worse than a validated incumbent.
    Ties replay actual support and deterministic slot fields as before.
    """
    rows=sorted((min(_primary_key(o,state,mode,order) for o in group),i,group)
                for i,group in enumerate(_option_groups(state,order,pallet,support,gap,gripper,extended)))
    best=None
    key=None
    for bound,_index,group in rows:
        if key is not None and bound>key[:len(bound)]: break
        item=_resolve_group(state,order,pallet,support,gap,gripper,group)
        if item is not None:
            actual=_action_key(item,state,mode,order)
            if key is None or actual<key: best,key=item,actual
    return best


def _first_seeds(state,order,pallet,support,gap,gripper,extended=False):
    seeds={}
    for group in _option_groups(state,order,pallet,support,gap,gripper,extended):
        item=_resolve_group(state,order,pallet,support,gap,gripper,group)
        if item is not None:
            option,seed=item
            signature=(option[0],option[2],tuple(s[2] for s in option[1]))
            seeds.setdefault(signature,seed)
            if len(seeds)>=8: break
    return tuple(seeds.values())


@lru_cache(maxsize=512)
def _actions(state, order, pallet, support, gap, gripper,extended=False):
    # Eager oracle retained for equivalence tests and diagnosis. Production
    # completion asks exact lazy queries instead of materialising all states.
    return tuple(item for group in _option_groups(state,order,pallet,support,gap,gripper,extended)
                 if (item:=_resolve_group(state,order,pallet,support,gap,gripper,group)) is not None)


def complete_batch(prefix, order, reference, tick, modes=COMPLETION_MODES, original=(), future=(), extended=False):
    """Finish each retained geometry family, not just a retained first box.

    Several deck heights and mixed 0/90 templates may be consumed in one
    batch. Mode choice never changes the production construction definition.
    Returns only complete same-pallet alternatives; failure leaves incumbent.
    """
    from . import packing as p
    initial=p._SearchState((p._SearchPallet(tuple(prefix)),),(order.quantity,))
    completed=[]
    if extended and future:
        # A whole remaining batch may fit in several positions/orientations.
        # Do not choose its locally cheapest shape before the next SKU sees
        # the space it leaves. The suffix beam compares these complete shapes
        # using real following-SKU placements; no rotation receives a bonus.
        for group in _option_groups(initial,order,reference.pallet,
                                    reference.support_ratio_threshold,reference.box_gap,reference.gripper,extended):
            if group[0][2]!=order.quantity:
                continue
            tick()
            item=_resolve_group(initial,order,reference.pallet,reference.support_ratio_threshold,
                                reference.box_gap,reference.gripper,group)
            if item is not None:
                completed.append(item[1])
    if original:
        from . import batch_refill as batch
        # Small ground/low pockets often contain just one carton. Complete
        # these alternatives against the still-valid original lower slots,
        # rather than assuming that a smaller first block must be inferior.
        for seed in _first_seeds(initial,order,reference.pallet,reference.support_ratio_threshold,
                                 reference.box_gap,reference.gripper,extended):
            tick()
            filled=batch._fill_original_slots(seed,order,original,reference)
            if filled is not None: completed.append(filled)
    for mode in modes:
        state=initial
        while state.remaining[0]:
            tick()
            chosen=_best_action(state,order,reference.pallet,reference.support_ratio_threshold,
                                reference.box_gap,reference.gripper,mode,extended)
            if chosen is None:
                break
            state=chosen[1]
        if not state.remaining[0]:
            completed.append(state)
    return p._unique_states(completed)


def _beam(plans, reference, future,extended=False):
    """Keep different real deck shapes; 2D strip count cannot reject them."""
    from . import packing as p, quality as q
    unique={p._placement_geometry_key(plan.placements):plan for plan in plans}
    values=list(unique.values())
    if not values:
        return []
    keys=(lambda v:(v.used_height,q.plan_key(v,reference.pallet,reference.box_gap)),
          lambda v:q.plan_key(v,reference.pallet,reference.box_gap))
    result=[]
    for key in keys:
        best=min(values,key=key)
        if best not in result:
            result.append(best)
    if len(values)>len(result):
        # A true area/support bound, not the former strip forecast. It only
        # avoids evaluating future-capacity ranks that provably cannot win.
        best=None
        best_key=None
        rows=sorted(((-_capacity_bound(v,reference,future),v.used_height,
                      p._placement_geometry_key(v.placements)),i,v) for i,v in enumerate(values))
        for bound,_index,v in rows:
            if best_key is not None and bound>=best_key: continue
            actual=(_future_capacity(v,reference,future,extended),v.used_height,
                    p._placement_geometry_key(v.placements))
            if best_key is None or actual<best_key: best,best_key=v,actual
        if best not in result: result.append(best)
    for plan in sorted(values,key=keys[0]):
        if len(result)>=SUFFIX_BEAM: break
        if plan not in result: result.append(plan)
    return result


def _capacity_bound(plan,reference,future):
    """Upper bound on ONE same-height level, not full-order packing capacity.

    Disjoint carton footprints cannot exceed free XY area. Each non-ground
    footprint also consumes >= threshold * footprint of real support union.
    The bound covers several disjoint actions at that height as well as one
    template. Tool/path constraints are omitted, so it can overestimate but
    never grants placement permission. Exact actions and paths still decide.
    """
    from . import packing as p
    if not future: return 0
    order=future[0]
    boxes=plan.placements
    floor=max((b.z for b in boxes),default=0.)
    area=reference.pallet.length*reference.pallet.width
    unit=order.length*order.width
    best=0
    for z in {0.,*(b.top for b in boxes)}:
        if z+order.height<floor-EPS or z+order.height>reference.pallet.max_height+EPS: continue
        support=(area if z<=EPS else p._rectangle_union_area(
            [(b.x,b.right,b.y,b.front) for b in boxes if abs(b.top-z)<=EPS]))
        occupied=[(max(0.,b.x-reference.box_gap),min(reference.pallet.length,b.right+reference.box_gap),
                   max(0.,b.y-reference.box_gap),min(reference.pallet.width,b.front+reference.box_gap))
                  for b in boxes if b.top>z+EPS and b.z<z+order.height-EPS]
        free=area-p._rectangle_union_area(occupied)
        capacity=math.floor(min(free,support/reference.support_ratio_threshold)/unit+EPS)
        best=max(best,capacity)
    return min(order.quantity,best)


def _future_capacity(plan,reference,future,extended=False):
    """Bounded consecutive actions on one real following-SKU landing level.

    One template can leave a usable independent slot on the same level.
    Replay up to four actions before comparing lower-batch shapes; a later
    height is not added to this same-level count or its area/support bound.
    This remains a ranking hint, not a final safety certificate.
    """
    from . import packing as p
    if not future:
        return 0
    order=future[0]
    state=p._SearchState((p._SearchPallet(tuple(plan.placements)),),(order.quantity,))
    # Keep the old best single action even if the height-cost continuation
    # starts at a smaller/lower action. Additional lookahead must not erase
    # a known feasible capacity at another level.
    single=0
    groups=_option_groups(state,order,reference.pallet,reference.support_ratio_threshold,
                          reference.box_gap,reference.gripper,extended)
    for group in sorted(groups,key=lambda g:-g[0][2]):
        item=_resolve_group(state,order,reference.pallet,reference.support_ratio_threshold,
                            reference.box_gap,reference.gripper,group)
        if item is not None:
            single=item[0][2]
            break
    if not extended:
        return -single
    level=None
    for _step in range(4):
        if not state.remaining[0]:
            break
        item=_best_action(state,order,reference.pallet,reference.support_ratio_threshold,
                          reference.box_gap,reference.gripper,'height_cost',extended)
        if item is None:
            break
        if level is None:
            level=item[0][0]
        elif abs(item[0][0]-level)>EPS:
            break
        state=item[1]
    return -max(single,order.quantity-state.remaining[0])


def _groups(boxes):
    groups=[]
    for b in boxes:
        if not groups or groups[-1][0].order_id!=b.order_id: groups.append([])
        groups[-1].append(b)
    return groups


def suffix_candidates(reference,index,cut,tick,include_next=False,*,reseeded_prefix=None,extended=False):
    """Rebuild the WHOLE affected suffix, optionally consuming the next pallet.

    The prefix is immutable. Every later box is reconstructed in SKU order,
    including non-support dependencies affected by the strict height frontier.
    Original identity mapping is restored before any common-outlet validation.
    """
    old=reference.pallets[index]
    prefix=list(old.placements[:cut] if reseeded_prefix is None else reseeded_prefix)
    suffix=list(old.placements[cut:])
    if include_next:
        if index+1>=len(reference.pallets): return
        suffix+=list(reference.pallets[index+1].placements)
        # Proven geometric impossibility, unlike a heuristic 2D strip count.
        if sum(b.volume for b in prefix+suffix)>reference.pallet.length*reference.pallet.width*reference.pallet.max_height+EPS:
            return
    batches=_groups(suffix)
    # A repeated SKU would already violate complete-order continuity. Never
    # silently merge noncontiguous batches to make this proposal look legal.
    if len({g[0].order_id for g in batches})!=len(batches): return
    orders=[replace(next(o for o in reference.orders if o.order_id==g[0].order_id),quantity=len(g))
            for g in batches]
    beam=[PalletPlan(old.pallet_id,prefix)]
    # A moved cap already supplies spatial diversity. Spend the remaining
    # trials on other corners rather than fitting the old pallet's slots.
    modes=COMPLETION_MODES if reseeded_prefix is None else ('height_cost',)
    for j,(order,original) in enumerate(zip(orders,batches)):
        expanded=[]
        for partial in beam:
            for state in complete_batch(partial.placements,order,reference,tick,modes=modes,
                                        original=original if reseeded_prefix is None else (),
                                        future=orders[j+1:],extended=extended):
                ids=iter(sorted(b.box_index for b in original))
                added=[replace(b,pallet_id=old.pallet_id,box_index=next(ids),
                               transition_pose_value=None)
                       for b in state.pallets[0].placements[len(partial.placements):]]
                expanded.append(PalletPlan(old.pallet_id,list(partial.placements)+added))
        beam=_beam(expanded,reference,orders[j+1:],extended)
        if not beam: return
    for plan in beam:
        rest=reference.pallets[index+2 if include_next else index+1:]
        plans=list(reference.pallets[:index])+[plan]
        for other in rest:
            pid=len(plans)+1
            plans.append(other if pid==other.pallet_id else PalletPlan(pid,
                [replace(b,pallet_id=pid) for b in other.placements]))
        yield plans


def event_cuts(plan):
    """SKU boundaries and changed-platform tiers, independent of identities."""
    whole,tiers=set(),set()
    offset=0
    groups=_groups(plan.placements)
    for j,group in enumerate(groups):
        levels=sorted({b.z for b in group})
        # Healthy one-level tails remain in the incumbent. Closing their side
        # gaps belongs to the existing rigid/reseat neighbourhood, not a whole
        # suffix reconstruction. Crossing boundaries still starts earlier.
        if offset and len(levels)>1: whole.add(offset)
        if len(levels)>1:
            last=levels[-1]
            cut=offset+next(i for i,b in enumerate(group) if b.z==last)
            if cut and j+1<len(groups): tiers.add(cut)
        offset+=len(group)
    return sorted(whole,reverse=True)+sorted(tiers-whole)


def exchange_cuts(plan,reference,tick):
    """A real lower deck can precede a SINGLE-level, nonterminal SKU batch.

    Such an event was absent from event_cuts even when the present complete
    generator could exploit it. Test the actual first action, not a bounding
    rectangle or a demand to fill every low pocket. Start at the earliest
    affected boundary so all dependent later platforms are free to change.
    The old multilevel event lane retains its own sources and allowance.
    """
    from . import packing as p
    offset=0
    groups=_groups(plan.placements)
    for group in groups[:-1]:
        if offset and len({b.z for b in group})==1 and group[0].z>EPS:
            tick()
            order=replace(next(o for o in reference.orders if o.order_id==group[0].order_id),
                          quantity=len(group))
            prefix=tuple(plan.placements[:offset])
            state=p._SearchState((p._SearchPallet(prefix),),(len(group),))
            item=_best_action(state,order,reference.pallet,reference.support_ratio_threshold,
                              reference.box_gap,reference.gripper,'low_deck')
            if item is not None and item[0][0]<group[0].z-EPS:
                yield offset
        offset+=len(group)


def _capped_deck_merges(reference,tick):
    """Keep a flat foundation and move its lone elevated remainder to an edge.

    A central cap can fragment the support deck for the following SKU batches.
    Try its deck corners and rebuild the entire next pallet in its existing
    batch order. Exact support and path certification still apply.
    """
    from . import batch_refill as batch, packing as p

    if len(reference.pallets)<2:
        return
    index=len(reference.pallets)-2
    source,target=reference.pallets[index:]
    if len(source.placements)<3:
        return
    *deck,cap=source.placements
    if cap.z<=EPS or any(b.order_id!=cap.order_id or abs(b.top-cap.z)>EPS for b in deck):
        return
    volume=sum(b.volume for plan in (source,target) for b in plan.placements)
    pallet=reference.pallet
    if volume>pallet.length*pallet.width*pallet.max_height+EPS:
        return
    left,right=min(b.x for b in deck),max(b.right for b in deck)
    back,front=min(b.y for b in deck),max(b.front for b in deck)
    order=next(o for o in reference.orders if o.order_id==cap.order_id)
    initial=p._SearchState((p._SearchPallet(tuple(deck)),),(1,))
    corners=product(sorted({left,right-cap.length}),sorted({back,front-cap.width}))
    for x,y in corners:
        if abs(x-cap.x)<=EPS and abs(y-cap.y)<=EPS:
            continue
        tick()
        seed=batch._place(initial,order,(cap.z,((x,y,cap.rotation_z_deg),),1,1.),reference)
        if seed is not None:
            moved=replace(seed.pallets[0].placements[-1],pallet_id=source.pallet_id,
                          box_index=cap.box_index,transition_pose_value=None)
            yield from suffix_candidates(reference,index,len(source.placements),tick,True,
                                         reseeded_prefix=[*deck,moved])


def improve_platform_exchanges(reference,tick):
    """Compare complete multi-SKU platform transactions, not partial slots.

    At most one new source event per pallet and three complete path trials
    per source. A better incumbent/old suffix family is never displaced by a
    raw proposal. Failed first paths do not suppress the other shape family.
    Exactly one best complete transaction is committed, not an overlapping
    chain of progressively restarted windows.
    """
    from . import packing as p, quality as q
    best=reference
    try:
        for index,plan in enumerate(reference.pallets):
            for cut in islice(exchange_cuts(plan,reference,tick),EXCHANGE_SOURCE_LIMIT):
                p._diagnostic_count('platform_exchange_source_events')
                q.count_event('platform_exchange_source_events')
                with q.phase('platform_exchange_geometry'):
                    # Boundary removal is part of the same complete trial,
                    # not an instruction to greedily fill this pallet. The
                    # exact volume/identity bounds in suffix_candidates can
                    # discard an impossible merge without rebuilding it.
                    proposals=list(suffix_candidates(reference,index,cut,tick,True))
                    proposals.extend(suffix_candidates(reference,index,cut,tick,False))
                # Generation retains different deck families. Cheap merit is
                # an ordering only: it cannot certify paths or choose a sole
                # winner before common structural completion.
                proposals.sort(key=lambda plans:q.score(replace(reference,pallets=plans)))
                selected=[]
                for count in sorted({len(plans) for plans in proposals}):
                    selected.append(next(plans for plans in proposals if len(plans)==count))
                selected.extend(plans for plans in proposals if not any(plans is old for old in selected))
                for plans in selected[:EXCHANGE_PATH_LIMIT]:
                    tick()
                    p._diagnostic_count('platform_exchange_path_replays')
                    q.count_event('platform_exchange_path_replays')
                    with q.phase('platform_exchange_complete_comparison'):
                        checked=q.consider(reference,plans,'platform_exchange',complete=True)
                    if checked.termination_reason!='completed':
                        return replace(best,termination_reason=checked.termination_reason)
                    if q.score(checked)[:-1]<q.score(best)[:-1]:
                        best=checked
        if best is not reference:
            p._diagnostic_count('platform_exchange_complete_commits')
        # The tail merge can move the previous SKU's last box while leaving
        # all earlier pallets and their path certificates in place.
        for plans in islice(_capped_deck_merges(reference,tick),EXCHANGE_PATH_LIMIT):
            tick()
            checked=q.consider(reference,plans,'capped_deck_merge',complete=True)
            if checked.termination_reason!='completed':
                return replace(best,termination_reason=checked.termination_reason)
            if q.score(checked)[:-1]<q.score(best)[:-1]:
                best=checked
                break
    except p.OptimizationBudgetExceeded as exc:
        return replace(best,termination_reason=exc.reason)
    return best


def _suffix_scope_keys(reference):
    """A source pallet and its next boundary are one reconstruction scope."""
    from .candidate_completion import _fingerprint
    fingerprints=[_fingerprint(plan,reference) for plan in reference.pallets]
    return tuple((fingerprint,fingerprints[i+1] if i+1<len(fingerprints) else None)
                 for i,fingerprint in enumerate(fingerprints))


def inspect_suffix_checks(reference,tick):
    """Keep the existing good branch and remember its inspected scope versions.

    Deferring this original pass can discard a good branch before archive
    comparison. Preserve it; only an actually replaced source/boundary needs
    a later bounded recheck. Exact input/output representatives do not restart
    the same allowance.
    """
    from . import quality as q
    result=improve_suffixes(reference,tick)
    session=q._SESSION.get()
    if session is not None and result.termination_reason=='completed':
        current=_suffix_scope_keys(result)
        session['suffix_check_queue']={'initial':current,
            'seen':set(_suffix_scope_keys(reference))|set(current)}
        q.count_event('suffix_check_inspected_source')
    return result


def complete_pending_suffix_checks(reference,tick):
    """Inspect current dirty scopes once under the original bounded allowance.

    Unchanged scopes consume no additional transaction/path budget. A changed
    source receives one bounded check under the existing per-check allowance.
    Output keys are bounded completion representatives, not an assertion that
    all possible suffix layouts were exhausted. They must not recursively
    restart the allowance. A later genuinely different source invalidates its
    own scope and its predecessor's adjacent-pallet boundary.
    """
    from . import packing as p,quality as q
    session=q._SESSION.get()
    queue=(session or {}).get('suffix_check_queue')
    if queue is None or reference.termination_reason!='completed':
        return reference
    current=_suffix_scope_keys(reference)
    indices={i for i,key in enumerate(current) if key not in queue['seen']}
    if not indices:
        q.count_event('suffix_check_exact_reuse')
        return reference
    try:
        tick()
    except p.OptimizationBudgetExceeded as exc:
        return replace(reference,termination_reason=exc.reason)
    invalidated=sum(i>=len(queue['initial']) or key!=queue['initial'][i]
                    for i,key in enumerate(current) if i in indices)
    q.count_event('suffix_check_invalidated_scopes',invalidated)
    q.count_event('suffix_check_current_scopes',len(indices))
    result=improve_suffixes(reference,tick,plan_indices=indices)
    if result.termination_reason=='completed':
        queue['seen'].update(current)
        queue['seen'].update(_suffix_scope_keys(result))
    return result


def improve_suffixes(reference,tick,*,plan_indices=None,extended=False):
    """Atomic complete proposals; bounded paths, cancellation never committed."""
    from . import packing as p, quality as q
    best=reference
    commits=0
    try:
        for index in range(len(reference.pallets)-1,-1,-1):
            if plan_indices is not None and index not in plan_indices: continue
            if index>=len(best.pallets): continue
            before=best
            committed=False
            path_trials=0
            # Compare boundary removal before local same-count improvements;
            # otherwise a small local success can freeze the source platform.
            for merge in (True,False):
                for cut in event_cuts(before.pallets[index]):
                    proposals=[]
                    for plans in suffix_candidates(before,index,cut,tick,merge,extended=extended):
                        candidate=replace(before,pallets=plans)
                        proposals.append(candidate)
                    # Spend the finite path allowance on different source
                    # events, not three near-identical variants of one event.
                    unique={q.score(r)[-1]:r for r in proposals}
                    for proposed in sorted(unique.values(),key=q.score)[:1]:
                        if path_trials>=PATH_LIMIT: break
                        path_trials+=1
                        tick()
                        p._diagnostic_count('platform_suffix_path_replays')
                        source='independent_support_suffix' if extended else 'platform_suffix'
                        checked=q.consider(best,proposed.pallets,source,complete=True)
                        if checked is not best:
                            best=checked
                            committed=True
                            commits+=1
                            break
                    if committed or path_trials>=PATH_LIMIT: break
                if committed or path_trials>=PATH_LIMIT: break
            # One atomic, possibly multi-SKU/multi-pallet reconstruction per
            # order. Do not recursively restart an overlapping repair chain.
            # The ordinary rigid/reseat stages keep their own existing scope.
            if commits>=TRANSACTION_LIMIT: break
    except p.OptimizationBudgetExceeded as exc:
        return replace(best,termination_reason=exc.reason)
    return best


def improve_support_surfaces(reference,tick):
    """Add a bounded search after the original completed result is certified.

    Keeping the original lane intact prevents new beam representatives from
    erasing a previously better complete branch. Only suffixes with a possible
    single-face partial-support relationship need the supplemental search.
    """
    indices=set()
    for index,plan in enumerate(reference.pallets):
        prefix=[]
        for group in _groups(plan.placements):
            sample=group[0]
            orientations={(sample.length,sample.width),(sample.width,sample.length)}
            if any((length>b.length+EPS or width>b.width+EPS)
                   and min(length,b.length)*min(width,b.width)>=
                       length*width*reference.support_ratio_threshold-EPS
                   for b in prefix for length,width in orientations):
                indices.add(index)
                break
            prefix.extend(group)
    if not indices:
        return reference
    return improve_suffixes(reference,tick,plan_indices=indices,extended=True)
