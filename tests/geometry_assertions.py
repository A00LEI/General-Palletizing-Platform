"""Regression comparisons invariant to an allowed whole-pallet translation."""
import pytest


def assert_rigid_translation(before,after,*,preserve_sequence=True):
    assert len(before)==len(after)
    if not before:
        return
    if not preserve_sequence:
        # A real translation changes distance to the fixed user origin, so
        # same-SKU execution order may legally change. Match actual identities
        # instead; every box must still undergo the identical rigid shift.
        before=sorted(before,key=lambda b:(b.order_id,b.box_index))
        after=sorted(after,key=lambda b:(b.order_id,b.box_index))
    dx,dy=after[0].x-before[0].x,after[0].y-before[0].y
    for old,new in zip(before,after):
        assert (old.order_id,old.box_index)==(new.order_id,new.box_index)
        if preserve_sequence:
            assert old.sequence==new.sequence
        assert (new.x-old.x,new.y-old.y)==pytest.approx((dx,dy),abs=2e-6)
        assert (new.z,new.length,new.width,new.height,new.rotation_z_deg)==(
            old.z,old.length,old.width,old.height,old.rotation_z_deg)


def shift_of_static(old,new,exclude_sku):
    item=next(b for b in old.values() if b.order_id!=exclude_sku)
    peer=new[item.order_id,item.box_index]
    return peer.x-item.x,peer.y-item.y
