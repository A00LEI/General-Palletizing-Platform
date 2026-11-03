"""Portable automatic planning challenge against anonymous approved fixtures."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'algorithm/src'))


def main():
    from palletizing_algorithm import (
        load_result, parse_plan_request, plan_order, result_to_contract, validate_result,
        quality, structural,
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', choices=[f'case_{i:02d}' for i in range(1, 9)])
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    output = (args.output or ROOT / 'runtime/regression' / datetime.now().strftime('%Y%m%d_%H%M%S_%f')).resolve()
    output.relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    for case in args.case or [f'case_{i:02d}' for i in range(1, 9)]:
        fixture = ROOT / 'tests/fixtures/accepted' / case
        request = json.loads((fixture / 'input.json').read_text(encoding='utf8'))
        pallet, orders, settings, gripper = parse_plan_request(request)
        assert settings.time_limit_seconds is None and settings.max_search_nodes is None
        assert settings.strict_construction_height
        start = time.perf_counter()
        # Only the input is given to the planner; the accepted layout is read later.
        result = plan_order(pallet, orders, settings=settings, gripper=gripper)
        seconds = time.perf_counter() - start
        errors = validate_result(result)
        accepted = load_result(fixture / 'accepted.json')
        row = dict(case=case, seconds=seconds, boxes=result.box_count, pallets=result.pallet_count,
            heights=[p.used_height for p in result.pallets], hard_errors=errors,
            structure_floor=quality.check_floor(result),
            entry_clear=all(structural.open_entry_certificate(p, gripper) for p in result.pallets),
            quality=quality.score(result)[:-1], accepted_quality=quality.score(accepted)[:-1])
        row['passed'] = (not errors and not row['structure_floor'] and row['entry_clear']
                         and row['quality'] <= row['accepted_quality'])
        (output / (case + '.json')).write_text(json.dumps(result_to_contract(result), ensure_ascii=False, indent=2), encoding='utf8')
        rows.append(row)
        (output / 'summary.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf8')
        print(json.dumps(dict(case=case, passed=row['passed'], seconds=seconds)), flush=True)
    print(output)
    if not all(row['passed'] for row in rows):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
