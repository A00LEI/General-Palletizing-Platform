"""Bounded structural repairs: whole SKU columns, not coordinate nudges."""
from dataclasses import replace
from functools import lru_cache
import math

from .models import PalletPlan

EPSILON = 1e-7
BATCH_TRANSLATION_LIMIT = 12
BATCH_REPAIR_LIMIT = 3
# Preserve the old candidate allowance; new upper contacts have their own
# bounded allowance and cannot displace ground contacts or support alignment.
LEGACY_ASSEMBLY_CANDIDATE_LIMIT = 16
UPPER_CONTACT_CANDIDATE_LIMIT = 8
UPPER_CONTACT_PREFILTER_LIMIT = 32
UPPER_CONTACT_PATH_LIMIT = 3
ASSEMBLY_CANDIDATE_LIMIT = LEGACY_ASSEMBLY_CANDIDATE_LIMIT + UPPER_CONTACT_CANDIDATE_LIMIT
ASSEMBLY_MOVE_LIMIT = 2
# Retain the former worst-case path allowance (2 rounds x 3 trials), but
# allocate it across successful neighbourhoods instead of stopping after two
# successes while most of that allowance is unused.
ASSEMBLY_PATH_BUDGET = ASSEMBLY_MOVE_LIMIT * UPPER_CONTACT_PATH_LIMIT
LOW_ENTRY_HEIGHT_RATIO = 0.25
HIGH_WALL_DEPTH_RATIO = 0.5


def _geometry(boxes):
    return tuple(sorted((b.x,b.y,b.z,b.length,b.width,b.height) for b in boxes))


@lru_cache(maxsize=4096)
def _closed_area(rectangles, gap):
    """Only bounded holes; flood-fill exterior including open concavities."""
    # Topology uses the same small geometric resolution as lateral contact.
    # Raw binary-float endpoints otherwise create ~1e-13 exterior channels
    # after rigid translation. Cluster a bounded span (not transitive chains),
    # leaving genuine openings > EPSILON intact. This affects soft metrology
    # ONLY: no carton coordinate or collision/support tolerance is changed.
    def canonical(values):
        mapping = {}
        anchor = None
        for value in sorted(set(values)):
            if anchor is None or value-anchor > EPSILON:
                anchor = value
            mapping[value] = anchor
        return mapping
    cx = canonical(v for r in rectangles for v in r[:2])
    cy = canonical(v for r in rectangles for v in r[2:])
    rectangles = {(cx[a],cx[b],cy[c],cy[d]) for a,b,c,d in rectangles
                  if cx[b]>cx[a] and cy[d]>cy[c]}
    # Neutralise prescribed process seams, including seam intersections.
    for _ in range(2 if gap>EPSILON else 0):
        extra = set()
        source = sorted(rectangles)
        for i,a in enumerate(source):
            for b in source[i+1:]:
                left,right = (a,b) if a[0]<=b[0] else (b,a)
                lo,hi = max(a[2],b[2]),min(a[3],b[3])
                if EPSILON<right[0]-left[1]<=gap+EPSILON and hi>lo+EPSILON:
                    extra.add((left[1],right[0],lo,hi))
                bottom,top = (a,b) if a[2]<=b[2] else (b,a)
                lo,hi = max(a[0],b[0]),min(a[1],b[1])
                if EPSILON<top[2]-bottom[3]<=gap+EPSILON and hi>lo+EPSILON:
                    extra.add((lo,hi,bottom[3],top[2]))
        rectangles.update(extra)
    xs = sorted({x for r in rectangles for x in r[:2]})
    ys = sorted({y for r in rectangles for y in r[2:]})
    if len(xs)<2 or len(ys)<2:
        return 0.0
    xi,yi = {v:i for i,v in enumerate(xs)},{v:i for i,v in enumerate(ys)}
    occupied = {(i,j) for x0,x1,y0,y1 in rectangles
                for i in range(xi[x0],xi[x1]) for j in range(yi[y0],yi[y1])}
    nx,ny = len(xs)-1,len(ys)-1
    stack = [(i,j) for i in range(nx) for j in range(ny)
             if (i in (0,nx-1) or j in (0,ny-1)) and (i,j) not in occupied]
    exterior = set(stack)
    while stack:
        i,j = stack.pop()
        for node in ((i-1,j),(i+1,j),(i,j-1),(i,j+1)):
            if (0<=node[0]<nx and 0<=node[1]<ny and node not in occupied and node not in exterior):
                exterior.add(node)
                stack.append(node)
    return sum((xs[i+1]-xs[i])*(ys[j+1]-ys[j]) for i in range(nx) for j in range(ny)
               if (i,j) not in occupied and (i,j) not in exterior)


