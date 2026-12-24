#!/usr/bin/env python3
"""
r14 Efficient Solver — with FULL coherence metrics (semantic validity).

Critical fix: includes off-boundary fetch penalty, unknown opcode penalty,
SP balance, and branch balance in the score. Without these, the solver
finds degenerate assignments that execute garbage data as instructions.

Score = pcs*10 + max_pc*0.01 + sp_balance + branch_balance
        - 50*unknowns - 200*off_boundary + clean_bonus
"""

import sys
import os
import json
import time
import importlib.util
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

spec = importlib.util.spec_from_file_location(
    "novatek_emulator",
    "/home/brutus/dev/linux-phone/novatek-analysis/src/novatek_emulator.py"
)
ne = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ne)

def _quiet_unknown(self, op, operands, pc, length):
    self.unknown_counts[op] += 1
    self.pc += length
ne.CPU._handle_unknown = _quiet_unknown

ILM_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/inputs/ilm.bin"
DLM_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/inputs/dlm.bin"

COND_NAMES = ['EQ', 'NE', 'CS', 'CC', 'MI', 'PL', 'VS', 'VC',
              'HI', 'LS', 'GE', 'LT', 'GT', 'LE', 'AL', 'NV']
CMP_SEMANTICS = ['sub', 'add', 'xor', 'and', 'or']
SHIFT_DIRS = ['shl', 'shr', 'rcl', 'ror']

BRANCH_OPS = [0xc0, 0xc1, 0xc2, 0xc3, 0xc4, 0xc5, 0xc6, 0xc7,
              0xc8, 0xc9, 0xca, 0xcb, 0xcc, 0xcd, 0xce, 0xcf,
              0xd0, 0xd5, 0xd8, 0xd9, 0xda, 0xe8, 0xe9]
CMP_OPS = [0xe0, 0xe1, 0xe2, 0xe3, 0xe4, 0xe5, 0xe6, 0xe7]
SHIFT_OPS = [0xf5, 0xf6, 0xf7, 0x14, 0x15]

ALL_ENTRIES = [
    0x4df6, 0x60b2, 0xba78, 0xb140, 0x11ea4, 0xb334, 0xb898, 0xb6c4,
    0xcfc2, 0xef64, 0x34f2, 0x376a, 0x1065e, 0x33c, 0x3d4,
    0xb68e, 0x64e4, 0x8eb8, 0x5e76, 0xbe6c, 0x3058, 0x5c8e, 0x106d8,
    0x10878, 0x468, 0x3cb8, 0x3024, 0x6a76, 0xb7d6, 0x974a, 0x67d0,
]

_current_conditions = {}
_current_cmp_semantics = {}
_current_shift_dirs = {}
_branch_taken = defaultdict(int)
_branch_not_taken = defaultdict(int)


def _branch_handler(cpu, operands, pc):
    op = cpu.mem_read8(pc)
    imm8 = operands[0] if operands else 0
    s8_val = imm8 - 256 if imm8 & 0x80 else imm8
    target = (pc + 2 * s8_val) & (ne.MEM_SIZE - 1)
    cond = _current_conditions.get(op, 'AL')
    f = cpu.flags
    if cond == 'AL': take = True
    elif cond == 'NV': take = False
    elif cond == 'EQ': take = f.Z
    elif cond == 'NE': take = not f.Z
    elif cond == 'CS': take = f.C
    elif cond == 'CC': take = not f.C
    elif cond == 'MI': take = f.N
    elif cond == 'PL': take = not f.N
    elif cond == 'VS': take = f.V
    elif cond == 'VC': take = not f.V
    elif cond == 'HI': take = f.C and not f.Z
    elif cond == 'LS': take = (not f.C) or f.Z
    elif cond == 'GE': take = f.N == f.V
    elif cond == 'LT': take = f.N != f.V
    elif cond == 'GT': take = (not f.Z) and (f.N == f.V)
    elif cond == 'LE': take = f.Z or (f.N != f.V)
    else: take = True
    if take:
        _branch_taken[op] += 1
        cpu.pc = target
    else:
        _branch_not_taken[op] += 1


