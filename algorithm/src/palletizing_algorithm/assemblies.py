"""Event-driven conditional support groups and optional upper co-movement."""
from dataclasses import replace

from .models import PalletPlan

EPS=1e-7
EVENT_LIMIT=32
GEOMETRY_LIMIT=16
SLOT_OPEN_SOURCE_LIMIT=2
SLOT_OPEN_PLANE_LIMIT=4
SLOT_OPEN_TRIAL_LIMIT=12
SLOT_OPEN_GEOMETRY_LIMIT=2
SLOT_OPEN_GROUP_LIMIT=8


def slot_opening_candidates(plan,reference,tick):
    """A complete adjacent equal-size SKU transaction: open a slot, seat a cap.

    Contact-only moves cannot express this: the blocker may initially move
    away from a neighbour without improving anything until the cap descends.
    Reuse the existing local displacement range, configured support, and
    shared geometry/path allowances. No order or displayed sequence selects it.
    """
    from . import packing as p
    boxes=plan.placements
    if not boxes:
        return
    sku=boxes[-1].order_id
    order=next(o for o in reference.orders if o.order_id==sku)
    dimensions=(order.length,order.width,order.height)
    blocks=[]
    for b in boxes:
        if not blocks or blocks[-1]!=b.order_id:
            blocks.append(b.order_id)
    allowed={sku}
    if len(blocks)>1:
        previous=next(o for o in reference.orders if o.order_id==blocks[-2])
        if (previous.length,previous.width,previous.height)==dimensions:
            allowed.add(previous.order_id)
    batch=[b for b in boxes if b.order_id==sku]
    leaves=[b for b in batch if b.z>EPS and not any(
        abs(c.z-b.top)<=EPS and p._footprints_overlap(b,c) for c in boxes if c is not b)]
    sources=sorted(leaves,key=lambda b:(-b.z,b.y,b.x,b.rotation_z_deg,b.box_index))[:SLOT_OPEN_SOURCE_LIMIT]
    raw={}
    closures={}
    for source in sources:
        planes=sorted({b.top for b in boxes if b is not source
            and EPS<b.top<=source.z-source.height+EPS},reverse=True)[:SLOT_OPEN_PLANE_LIMIT]
        orientations={(source.length,source.width,source.rotation_z_deg)}
        if source.length!=source.width:
            orientations.add((source.width,source.length,(source.rotation_z_deg+90)%180))
        for z in planes:
            parents=[b for b in boxes if b is not source and abs(b.top-z)<=EPS]
            for length,width,rotation in sorted(orientations):
                anchors={(b.x,b.y) for b in parents}|{(b.right-length,b.front-width) for b in parents}
                anchors|={((b.x+b.right-length)/2,(b.y+b.front-width)/2) for b in parents}
                for x,y in sorted(anchors):
                    target=replace(source,x=x,y=y,z=z,length=length,width=width,
                        rotation_z_deg=rotation,transition_pose_value=None)
                    if x < -EPS or y < -EPS or target.right>reference.pallet.length+EPS or target.front>reference.pallet.width+EPS:
                        continue
                    support,_=p.calculate_support(x,y,z,length,width,parents)
                    if support+EPS<reference.support_ratio_threshold:
                        continue
                    blockers=[b for b in boxes if b is not source and not p._boxes_respect_gap(target,b,reference.box_gap)]
                    if not 1<=len(blockers)<=2 or any(b.order_id not in allowed for b in blockers):
                        continue
                    group=set()
                    for b in blockers:
                        if b.sequence not in closures:
                            closures[b.sequence]=p._support_descendant_sequences(b,boxes)
                        group.update(closures[b.sequence])
                        group.add(b.sequence)
                    group.discard(source.sequence)
                    if len(group)>SLOT_OPEN_GROUP_LIMIT or any(b.order_id not in allowed for b in boxes if b.sequence in group):
                        continue
                    shifts=((target.right+reference.box_gap-min(b.x for b in blockers),0.),
                            (target.x-reference.box_gap-max(b.right for b in blockers),0.),
                            (0.,target.front+reference.box_gap-min(b.y for b in blockers)),
                            (0.,target.y-reference.box_gap-max(b.front for b in blockers)))
                    for dx,dy in shifts:
                        distance=abs(dx)+abs(dy)
                        if EPS<distance<=p.ADAPTIVE_FACE_GAP_LIMIT_MM+EPS:
                            signature=(source.sequence,x,y,z,length,width,rotation,tuple(sorted(group)),dx,dy)
                            raw[signature]=((distance,-(source.z-z),source.y,source.x,y,x,rotation),source,target,group,dx,dy)
    emitted=0
    seen=set()
    for _rank,source,target,group,dx,dy in sorted(raw.values(),key=lambda row:row[0])[:SLOT_OPEN_TRIAL_LIMIT]:
        tick()
        proposed=[target if b is source else replace(b,x=b.x+dx,y=b.y+dy,transition_pose_value=None)
            if b.sequence in group else b for b in boxes]
        geometry=p._placement_geometry_key(proposed)
        if geometry in seen:
            continue
        seen.add(geometry)
        candidate=p._refresh_fixed_plan_geometry(plan.pallet_id,proposed,reference.pallet,
            reference.support_ratio_threshold,reference.box_gap,reference.gripper)
        if candidate is None:
            continue
        p._diagnostic_count('slot_opening_geometries')
        yield candidate
        emitted+=1
        if emitted>=SLOT_OPEN_GEOMETRY_LIMIT:
            return