@lru_cache(maxsize=8192)
def _material_score(geometry, pallet, gap):
    """Closed void volume and actual lateral contact, not envelope shrinkage."""
    levels = sorted({v for b in geometry for v in (b[2],b[2]+b[5])})
    void = 0.0
    for lo,hi in zip(levels,levels[1:]):
        z=(lo+hi)/2
        active = tuple(sorted((x,x+l,y,y+w) for x,y,bz,l,w,h in geometry if bz<=z<bz+h))
        void += (hi-lo)*_closed_area(active,gap)
    contact = 0.0
    for i,(x,y,z,l,w,h) in enumerate(geometry):
        for bx,by,bz,bl,bw,bh in geometry[i+1:]:
            overlap_z=min(z+h,bz+bh)-max(z,bz)
            if overlap_z<=EPSILON:
                continue
            if abs(max(bx-(x+l),x-(bx+bl))-gap)<=EPSILON:
                contact += overlap_z*max(0.0,min(y+w,by+bw)-max(y,by))
            if abs(max(by-(y+w),y-(by+bw))-gap)<=EPSILON:
                contact += overlap_z*max(0.0,min(x+l,bx+bl)-max(x,bx))
    return (round(void/(pallet.length*pallet.width*pallet.max_height),8),
            -round(contact/(pallet.length*pallet.width),8))


def material_score(boxes,pallet,gap):
    return _material_score(_geometry(boxes),pallet,gap)


def material_gain(before,after,pallet,gap):
    a,b=material_score(before,pallet,gap),material_score(after,pallet,gap)
    return b[0]<a[0]-EPSILON or (b[0]<=a[0]+EPSILON and b[1]<a[1]-EPSILON)


def _support_nonregressive(before,after):
    old={(b.order_id,b.box_index):b for b in before.placements}
    return len(old)==len(after.placements) and all((b.order_id,b.box_index) in old
        and b.support_ratio>=old[b.order_id,b.box_index].support_ratio-1e-6
        and b.load_path_support_ratio>=old[b.order_id,b.box_index].load_path_support_ratio-1e-6
        for b in after.placements)


def open_entry_certificate(plan,gripper):
    """Additional box+tool access check, NOT full robot reachability.

    For every already certified final MoveL, verify a vertical swept corridor
    from above the current stack to its transition pose. This grants no
    permission to ignore the squeeze rule, collision or support validator.
    """
    from .approach import transition_path_is_clear
    previous=[]
    for b in sorted(plan.placements,key=lambda item:item.sequence):
        if b.transition_pose_value is None:
            return False
        pose=b.transition_pose
        at_transition=replace(b,x=pose[0]-b.length/2,y=pose[1]-b.width/2,
                              z=pose[2]-b.height,transition_pose_value=None)
        roof=max([pose[2],*(other.top+b.height+gripper.body_height for other in previous)])+1.0
        entry=(pose[0],pose[1],roof,*pose[3:])
        if not transition_path_is_clear(entry,at_transition,previous,gripper):
            return False
        previous.append(b)
    return True


def _assembly_score(plan,pallet,gap):
    from . import packing as p
    return (*material_score(plan.placements,pallet,gap),
        int(p._upper_balance_score(plan.placements,pallet)[0]>EPSILON),
        round(sum(1-b.support_ratio for b in plan.placements),8),
        round(sum(1-b.load_path_support_ratio for b in plan.placements),8),
        *p._upper_balance_score(plan.placements,pallet),
        p._slab_internal_void_score(plan.placements,pallet,gap),
        p._placement_geometry_key(plan.placements))


