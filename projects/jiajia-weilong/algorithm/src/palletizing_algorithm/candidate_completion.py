"""Common bounded structural completion for competing whole-order candidates.

Not a new quality formula or an unconditional last repair pass. Changed
pallets use the existing neighbourhood and its existing path allowance once
per exact input. Local moves inside that neighbourhood do not recurse here.
"""
from contextvars import ContextVar
from dataclasses import replace

_ACTIVE = ContextVar('candidate_structural_completion', default=False)


def _fingerprint(plan, reference):
    # Sequence and real identity affect paths and strict construction. Do not
    # merge merely dimension-equivalent or rounded-coordinate candidates.
    return (reference.pallet,reference.support_ratio_threshold,reference.box_gap,
        reference.gripper,reference.transition_height_factor,
        reference.transition_horizontal_factor,reference.vertical_approach_clearance,
        reference.squeeze_risk_clearance,reference.strict_construction_height,
        plan.pallet_id,tuple((b.order_id,b.box_index,b.sequence,b.x,b.y,b.z,
            b.length,b.width,b.height,b.rotation_z_deg) for b in plan.placements))


def finish(reference, tick, *, plan_indices=None):
    from . import packing as p, quality as q, structural as s
    from .repacking import _accept_geometry
    if _ACTIVE.get() or reference.compaction_mode!='adaptive':
        return reference
    session=q._SESSION.get()
    cache=session['completion_cache'] if session is not None else {}
    current=reference
    token=_ACTIVE.set(True)
    try:
        for index in range(len(reference.pallets)):
            if plan_indices is not None and index not in plan_indices:
                continue
            tick()
            before=current.pallets[index]
            key=_fingerprint(before,current)
            if key in cache:
                q.count_event('completion_exact_cache_hit')
                cached=cache[key]
                if cached is not before and cached.placements!=before.placements:
                    plans=list(current.pallets)
                    plans[index]=cached
                    checked=_accept_geometry(current,plans)
                    if (checked is not None and not q.check_floor(checked)
                            and q.score(checked)[:-1]<q.score(current)[:-1]
                            and s.open_entry_certificate(checked.pallets[index],checked.gripper)):
                        current=checked
                continue
            q.count_event('completion_changed_pallet')
            with p._diagnostic_stage('candidate_structural_completion'),q.phase('structural_completion'):
                current=s.repair_support_assemblies(current,tick,plan_indices={index})
            if current.termination_reason!='completed':
                return current
            final=current.pallets[index]
            cache[key]=final
            # The bounded result is a fixed representative for this session;
            # do not restart its path allowance to simulate convergence.
            cache[_fingerprint(final,current)]=final
        return current
    except p.OptimizationBudgetExceeded as exc:
        # The first checkpoint can expire too (e.g. a service node budget of
        # one); never leak it as an algorithm/service failure.
        return replace(current,termination_reason=exc.reason)
    finally:
        _ACTIVE.reset(token)


def prepare(reference, plans, tick):
    """Certify a complete branch, finish dirty pallets, then let caller rank.

    Unchanged incumbent pallets retain their certificate and are not repaired
    again. No unvalidated geometry can be returned as a production result.
    """
    from . import quality as q
    from .repacking import _accept_geometry
    if not q.identity_matches(reference,plans):
        return None
    plans=[q.normalize_plan(plan,reference.pallet) for plan in plans]
    indices={i for i,plan in enumerate(plans)
             if i>=len(reference.pallets) or _fingerprint(plan,reference)!=
                _fingerprint(reference.pallets[i],reference)}
    if len(plans)==len(reference.pallets) and not indices:
        q.count_event('completion_duplicate_incumbent')
        return reference
    with q.phase('complete_candidate_certification'):
        checked=_accept_geometry(reference,plans)
    if checked is None:
        return None
    q.count_event('completion_whole_candidates')
    return finish(checked,tick,plan_indices=indices)