def _row(root,boxes,dx,dy,gap):
    """Only the strip parallel to motion, not the whole contact component."""
    from .structural import _has_lateral_contact
    eligible=[b for b in boxes if abs(b.z-root.z)<=EPS and abs(b.height-root.height)<=EPS
        and ((dx and abs(b.y-root.y)<=EPS and abs(b.front-root.front)<=EPS)
             or (dy and abs(b.x-root.x)<=EPS and abs(b.right-root.right)<=EPS))]
    group={root.sequence}
    while True:
        added={b.sequence for b in eligible if b.sequence not in group and any(
            _has_lateral_contact(b,c,gap) for c in eligible if c.sequence in group)}
        if not added:
            return group
        group.update(added)


def _conditional(plan,roots,dx,dy,anchor,reference,offsets=None):
    """Preserve legal stationary children; independently re-seat only failures."""
    from . import packing as p
    placed=[]
    for original in sorted(plan.placements,key=lambda b:b.sequence):
        forced=original.sequence in roots
        ox,oy=(offsets or {}).get(original.sequence,(dx,dy))
        trial=replace(original,x=original.x+ox,y=original.y+oy,transition_pose_value=None) if forced else original
        def legal(b):
            if b.x < -EPS or b.y < -EPS or b.right>reference.pallet.length+EPS or b.front>reference.pallet.width+EPS:
                return False
            if any(not p._boxes_respect_gap(b,c,reference.box_gap) for c in placed):
                return False
            support,_=p.calculate_support(b.x,b.y,b.z,b.length,b.width,placed)
            return support+EPS>=reference.support_ratio_threshold
        if not legal(trial):
            if forced or original.sequence==anchor:
                return None
            parents=[c for c in placed if abs(c.top-original.z)<=EPS]
            xs={original.x,original.x+dx}
            ys={original.y,original.y+dy}
            for parent in parents:
                xs.update((parent.x,parent.right-original.length,
                    (parent.x+parent.right-original.length)/2))
                ys.update((parent.y,parent.front-original.width,
                    (parent.y+parent.front-original.width)/2))
            xs=sorted(xs,key=lambda x:(abs(x-original.x),x))[:6]
            ys=sorted(ys,key=lambda y:(abs(y-original.y),y))[:6]
            options=[]
            for x in xs:
                for y in ys:
                    b=replace(original,x=x,y=y,transition_pose_value=None)
                    if legal(b):
                        support,_=p.calculate_support(x,y,b.z,b.length,b.width,placed)
                        options.append(((abs(x-original.x)+abs(y-original.y),-support,y,x),b))
            if not options:
                return None
            trial=min(options,key=lambda row:row[0])[1]
        placed.append(trial)
    return p._refresh_fixed_plan_geometry(plan.pallet_id,placed,reference.pallet,
        reference.support_ratio_threshold,reference.box_gap,reference.gripper)