def _record_change(before,after,reference,reason,certificate_squeeze_clearance_mm=None):
    from . import packing as p
    diagnostics=p._ACTIVE_DIAGNOSTICS.get()
    if diagnostics is None:
        return
    old={(b.order_id,b.box_index):b for b in before.placements}
    old_risk=p._state_robot_risk_score(p._SearchState((p._SearchPallet(tuple(before.placements)),),()))
    new_risk=p._state_robot_risk_score(p._SearchState((p._SearchPallet(tuple(after.placements)),),()))
    diagnostics.compaction_moves.append(dict(pallet_id=before.pallet_id,reason=reason,
        access_certificate='box_tool_vertical_entry_and_final_segment',
        certificate_squeeze_clearance_mm=certificate_squeeze_clearance_mm,
        pressure_before=old_risk,pressure_after=new_risk,
        same_sku_reordered=any(b.sequence!=old[b.order_id,b.box_index].sequence for b in after.placements),
        low_entry_before=_reference_low_entry(reference,[before]),
        low_entry_after=_reference_low_entry(reference,[after]),
        material_before=material_score(before.placements,reference.pallet,reference.box_gap),
        material_after=material_score(after.placements,reference.pallet,reference.box_gap),
        moved_boxes=[dict(sku=b.order_id,box_index=b.box_index,
            delta_mm=[round(getattr(b,axis)-getattr(old[b.order_id,b.box_index],axis),6) for axis in ('x','y','z')],
            old_sequence=old[b.order_id,b.box_index].sequence,new_sequence=b.sequence)
            for b in after.placements if (b.sequence,b.x,b.y,b.z,b.rotation_z_deg)!=(
                old[b.order_id,b.box_index].sequence,old[b.order_id,b.box_index].x,
                old[b.order_id,b.box_index].y,old[b.order_id,b.box_index].z,old[b.order_id,b.box_index].rotation_z_deg)]))


def _local_other_sku_roof(box, previous, gripper):
    """Same local cardinal influence as endpoint pressure, not global roof."""
    x,y,tool_z,length,width=gripper.approach_envelope(box)
    right,front=x+length,y+width
    radius=max(length,width,gripper.length,gripper.width)/2.0+150.0
    roof=0.0
    for peer in previous:
        if peer.order_id==box.order_id or peer.top<=tool_z+EPSILON:
            continue
        overlap_x=x<peer.right-EPSILON and right>peer.x+EPSILON
        overlap_y=y<peer.front-EPSILON and front>peer.y+EPSILON
        if overlap_x and overlap_y:
            roof=max(roof,peer.top)
        elif overlap_y:
            distance=max(0.0,x-peer.right,peer.x-right)
            if distance<=radius+EPSILON:
                roof=max(roof,peer.top)
        elif overlap_x:
            distance=max(0.0,y-peer.front,peer.y-front)
            if distance<=radius+EPSILON:
                roof=max(roof,peer.top)
    return roof


def low_entry_score(plans, pallet, *, strict_construction_height=False, gripper=None):
    """Local high-wall/low-entry events, not a robot collision certificate."""
    from .packing import ROBOT_ACCESS_SAFE_RISK
    if strict_construction_height and gripper is None:
        raise ValueError("Strict local entry scoring requires the actual gripper")
    depths = []
    for plan in plans:
        previous = []
        for box in sorted(plan.placements, key=lambda b: b.sequence):
            if (box.z < pallet.max_height * LOW_ENTRY_HEIGHT_RATIO
                    and box.robot_access_risk > ROBOT_ACCESS_SAFE_RISK):
                roof = (_local_other_sku_roof(box,previous,gripper) if strict_construction_height
                        else max((b.top for b in previous if b.order_id != box.order_id),default=0))
                depth = roof - box.z
                if depth > pallet.max_height * HIGH_WALL_DEPTH_RATIO:
                    depths.append(depth)
            previous.append(box)
    return (len(depths), round(max(depths,default=0),6), round(sum(depths),6))