def _make_cmp_handler(semantics):
    def handler(cpu, operands, pc):
        if len(operands) < 1:
            return
        src, dst, flag = ne.CPU.decode_reg_operand(operands[0])
        a = cpu.R[dst]
        b = cpu.R[src]
        if semantics == 'sub':
            result = (a - b) & 0xFFFF
            cpu.set_flags_sub(a, b, result)
        elif semantics == 'add':
            result = (a + b) & 0xFFFF
            cpu.set_flags_add(a, b, result)
        elif semantics == 'xor':
            result = a ^ b
            cpu.set_flags_logic(result)
        elif semantics == 'and':
            result = a & b
            cpu.set_flags_logic(result)
        elif semantics == 'or':
            result = a | b
            cpu.set_flags_logic(result)
    return handler


def _make_shift_handler(op, direction):
    def handler(cpu, operands, pc):
        src, dst, flag = ne.CPU.decode_reg_operand(operands[0])
        val = cpu.R[dst] & 0xFFFF
        if direction == 'shl':
            cpu.flags.C = (val >> 15) & 1
            cpu.R[dst] = (val << 1) & 0xFFFF
        elif direction == 'shr':
            cpu.flags.C = val & 1
            cpu.R[dst] = (val >> 1) & 0xFFFF
        elif direction == 'rcl':
            cin = 1 if cpu.flags.C else 0
            cpu.flags.C = (val >> 15) & 1
            cpu.R[dst] = ((val << 1) | cin) & 0xFFFF
        elif direction == 'ror':
            cin = 1 if cpu.flags.C else 0
            cpu.flags.C = val & 1
            cpu.R[dst] = ((val >> 1) | (cin << 15)) & 0xFFFF
        cpu.set_flags_zn(cpu.R[dst])
    return handler


def evaluate(ilm, dlm, conditions, cmp_semantics, shift_dirs, ret_model,
             entries, steps):
    """Evaluation with FULL coherence metrics.

    Returns (score, pcs, details_dict).
    """
    global _current_conditions, _current_cmp_semantics, _current_shift_dirs
    global _branch_taken, _branch_not_taken
    _current_conditions = conditions
    _current_cmp_semantics = cmp_semantics
    _current_shift_dirs = shift_dirs
    _branch_taken = defaultdict(int)
    _branch_not_taken = defaultdict(int)

    for op in BRANCH_OPS:
        ne.OPCODE_HANDLERS[op] = _branch_handler
    for op in CMP_OPS:
        ne.OPCODE_HANDLERS[op] = _make_cmp_handler(cmp_semantics.get(op, 'sub'))
    for op in SHIFT_OPS:
        ne.OPCODE_HANDLERS[op] = _make_shift_handler(op, shift_dirs.get(op, 'shl'))

    all_pcs = set()
    max_pc = 0
    total_unknown = 0
    total_off_boundary = 0
    total_sp = 0
    balanced_count = 0
    total_steps = 0

    for entry in entries:
        cpu = ne.CPU(ilm, dlm)
        cpu.pc = entry
        cpu.ret_model = ret_model
        cpu.running = True
        for op, direction in shift_dirs.items():
            cpu.shift_dir[op] = direction

        steps_run = 0
        while cpu.running and steps_run < steps:
            all_pcs.add(cpu.pc)
            if cpu.pc > max_pc:
                max_pc = cpu.pc
            if cpu.pc & 1:
                total_off_boundary += 1
            cpu.step()
            steps_run += 1

        total_unknown += sum(cpu.unknown_counts.values())
        total_sp += abs(cpu.sp)
        if cpu.sp == 0:
            balanced_count += 1
        total_steps += steps_run

    # Branch balance
    total_taken = sum(_branch_taken.values())
    total_not = sum(_branch_not_taken.values())
    total_branches = total_taken + total_not
    branch_balance = total_taken / max(total_branches, 1)

    # Coherence score (same as r13, adapted for multi-entry)
    score = 0.0
    score += len(all_pcs) * 10.0
    score += max_pc * 0.01
    score += balanced_count * 100.0           # per-entry stack balance bonus
    score -= total_sp * 2.0                    # penalty for unbalanced SP
    score += 200.0 * (1.0 - abs(0.5 - branch_balance))
    score += total_steps * 0.001
    score -= 50.0 * total_unknown
    score -= 200.0 * total_off_boundary
    if total_off_boundary == 0:
        score += 50.0

    details = {
        'pcs': len(all_pcs),
        'max_pc': max_pc,
        'unknown': total_unknown,
        'off_boundary': total_off_boundary,
        'sp_total': total_sp,
        'balanced': balanced_count,
        'total_entries': len(entries),
        'branch_balance': branch_balance,
        'pc_set': all_pcs,
    }

    return score, len(all_pcs), details