def _upper_offsets(boxes,upper,roots,dx,dy,gap):
    """Upper strips may travel different distances; fixed walls never move.

    Clamp forward members against fixed obstacles, then propagate the free
    distance backwards through only intersecting lanes, not a rigid contact
    component. This preserves staggered rows without moving the target wall.
    """
    axis=0 if dx else 1
    desired=dx if dx else dy
    members=[b for b in boxes if b.sequence in upper]
    fixed=[b for b in boxes if b.sequence not in upper|roots]
    shifts={b.sequence:desired for b in members}
    def interval(b):
        return (b.x,b.right) if axis==0 else (b.y,b.front)
    def lane(a,b):
        return min(a.top,b.top)>max(a.z,b.z)+EPS and (
            min(a.front,b.front)>max(a.y,b.y)+EPS if axis==0
            else min(a.right,b.right)>max(a.x,b.x)+EPS)
    for b in members:
        lo,hi=interval(b)
        for peer in fixed:
            if not lane(b,peer):
                continue
            pl,ph=interval(peer)
            if desired>0 and pl>=hi-EPS:
                shifts[b.sequence]=min(shifts[b.sequence],max(0.,pl-gap-hi))
            elif desired<0 and ph<=lo+EPS:
                shifts[b.sequence]=max(shifts[b.sequence],min(0.,ph+gap-lo))
    for _ in members:
        changed=False
        for rear in members:
            for front in members:
                if rear is front or not lane(rear,front):
                    continue
                rl,rh=interval(rear);fl,fh=interval(front)
                if rh>fl+EPS:
                    continue
                slack=max(0.,fl-rh-gap)
                if desired>0:
                    value=min(shifts[rear.sequence],shifts[front.sequence]+slack)
                    changed|=value<shifts[rear.sequence]-EPS
                    shifts[rear.sequence]=value
                else:
                    value=max(shifts[front.sequence],shifts[rear.sequence]-slack)
                    changed|=value>shifts[front.sequence]+EPS
                    shifts[front.sequence]=value
        if not changed:
            break
    return {seq:(value,0.) if axis==0 else (0.,value) for seq,value in shifts.items()}


def candidates(plan,reference,tick):
    from . import packing as p, structural as s
    boxes=plan.placements
    generated=0
    for candidate in slot_opening_candidates(plan,reference,tick):
        generated+=1
        yield candidate
    events=set()
    for root in boxes:
        for peer in boxes:
            if root is peer:
                continue
            for dx,dy in s._contact_offsets(root,peer,reference.box_gap):
                distance=abs(dx)+abs(dy)
                if EPS<distance<=p.ADAPTIVE_FACE_GAP_LIMIT_MM+EPS:
                    roots=_row(root,boxes,dx,dy,reference.box_gap)
                    if peer.sequence not in roots:
                        events.add((int(root.z>EPS),round(distance,6),round(dx,6),round(dy,6),
                                    tuple(sorted(roots)),peer.sequence))
    # Reserve both ground and upper events, rather than letting tiny upper
    # moves crowd a material ground-strip closure out of the event allowance.
    ordered=[]
    pools=[sorted(e for e in events if e[0]==category) for category in (0,1)]
    for i in range(EVENT_LIMIT//2):
        for pool in pools:
            if i<len(pool):
                ordered.append(pool[i])
    seen=set()
    for _category,_distance,dx,dy,roots,anchor in ordered:
        tick()
        roots=set(roots)
        variants=[roots]
        # Optional direct upper neighbours are a separate beneficial proposal,
        # even when leaving every upper carton fixed is already support-legal.
        upper={b.sequence for b in boxes if b.sequence not in roots and b.sequence!=anchor
            and any(parent.sequence in roots and abs(parent.top-b.z)<=EPS
                    and p._footprints_overlap(parent,b) for parent in boxes)}
        if upper:
            variants.append(roots|upper)
            for z in sorted({b.z for b in boxes if b.sequence in upper}):
                variants.append(roots|{b.sequence for b in boxes if b.sequence in upper and abs(b.z-z)<=EPS})
        for selected in variants:
            signature=(dx,dy,tuple(sorted(selected)))
            if signature in seen:
                continue
            seen.add(signature)
            optional=selected-roots
            offsets=_upper_offsets(boxes,optional,roots,dx,dy,reference.box_gap) if optional else None
            candidate=_conditional(plan,selected,dx,dy,anchor,reference,offsets)
            if candidate is None:
                continue
            generated+=1
            p._diagnostic_count('conditional_assembly_geometries')
            yield candidate
            if generated>=GEOMETRY_LIMIT:
                return
