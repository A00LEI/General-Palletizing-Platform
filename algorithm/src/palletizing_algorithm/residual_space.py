"""Space-shaped local blocks; geometry/path validation remains authoritative."""
from functools import lru_cache
import math

from .layer_blocks import SkuBlockSlot, SkuLayerBlock

EPS = 1e-7
METROLOGY_VERSION = 'bounded-axis-topology-v1'


@lru_cache(maxsize=4096)
def open_rectangles(length, width, bounds, gap):
    """Maximal axis-aligned open hints; overlapping hints are intentional.

    Splitting each intersected rectangle in four preserves horizontal AND
    vertical alternatives. A one-axis slice misses rectangles spanning cuts.
    Containment pruning changes hints only, never physical collision rules.
    """
    free = [(0.,0.,length,width)]
    for a,b,c,d in sorted(set(bounds)):
        a,b,c,d=max(0.,a-gap),min(length,b+gap),max(0.,c-gap),min(width,d+gap)
        if b<=a+EPS or d<=c+EPS:
            continue
        split = set()
        for x,y,w,h in free:
            r,t=x+w,y+h
            if b<=x+EPS or a>=r-EPS or d<=y+EPS or c>=t-EPS:
                split.add((x,y,w,h))
                continue
            if a>x+EPS: split.add((x,y,a-x,h))
            if b<r-EPS: split.add((b,y,r-b,h))
            if c>y+EPS: split.add((x,y,w,c-y))
            if d<t-EPS: split.add((x,d,w,t-d))
        ordered=sorted(split,key=lambda r:(-r[2]*r[3],r))
        free=[]
        for r in ordered:
            if not any(r[0]>=q[0]-EPS and r[1]>=q[1]-EPS
                       and r[0]+r[2]<=q[0]+q[2]+EPS and r[1]+r[3]<=q[1]+q[3]+EPS for q in free):
                free.append(r)
    return tuple(sorted(free))


@lru_cache(maxsize=2048)
def support_deck_regions(geometry, length, width, gap, minimum_z=0.0,
                         include_ground=True, maximal=True):
    """Common ground/real-height deck hints, NOT a support certificate.

    Geometry is (left,right,back,front,bottom,top). Higher carton projections
    block these open-entry hints; exact union support, strict construction and
    continuous tool/carton paths remain the callers' authoritative checks.
    Deck bounds may contain holes: never infer 100% support from a rectangle.
    """
    result = set()
    for z in sorted({0.0, *(b[5] for b in geometry)}):
        if z<=EPS and not include_ground:
            continue
        if z+EPS < minimum_z:
            continue
        if z <= EPS:
            decks = [(0.0, length, 0.0, width)]
        else:
            supporting = [b for b in geometry if abs(b[5]-z)<=EPS]
            if not supporting:
                continue
            decks = [(min(b[0] for b in supporting),max(b[1] for b in supporting),
                      min(b[2] for b in supporting),max(b[3] for b in supporting))]
        obstacles = tuple(sorted({b[:4] for b in geometry if b[5]>z+EPS}))
        rectangles=(open_rectangles if maximal else _floor_regions)(length,width,obstacles,gap)
        for x,y,w,h in rectangles:
            for sx,ex,sy,ey in decks:
                left,back,right,front = max(x,sx),max(y,sy),min(x+w,ex),min(y+h,ey)
                if right>left+EPS and front>back+EPS:
                    result.add((z,left,back,right-left,front-back))
    return tuple(sorted(result))


@lru_cache(maxsize=4096)
def _floor_regions(length, width, bounds, gap):
    """Empty XY strips in both sweep directions, including interior channels.

    Project every existing box, including upper overhangs. This deliberately
    proposes only unobstructed floor channels, not tunnels under another box.
    """
    rectangles = []
    for transpose in (False, True):
        sx, sy = (width, length) if transpose else (length, width)
        occupied = [(y, t, x, r) if transpose else (x, r, y, t)
                    for x, r, y, t in bounds]
        inflated = [(max(0, a-gap), min(sx, b+gap), max(0, c-gap), min(sy, d+gap))
                    for a, b, c, d in occupied]
        cuts = sorted({0.0, sx, *(a for a, b, c, d in inflated),
                       *(b for a, b, c, d in inflated)})
        for lo, hi in zip(cuts, cuts[1:]):
            intervals = sorted((c, d) for a, b, c, d in inflated
                               if a < hi-EPS and b > lo+EPS)
            cursor = 0.0
            free = []
            for start, end in intervals:
                if start > cursor+EPS:
                    free.append((cursor, start))
                cursor = max(cursor, end)
            if cursor < sy-EPS:
                free.append((cursor, sy))
            for bottom, top in free:
                rectangles.append((bottom, lo, top-bottom, hi-lo) if transpose
                                  else (lo, bottom, hi-lo, top-bottom))
    return tuple(sorted(set(rectangles), key=lambda r: (-r[2]*r[3], r)))


def space_fitting_blocks(pallet, order, placements, gap, remaining,
                         *, support_threshold=None):
    """Fit horizontal/vertical blocks to actual space, not a SKU-only top-N.

    Support regions are only hints for local rebuilding. Bounding boxes are
    never treated as solid support: the caller must replay every footprint.
    """
    if not placements or remaining < 2:
        return ()
    bounds = tuple(sorted({(b.x, b.x+b.length, b.y, b.y+b.width) for b in placements}))
    regions = [(x, y, w, h, 0.0, w, h)
               for x, y, w, h in _floor_regions(pallet.length, pallet.width, bounds, gap)]
    if support_threshold is not None:
        for z in sorted({b.top for b in placements}):
            supporting = [b for b in placements if abs(b.top-z) < EPS]
            x, y = min(b.x for b in supporting), min(b.y for b in supporting)
            w = max(b.x+b.length for b in supporting)-x
            h = max(b.y+b.width for b in supporting)-y
            # Permit bounded overhang hints; actual union support is checked later.
            regions.append((x, y, w, h, z,
                            min(pallet.length, w/support_threshold),
                            min(pallet.width, h/support_threshold)))
    result = {}
    for x, y, region_w, region_h, z, fit_w, fit_h in regions:
        for length, width, _height, rotation in order.orientations():
            cols = int(math.floor((fit_w+gap+EPS)/(length+gap)))
            rows = int(math.floor((fit_h+gap+EPS)/(width+gap)))
            count = min(remaining, cols*rows)
            if count < 2:
                continue
            for along_y in (False, True):
                slots = tuple(SkuBlockSlot(
                    ((i//rows) if along_y else (i%cols))*(length+gap),
                    ((i%rows) if along_y else (i//cols))*(width+gap), rotation)
                    for i in range(count))
                span_x = max(s.x for s in slots)+length
                span_y = max(s.y for s in slots)+width
                ox = max(0.0, min(pallet.length-span_x, x+(region_w-span_x)/2))
                oy = max(0.0, min(pallet.width-span_y, y+(region_h-span_y)/2))
                key = (slots, round(ox, 6), round(oy, 6), z)
                result[key] = (SkuLayerBlock(
                    "space_y" if along_y else "space_x", slots, span_x, span_y,
                    count, count*length*width/(pallet.length*pallet.width),
                    count*length*width/(span_x*span_y), False), ox, oy, z)
    return tuple(sorted(result.values(), key=lambda item: (
        item[3], -item[0].box_count, item[0].span_length*item[0].span_width,
        item[2], item[1], item[0].kind, item[0].slots[0].rotation_z_deg)))