def _reference_low_entry(reference, plans=None):
    return low_entry_score(reference.pallets if plans is None else plans, reference.pallet,
        strict_construction_height=reference.strict_construction_height, gripper=reference.gripper)


def pressure_direction_certificate(plan, reference):
    """Reuse already generated poses; do not run a second path search."""
    from .approach import ApproachSettings, transition_respects_squeeze_risks
    settings=ApproachSettings(reference.transition_height_factor,reference.transition_horizontal_factor,
        reference.vertical_approach_clearance,
        max(reference.squeeze_risk_clearance,ApproachSettings().squeeze_risk_clearance),
        reference.strict_construction_height)
    previous=[]
    for box in sorted(plan.placements,key=lambda b:b.sequence):
        if not transition_respects_squeeze_risks(box.transition_pose,box,previous,settings):
            return False
        previous.append(box)
    return True


def _floor_offsets(roots, fixed, pallet, gap):
    offsets = {(0.0,0.0)}
    for root in roots:
        for other in fixed:
            if other.z > EPSILON:
                continue
            if min(root.front,other.front)>max(root.y,other.y)+EPSILON:
                offsets.add((round(other.right+gap-root.x,6),0.0))
                offsets.add((round(other.x-gap-root.right,6),0.0))
            if min(root.right,other.right)>max(root.x,other.x)+EPSILON:
                offsets.add((0.0,round(other.front+gap-root.y,6)))
                offsets.add((0.0,round(other.y-gap-root.front,6)))
    return sorted((value for value in offsets if all(
        b.x+value[0]>=-EPSILON and b.right+value[0]<=pallet.length+EPSILON
        and b.y+value[1]>=-EPSILON and b.front+value[1]<=pallet.width+EPSILON
        for b in roots)), key=lambda v:(abs(v[0])+abs(v[1]),v[1],v[0]))[:BATCH_TRANSLATION_LIMIT]