def main():
    with open(ILM_PATH, 'rb') as f:
        ilm = f.read()
    with open(DLM_PATH, 'rb') as f:
        dlm = f.read()

    # r13 high optimum baseline
    conditions = {
        0xc0: 'NE', 0xc1: 'EQ', 0xc2: 'CS', 0xc3: 'CC',
        0xc4: 'MI', 0xc5: 'PL', 0xc6: 'VS', 0xc7: 'VC',
        0xc8: 'CC', 0xc9: 'LS', 0xca: 'GE', 0xcb: 'LT',
        0xcc: 'GT', 0xcd: 'LE', 0xce: 'AL', 0xcf: 'NV',
        0xd0: 'AL', 0xd5: 'PL', 0xd8: 'EQ', 0xd9: 'CC',
        0xda: 'MI', 0xe8: 'CC', 0xe9: 'GT',
    }
    cmp_semantics = {
        0xe0: 'sub', 0xe1: 'sub', 0xe2: 'and', 0xe3: 'sub',
        0xe4: 'sub', 0xe5: 'sub', 0xe6: 'add', 0xe7: 'sub',
    }
    shift_dirs = {op: 'shl' for op in SHIFT_OPS}
    ret_model = 'stack'

    FAST_STEPS = 3000
    THOROUGH_STEPS = 20000

    print("=" * 80)
    print("r14 EFFICIENT SOLVER (with full coherence metrics)")
    print("=" * 80)

    # Step 1: Baseline with r13_high and all entries
    print("\nStep 1: Baseline evaluation (r13_high)...")
    score, pcs, details = evaluate(ilm, dlm, conditions, cmp_semantics,
                                   shift_dirs, ret_model, ALL_ENTRIES, FAST_STEPS)
    print(f"  All {len(ALL_ENTRIES)} entries: score={score:.1f}, pcs={pcs}, "
          f"unknown={details['unknown']}, off_boundary={details['off_boundary']}, "
          f"balanced={details['balanced']}/{details['total_entries']}, "
          f"balance={details['branch_balance']:.2f}")

    # Step 2: Greedy entry selection with coherence score
    print("\nStep 2: Greedy entry selection (coherence score)...")
    selected = []
    remaining = ALL_ENTRIES.copy()
    best_score = 0

    for round_num in range(15):
        best_entry = None
        best_round_score = best_score
        best_round_pcs = 0
        for entry in remaining:
            trial = selected + [entry]
            score, pcs, details = evaluate(ilm, dlm, conditions, cmp_semantics,
                                           shift_dirs, ret_model, trial, FAST_STEPS)
            if score > best_round_score:
                best_round_score = score
                best_round_pcs = pcs
                best_entry = entry
        if best_entry is None:
            print(f"  Round {round_num}: no improvement (score={best_score:.1f})")
            break
        selected.append(best_entry)
        remaining.remove(best_entry)
        best_score = best_round_score
        print(f"  Round {round_num}: +0x{best_entry:06x} -> score={best_score:.1f}, pcs={best_round_pcs}")

    print(f"\nSelected {len(selected)} entries: {[hex(e) for e in selected]}")

    # Step 3: Hill-climbing with coherence score
    print("\nStep 3: Hill-climbing (coherence score)...")
    improved = True
    iteration = 0

    while improved and iteration < 5:
        improved = False
        iteration += 1
        print(f"\n  Iteration {iteration} (current score={best_score:.1f}):")

        # Branch conditions
        for op in BRANCH_OPS:
            old = conditions[op]
            best_val = old
            for cond in COND_NAMES:
                if cond == old:
                    continue
                trial = conditions.copy()
                trial[op] = cond
                score, pcs, details = evaluate(ilm, dlm, trial, cmp_semantics,
                                               shift_dirs, ret_model, selected, FAST_STEPS)
                if score > best_score:
                    best_score = score
                    best_val = cond
                    print(f"    0x{op:02x}: {old}->{cond} (score={score:.1f}, pcs={pcs}, "
                          f"off_bound={details['off_boundary']}, unk={details['unknown']})")
            if best_val != old:
                conditions[op] = best_val
                improved = True

        # Compare semantics
        for op in CMP_OPS:
            old = cmp_semantics[op]
            best_val = old
            for sem in CMP_SEMANTICS:
                if sem == old:
                    continue
                trial = cmp_semantics.copy()
                trial[op] = sem
                score, pcs, details = evaluate(ilm, dlm, conditions, trial,
                                               shift_dirs, ret_model, selected, FAST_STEPS)
                if score > best_score:
                    best_score = score
                    best_val = sem
                    print(f"    cmp 0x{op:02x}: {old}->{sem} (score={score:.1f}, pcs={pcs}, "
                          f"off_bound={details['off_boundary']}, unk={details['unknown']})")
            if best_val != old:
                cmp_semantics[op] = best_val
                improved = True

        # Shift directions
        for op in SHIFT_OPS:
            old = shift_dirs[op]
            best_val = old
            for direction in SHIFT_DIRS:
                if direction == old:
                    continue
                trial = shift_dirs.copy()
                trial[op] = direction
                score, pcs, details = evaluate(ilm, dlm, conditions, cmp_semantics,
                                               trial, ret_model, selected, FAST_STEPS)
                if score > best_score:
                    best_score = score
                    best_val = direction
                    print(f"    shift 0x{op:02x}: {old}->{direction} (score={score:.1f}, pcs={pcs})")
            if best_val != old:
                shift_dirs[op] = best_val
                improved = True

        # RET model
        for model in ['stack', 'link']:
            if model == ret_model:
                continue
            score, pcs, details = evaluate(ilm, dlm, conditions, cmp_semantics,
                                           shift_dirs, model, selected, FAST_STEPS)
            if score > best_score:
                best_score = score
                print(f"    ret_model: {ret_model}->{model} (score={score:.1f}, pcs={pcs})")
                ret_model = model
                improved = True

        print(f"  After iteration {iteration}: score={best_score:.1f}")

    # Step 4: Joint moves (with coherence score)
    print("\nStep 4: Joint moves (coherence score)...")
    for cond_op in [0xd5, 0xe8, 0xe9, 0xc8, 0xc0, 0xc1, 0xd8]:
        for cmp_op in [0xe2, 0xe6, 0xe0, 0xe1]:
            old_cond = conditions[cond_op]
            old_sem = cmp_semantics[cmp_op]
            best_cond = old_cond
            best_sem = old_sem
            for new_cond in COND_NAMES:
                if new_cond == old_cond:
                    continue
                for new_sem in CMP_SEMANTICS:
                    if new_sem == old_sem:
                        continue
                    trial_conds = conditions.copy()
                    trial_conds[cond_op] = new_cond
                    trial_cmp = cmp_semantics.copy()
                    trial_cmp[cmp_op] = new_sem
                    score, pcs, details = evaluate(ilm, dlm, trial_conds, trial_cmp,
                                                   shift_dirs, ret_model, selected, FAST_STEPS)
                    if score > best_score:
                        best_score = score
                        best_cond = new_cond
                        best_sem = new_sem
                        print(f"    JOINT 0x{cond_op:02x}:{old_cond}->{new_cond} + "
                              f"cmp 0x{cmp_op:02x}:{old_sem}->{new_sem} "
                              f"(score={score:.1f}, pcs={pcs}, off_bound={details['off_boundary']})")
            if best_cond != old_cond or best_sem != old_sem:
                conditions[cond_op] = best_cond
                cmp_semantics[cmp_op] = best_sem

    # Step 5: Final thorough evaluation
    print("\n" + "=" * 80)
    print("FINAL THOROUGH EVALUATION (20000 steps/entry)")
    print("=" * 80)

    # Try with selected entries
    score1, pcs1, details1 = evaluate(ilm, dlm, conditions, cmp_semantics,
                                       shift_dirs, ret_model, selected, THOROUGH_STEPS)
    print(f"Selected {len(selected)} entries: score={score1:.1f}, pcs={pcs1}, "
          f"unknown={details1['unknown']}, off_boundary={details1['off_boundary']}, "
          f"balanced={details1['balanced']}/{details1['total_entries']}, "
          f"balance={details1['branch_balance']:.2f}")

    # Try with all entries
    score2, pcs2, details2 = evaluate(ilm, dlm, conditions, cmp_semantics,
                                       shift_dirs, ret_model, ALL_ENTRIES, THOROUGH_STEPS)
    print(f"All {len(ALL_ENTRIES)} entries: score={score2:.1f}, pcs={pcs2}, "
          f"unknown={details2['unknown']}, off_boundary={details2['off_boundary']}, "
          f"balanced={details2['balanced']}/{details2['total_entries']}, "
          f"balance={details2['branch_balance']:.2f}")

    # Use whichever has better score
    if score2 > score1:
        final_score, final_pcs, final_details = score2, pcs2, details2
        final_entries = ALL_ENTRIES
        print("-> Using ALL entries")
    else:
        final_score, final_pcs, final_details = score1, pcs1, details1
        final_entries = selected
        print("-> Using selected entries")

    print("\n" + "=" * 80)
    print("FINAL r14 ASSIGNMENT")
    print("=" * 80)
    print(f"\nScore: {final_score:.1f}")
    print(f"Distinct PCs: {final_pcs}")
    print(f"Entry points: {len(final_entries)}")
    print(f"Unknown opcodes: {final_details['unknown']}")
    print(f"Off-boundary fetches: {final_details['off_boundary']}")
    print(f"Balanced entries: {final_details['balanced']}/{final_details['total_entries']}")
    print(f"Branch balance: {final_details['branch_balance']:.2f}")
    print(f"RET model: {ret_model}")

    print("\nBranch conditions:")
    r13_conds = {
        0xc0: 'NE', 0xc1: 'EQ', 0xc2: 'CS', 0xc3: 'CC',
        0xc4: 'MI', 0xc5: 'PL', 0xc6: 'VS', 0xc7: 'VC',
        0xc8: 'CC', 0xc9: 'LS', 0xca: 'GE', 0xcb: 'LT',
        0xcc: 'GT', 0xcd: 'LE', 0xce: 'AL', 0xcf: 'NV',
        0xd0: 'AL', 0xd5: 'PL', 0xd8: 'EQ', 0xd9: 'CC',
        0xda: 'MI', 0xe8: 'CC', 0xe9: 'GT',
    }
    for op in sorted(conditions.keys()):
        r13_val = r13_conds.get(op, '?')
        new_val = conditions[op]
        changed = " *" if new_val != r13_val else ""
        print(f"  0x{op:02x}: {new_val} (r13: {r13_val}){changed}")

    print("\nCompare semantics:")
    r13_cmp = {
        0xe0: 'sub', 0xe1: 'sub', 0xe2: 'and', 0xe3: 'sub',
        0xe4: 'sub', 0xe5: 'sub', 0xe6: 'add', 0xe7: 'sub',
    }
    for op in sorted(cmp_semantics.keys()):
        r13_val = r13_cmp.get(op, '?')
        new_val = cmp_semantics[op]
        changed = " *" if new_val != r13_val else ""
        print(f"  0x{op:02x}: {new_val} (r13: {r13_val}){changed}")

    print("\nShift directions:")
    for op in sorted(shift_dirs.keys()):
        print(f"  0x{op:02x}: {shift_dirs[op]}")

    # Save results
    out = {
        'final_score': final_score,
        'final_pcs': final_pcs,
        'num_entries': len(final_entries),
        'entries': [hex(e) for e in final_entries],
        'ret_model': ret_model,
        'unknown_count': final_details['unknown'],
        'off_boundary': final_details['off_boundary'],
        'balanced_entries': final_details['balanced'],
        'branch_balance': final_details['branch_balance'],
        'conditions': {hex(k): v for k, v in conditions.items()},
        'cmp_semantics': {hex(k): v for k, v in cmp_semantics.items()},
        'shift_dirs': {hex(k): v for k, v in shift_dirs.items()},
        'reached_pcs': sorted(final_details['pc_set']),
        'r13_baseline_pcs': 626,
        'improvement': final_pcs - 626,
    }
    out_path = "/home/brutus/dev/linux-phone/novatek-analysis/out/r14_best_assignment.json"
    with open(out_path, 'w') as f:
        json.dump(out, f, indent=2)
    print(f"\nSaved: {out_path}")


if __name__ == '__main__':
    main()