def repair_low_entry_batches(reference, tick, _remaining_repairs=BATCH_REPAIR_LIMIT):
    """Remove optional high-platform dependence by rebuilding an entire SKU.

    Only existing uniform floor footprints are reused; a complete candidate
    must fit the same height and preserve every real identity. No SKU split,
    new pallet, wider search beam or relaxed support/path condition is used.
    """
    from . import packing as p
    from .repacking import _accept_geometry, _score
    from .quality import consider
    if _remaining_repairs<=0 or not _reference_low_entry(reference)[0]:
        return reference
    best = reference
    attempts = 0
    for plan_index in range(len(reference.pallets)):
        plan = best.pallets[plan_index]
        groups = {}
        for box in sorted(plan.placements,key=lambda b:b.sequence):
            groups.setdefault(box.order_id,[]).append(box)
        for sku, block in groups.items():
            if attempts >= _remaining_repairs:
                return best
            roots = sorted((b for b in block if b.z<=EPSILON),key=lambda b:(b.y,b.x,b.box_index))
            if not roots or len(block)<=len(roots):
                continue
            if not any(b.z>EPSILON and any(peer.order_id!=sku and abs(peer.top-b.z)<=EPSILON
                       and p._footprints_overlap(b,peer) for peer in plan.placements) for b in block):
                continue
            if len({(b.length,b.width,b.height,b.rotation_z_deg) for b in roots}) != 1:
                continue
            height = math.ceil(len(block)/len(roots))*roots[0].height
            if height > plan.used_height+EPSILON:
                continue
            attempts += 1
            fixed = [b for b in plan.placements if b.order_id!=sku]
            identities = sorted(b.box_index for b in block)
            candidates = []
            for dx,dy in _floor_offsets(roots,fixed,reference.pallet,reference.box_gap):
                tick()
                rebuilt = [replace(roots[i%len(roots)],box_index=identity,
                    x=roots[i%len(roots)].x+dx,y=roots[i%len(roots)].y+dy,
                    z=(i//len(roots))*roots[0].height,transition_pose_value=None)
                    for i,identity in enumerate(identities)]
                boxes = [b for key,items in groups.items() for b in (rebuilt if key==sku else items)]
                boxes = [replace(b,sequence=i+1,transition_pose_value=None) for i,b in enumerate(boxes)]
                proposed = list(best.pallets)
                reordered = p._reschedule_pallet_order_blocks(PalletPlan(plan.pallet_id,boxes),
                    best.support_ratio_threshold,best.gripper,best.pallet,best.box_gap,
                    best.strict_construction_height)
                if reordered is None:
                    continue
                proposed[plan_index] = reordered
                # All other pallets retain their exact cached poses. The
                # independent validator still checks GLOBAL SKU continuity.
                checked = consider(best,proposed,'low_entry_batch')
                p._diagnostic_count('structural_batch_candidates')
                if checked is best:
                    continue
                candidates.append(checked)
            if candidates:
                best = min(candidates,key=_score)
                _record_change(plan,best.pallets[plan_index],best,'structural_batch_rebuild')
                p._diagnostic_count('structural_batch_repairs')
                # Subsequent groups must not rebuild against stale geometry.
                return repair_low_entry_batches(best,tick,_remaining_repairs-attempts)
    return best


class _AssemblyCandidate(list):
    """Keep the existing list interface while carrying an internal event kind."""

    def __init__(self, boxes, repair_kind):
        super().__init__(boxes)
        self.repair_kind = repair_kind


def _assembly_rejected(reason):
    from . import packing as p
    p._diagnostic_count('structural_assembly_rejected_' + reason)


def _contact_offsets(box, other, gap):
    """True side-face events at ANY overlapping height, not equal box bases."""
    overlap_z = min(box.top, other.top) - max(box.z, other.z)
    if overlap_z <= EPSILON:
        return ()
    offsets = []
    if min(box.front, other.front) > max(box.y, other.y) + EPSILON:
        if box.right <= other.x + EPSILON:
            offsets.append((other.x - gap - box.right, 0.0))
        elif other.right <= box.x + EPSILON:
            offsets.append((other.right + gap - box.x, 0.0))
    if min(box.right, other.right) > max(box.x, other.x) + EPSILON:
        if box.front <= other.y + EPSILON:
            offsets.append((0.0, other.y - gap - box.front))
        elif other.front <= box.y + EPSILON:
            offsets.append((0.0, other.front + gap - box.y))
    return tuple(offsets)


def _has_lateral_contact(box, other, gap):
    if min(box.top, other.top) <= max(box.z, other.z) + EPSILON:
        return False
    x_gap = max(0.0, other.x - box.right, box.x - other.right)
    y_gap = max(0.0, other.y - box.front, box.y - other.front)
    return ((x_gap <= gap + EPSILON and min(box.front, other.front) > max(box.y, other.y) + EPSILON)
            or (y_gap <= gap + EPSILON and min(box.right, other.right) > max(box.x, other.x) + EPSILON))


def _level_contact_groups(boxes, gap):
    """Rigid face-connected levels, including mixed rotations and SKU names.

    Matching row origins misses the fourth member of a 0/90-degree ring.
    Splitting that ring can falsely improve a closed-hole score by opening
    the hole to the exterior; preserve its real lateral connections instead.
    """
    parent = {b.sequence: b.sequence for b in boxes}

    def find(value):
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    for i, box in enumerate(boxes):
        for other in boxes[i + 1:]:
            if abs(box.z - other.z) > EPSILON:
                continue
            x_gap = max(0.0, other.x - box.right, box.x - other.right)
            y_gap = max(0.0, other.y - box.front, box.y - other.front)
            if ((x_gap <= gap + EPSILON and min(box.front, other.front) > max(box.y, other.y) + EPSILON)
                    or (y_gap <= gap + EPSILON and min(box.right, other.right) > max(box.x, other.x) + EPSILON)):
                parent[find(other.sequence)] = find(box.sequence)
    groups = {}
    for box in boxes:
        groups.setdefault(find(box.sequence), set()).add(box.sequence)
    return {box.sequence: groups[find(box.sequence)] for box in boxes}


def _upper_contact_component(root, boxes, contacts, descendants, dx, dy, gap):
    """Close under level contacts, support descendants and lateral blockers."""
    from . import packing as p
    group = set(contacts[root.sequence])
    while True:
        before = set(group)
        for sequence in tuple(group):
            for peer in contacts[sequence]:
                group.update(descendants[peer])
        group = p._expand_lateral_translation_component(
            root, group, boxes, dx, dy, 0, gap, descendants)
        if group == before:
            return tuple(sorted(group))


def _upper_contact_prefilter(before, shifted, pallet, gap):
    """Reject impossible moves before allocating full geometry/path replays.

    This is not a safety certificate. Full replay still checks every box,
    including unmoved boxes whose supporting interface might have changed.
    """
    from . import packing as p
    old = {b.sequence: b for b in before}
    moved = [b for b in shifted if (b.x, b.y) != (old[b.sequence].x, old[b.sequence].y)]
    if any(b.x < -EPSILON or b.y < -EPSILON or b.right > pallet.length + EPSILON
           or b.front > pallet.width + EPSILON for b in moved):
        _assembly_rejected('bounds_prefilter')
        return False
    moved_ids = {b.sequence for b in moved}
    fixed = [b for b in shifted if b.sequence not in moved_ids]
    for box in moved:
        for other in fixed:
            if not p._boxes_respect_gap(box, other, gap):
                _assembly_rejected('collision_prefilter')
                return False
            # Contacts at DIFFERENT base heights are not members of the same
            # layer graph. Do not sever those real links to turn a bounded
            # hole into an exterior crack and claim a spurious material gain.
            if (_has_lateral_contact(old[box.sequence], old[other.sequence], gap)
                    and not _has_lateral_contact(box, other, gap)):
                _assembly_rejected('broken_lateral_contact')
                return False
    previous = []
    for box in sorted(shifted, key=lambda b: b.sequence):
        if box.sequence in moved_ids:
            support, _center = p.calculate_support(
                box.x, box.y, box.z, box.length, box.width, previous)
            if support < old[box.sequence].support_ratio - 1e-6:
                _assembly_rejected('support_prefilter')
                return False
        previous.append(box)
    if not material_gain(before, shifted, pallet, gap):
        _assembly_rejected('material_prefilter')
        return False
    return True


def _assembly_candidates(plan,pallet,gap):
    """Support anchors and ground/upper side contacts, with whole descendants.

    Existing ground/alignment events keep their complete original allowance.
    New upper contacts do not require an existing support deficit or matching
    SKU, orientation or base height. Only exact face events are considered;
    candidate budgets, not an arbitrary gap size, bound the new work. Normal
    replay decides whether every affected box remains safe.
    """
    from . import packing as p
    boxes=plan.placements
    descendants={b.sequence:p._support_descendant_sequences(b,boxes) for b in boxes}
    proposals=set()
    for box in boxes:
        if box.z>EPSILON and box.support_ratio<1-1e-6:
            for support in boxes:
                if (support.order_id==box.order_id and abs(support.top-box.z)<=EPSILON
                        and abs(support.length-box.length)<=EPSILON and abs(support.width-box.width)<=EPSILON):
                    dx,dy=round(support.x-box.x,6),round(support.y-box.y,6)
                    layer=[b for b in boxes if b.order_id==box.order_id and abs(b.z-box.z)<=EPSILON]
                    for members in ({box.sequence},set(b.sequence for b in layer)):
                        group=set().union(*(descendants[s] for s in members))
                        proposals.add((1,abs(dx)+abs(dy),dx,dy,tuple(sorted(group))))
        if box.z<=EPSILON:
            for other in boxes:
                if other.z>EPSILON or other.sequence==box.sequence:
                    continue
                offsets=[]
                if min(box.front,other.front)>max(box.y,other.y)+EPSILON:
                    offsets.extend(((other.right+gap-box.x,0),(other.x-gap-box.right,0)))
                if min(box.right,other.right)>max(box.x,other.x)+EPSILON:
                    offsets.extend(((0,other.front+gap-box.y),(0,other.y-gap-box.front)))
                for dx,dy in offsets:
                    if EPSILON<abs(dx)+abs(dy)<=150:
                        group=p._expand_lateral_translation_component(box,descendants[box.sequence],
                            boxes,dx,dy,0,gap,descendants)
                        proposals.add((0,abs(dx)+abs(dy),round(dx,6),round(dy,6),tuple(sorted(group))))
    seen=set()
    legacy_count=0
    for _,distance,dx,dy,group in sorted(proposals):
        if distance<=EPSILON or (dx,dy,group) in seen:
            continue
        if legacy_count>=LEGACY_ASSEMBLY_CANDIDATE_LIMIT:
            break
        seen.add((dx,dy,group))
        legacy_count+=1
        yield _AssemblyCandidate(
            [replace(b,x=round(b.x+dx,6),y=round(b.y+dy,6),transition_pose_value=None)
             if b.sequence in group else b for b in boxes], 'existing')

    # Cheap face events first; do not expand every far-away pair into a full
    # dependency graph before applying the new category's fixed work limit.
    upper_proposals = set()
    contacts = _level_contact_groups(boxes, gap)
    by_sequence = {b.sequence: b for b in boxes}
    initial_groups = {}
    for box in boxes:
        if box.z <= EPSILON:
            continue
        representative = min(contacts[box.sequence])
        if representative not in initial_groups:
            initial_groups[representative] = set().union(
                *(descendants[seq] for seq in contacts[box.sequence]))
        initial = initial_groups[representative]
        for other in boxes:
            if other.sequence in initial:
                continue
            for dx, dy in _contact_offsets(box, other, gap):
                dx, dy = round(dx, 6), round(dy, 6)
                distance = abs(dx) + abs(dy)
                if distance <= EPSILON:
                    continue
                if any(by_sequence[seq].x + dx < -EPSILON
                       or by_sequence[seq].y + dy < -EPSILON
                       or by_sequence[seq].right + dx > pallet.length + EPSILON
                       or by_sequence[seq].front + dy > pallet.width + EPSILON for seq in initial):
                    continue
                upper_proposals.add((distance, dx, dy, representative))
    count = 0
    for _attempt, (_distance, dx, dy, representative) in enumerate(sorted(upper_proposals)):
        if _attempt >= UPPER_CONTACT_PREFILTER_LIMIT or count >= UPPER_CONTACT_CANDIDATE_LIMIT:
            break
        p._diagnostic_count('structural_upper_contact_component_expansions')
        group = _upper_contact_component(by_sequence[representative], boxes, contacts,
            descendants, dx, dy, gap)
        if (dx, dy, group) in seen:
            continue
        seen.add((dx, dy, group))
        shifted = [replace(b, x=round(b.x + dx, 6), y=round(b.y + dy, 6),
                           transition_pose_value=None) if b.sequence in group else b for b in boxes]
        if not _upper_contact_prefilter(boxes, shifted, pallet, gap):
            continue
        count += 1
        p._diagnostic_count('structural_upper_contact_candidates')
        yield _AssemblyCandidate(shifted, 'upper_contact')


def _pressure_increased(before, after):
    from . import packing as p
    old = p._state_robot_risk_score(p._SearchState((p._SearchPallet(tuple(before.placements)),), ()))
    new = p._state_robot_risk_score(p._SearchState((p._SearchPallet(tuple(after.placements)),), ()))
    return any(b > a + EPSILON for a, b in zip(old[:2], new[:2]))


def _nonincreasing_components(before, after):
    """No lexicographic improvement may hide regression in another guard."""
    for old, new in zip(before, after):
        if isinstance(old, (tuple, list)):
            if not _nonincreasing_components(old, new):
                return False
        elif new > old + EPSILON:
            return False
    return len(before) == len(after)


def _certify_assembly_candidate(reference, index, candidate, pressure_trade):
    """One changed-pallet path replay, with an extra pressure-trade certificate.

    Zero still disables the user's ordinary squeeze rule. A *new* severe
    pressure trade additionally needs at least the default directional margin
    as a local optimisation certificate; original settings and other pallets
    remain untouched. This is not a complete robot-joint safety model.
    """
    from . import packing as p
    from .approach import (ApproachPathError, ApproachSettings, assign_transition_poses,
                           transition_respects_squeeze_risks)
    from .repacking import _accept_geometry
    if not pressure_trade:
        plans = list(reference.pallets)
        plans[index] = candidate
        return _accept_geometry(reference, plans), reference.squeeze_risk_clearance
    clearance = max(reference.squeeze_risk_clearance, ApproachSettings().squeeze_risk_clearance)
    settings = ApproachSettings(reference.transition_height_factor,
        reference.transition_horizontal_factor, reference.vertical_approach_clearance, clearance,
        reference.strict_construction_height)
    try:
        scheduled = assign_transition_poses([candidate],
            support_threshold=reference.support_ratio_threshold,
            gripper=reference.gripper, settings=settings)[0]
    except ApproachPathError:
        _assembly_rejected('pressure_direction_path_certificate')
        return None, clearance
    previous = []
    for box in scheduled.placements:
        if not transition_respects_squeeze_risks(box.transition_pose, box, previous, settings):
            _assembly_rejected('pressure_direction_replay')
            return None, clearance
        previous.append(box)
    plans = list(reference.pallets)
    plans[index] = scheduled
    # Identity reuse avoids generating the same paths twice. The shared gate
    # still independently replays all hard geometry/quantity/global-SKU rules
    # under the ORIGINAL user settings, including unchanged prefix pallets.
    certified = replace(reference, pallets=plans)
    return _accept_geometry(certified, plans), clearance


def repair_support_assemblies(reference,tick,checkpoint=None,*,plan_indices=None):
    """Shape-diverse proposals, one common merit/certificate/commit policy."""
    from . import packing as p, assemblies
    from .quality import consider,plan_key,improves_plan,count_event
    best=reference
    checkpoint=checkpoint or (lambda:None)
    for index in range(len(best.pallets)):
        if plan_indices is not None and index not in plan_indices:
            continue
        path_trials=0
        seen_states=set()
        while path_trials<ASSEMBLY_PATH_BUDGET:
            start=best
            before=best.pallets[index]
            state=p._placement_geometry_key(before.placements)
            if state in seen_states:
                break
            seen_states.add(state)
            proposals={}
            try:
                generators=(
                    ((q,'conditional') for q in assemblies.candidates(before,best,tick)),
                    ((p._refresh_fixed_plan_geometry(before.pallet_id,boxes,best.pallet,
                        best.support_ratio_threshold,best.box_gap,best.gripper),
                      getattr(boxes,'repair_kind','existing'))
                     for boxes in _assembly_candidates(before,best.pallet,best.box_gap)))
                for generator in generators:
                    for candidate,family in generator:
                        checkpoint()
                        tick()
                        if candidate is not None and improves_plan(before,candidate,best.pallet,best.box_gap):
                            proposals[p._placement_geometry_key(candidate.placements)]=(candidate,family)
                ranked=sorted(proposals.values(),key=lambda row:plan_key(row[0],best.pallet,best.box_gap))
                selected=[]
                families=set()
                for row in ranked:
                    if row[1] not in families:
                        families.add(row[1])
                        selected.append(row)
                selected.extend(row for row in ranked if not any(row is old for old in selected))
                allowance=min(UPPER_CONTACT_PATH_LIMIT,ASSEMBLY_PATH_BUDGET-path_trials)
                for candidate,_family in selected[:allowance]:
                    checkpoint()
                    tick()
                    plans=list(best.pallets)
                    plans[index]=candidate
                    path_trials+=1
                    p._diagnostic_count('structural_assembly_path_replays')
                    checked=consider(best,plans,'conditional_assembly')
                    if checked is not best:
                        best=checked  # Latch before any post-path budget check.
                        _record_change(before,checked.pallets[index],checked,
                            'conditional_support_assembly',checked.squeeze_risk_clearance)
                        checkpoint()
                        break
                    checkpoint()
                if best is start:
                    break
            except p.OptimizationBudgetExceeded as error:
                return replace(best,termination_reason=error.reason)
        count_event('assembly_path_allowance_used',path_trials)
        if path_trials>=ASSEMBLY_PATH_BUDGET:
            count_event('assembly_path_allowance_exhausted')
    return best
