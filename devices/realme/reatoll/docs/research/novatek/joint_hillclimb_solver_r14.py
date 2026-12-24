#!/usr/bin/env python3
"""
Novatek NT36672C Full Semantic Resolution Solver (r14) — Optimized.

Key optimizations over r13:
  1. Multi-entry-point evaluation (up to 15 function entries)
  2. Simulated annealing for escaping local optima
  3. 16+ diverse starting points
  4. Targeted search bonus for unreached code regions
  5. Cross-validation of reached PCs
  6. Extended search: shift directions, RET model
  7. Suppressed UNKNOWN output for speed
  8. Two-tier evaluation: fast (hill-climb) + thorough (final)

Usage:
    python3 joint_hillclimb_solver_r14.py [--quick] [--anneal] [--entries N]
"""

import sys
import os
import json
import time
import argparse
import importlib.util
import math
import random
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

spec = importlib.util.spec_from_file_location(
    "novatek_emulator",
    "/home/brutus/dev/linux-phone/novatek-analysis/src/novatek_emulator.py"
)
ne = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ne)

# Suppress UNKNOWN opcode prints for speed
ne.CPU._handle_unknown_original = ne.CPU._handle_unknown
def _quiet_handle_unknown(self, op, operands, pc, length):
    self.unknown_counts[op] += 1
    self.pc += length  # skip unknown
ne.CPU._handle_unknown = _quiet_handle_unknown

ILM_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/inputs/ilm.bin"
DLM_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/inputs/dlm.bin"

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

COND_NAMES = ['EQ', 'NE', 'CS', 'CC', 'MI', 'PL', 'VS', 'VC',
              'HI', 'LS', 'GE', 'LT', 'GT', 'LE', 'AL', 'NV']

CMP_SEMANTICS = ['sub', 'add', 'xor', 'and', 'or']
SHIFT_DIRS = ['shl', 'shr', 'rcl', 'ror']

BRANCH_OPS = [0xc0, 0xc1, 0xc2, 0xc3, 0xc4, 0xc5, 0xc6, 0xc7,
              0xc8, 0xc9, 0xca, 0xcb, 0xcc, 0xcd, 0xce, 0xcf,
              0xd0, 0xd5, 0xd8, 0xd9, 0xda, 0xe8, 0xe9]

CMP_OPS = [0xe0, 0xe1, 0xe2, 0xe3, 0xe4, 0xe5, 0xe6, 0xe7]
SHIFT_OPS = [0xf5, 0xf6, 0xf7, 0x14, 0x15]
RET_MODELS = ['stack', 'link']

ENTRY_POINT = 0x4df6

# Top function entries by call count
MULTI_ENTRY_POINTS = [
    0x4df6, 0x60b2, 0xba78, 0xb140, 0x11ea4, 0xb334, 0xb898, 0xb6c4,
    0xcfc2, 0xef64, 0x34f2, 0x376a, 0x1065e, 0x33c, 0x3d4,
]

# ---------------------------------------------------------------------------
# Global state
# ---------------------------------------------------------------------------

_current_conditions = {}
_current_cmp_semantics = {}
_current_shift_dirs = {}
_branch_decisions = defaultdict(lambda: {'taken': 0, 'not_taken': 0})
_cmp_executions = defaultdict(int)
_unknown_opcode_count = 0
_off_boundary_fetches = 0


def _branch_handler(cpu, operands, pc):
    global _branch_decisions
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
        _branch_decisions[op]['taken'] += 1
        cpu.pc = target
    else:
        _branch_decisions[op]['not_taken'] += 1


def _make_cmp_handler(semantics):
    def handler(cpu, operands, pc):
        global _cmp_executions
        op = cpu.mem_read8(pc)
        _cmp_executions[op] += 1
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


def _install_handlers():
    for op in BRANCH_OPS:
        ne.OPCODE_HANDLERS[op] = _branch_handler
    for op in CMP_OPS:
        sem = _current_cmp_semantics.get(op, 'sub')
        ne.OPCODE_HANDLERS[op] = _make_cmp_handler(sem)
    for op in SHIFT_OPS:
        direction = _current_shift_dirs.get(op, 'shl')
        ne.OPCODE_HANDLERS[op] = _make_shift_handler(op, direction)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate_single_entry(ilm, dlm, conditions, cmp_semantics, shift_dirs,
                          ret_model, entry, steps):
    global _current_conditions, _current_cmp_semantics, _current_shift_dirs
    global _branch_decisions, _cmp_executions
    global _unknown_opcode_count, _off_boundary_fetches

    _current_conditions = conditions.copy()
    _current_cmp_semantics = cmp_semantics.copy()
    _current_shift_dirs = shift_dirs.copy()
    _branch_decisions = defaultdict(lambda: {'taken': 0, 'not_taken': 0})
    _cmp_executions = defaultdict(int)
    _unknown_opcode_count = 0
    _off_boundary_fetches = 0

    _install_handlers()

    cpu = ne.CPU(ilm, dlm)
    cpu.pc = entry
    cpu.ret_model = ret_model
    cpu.running = True
    for op, direction in shift_dirs.items():
        cpu.shift_dir[op] = direction

    pc_set = set()
    max_pc = 0
    steps_run = 0

    while cpu.running and steps_run < steps:
        pc_set.add(cpu.pc)
        if cpu.pc > max_pc:
            max_pc = cpu.pc
        if cpu.pc & 1:
            _off_boundary_fetches += 1
        cpu.step()
        steps_run += 1

    _unknown_opcode_count = sum(cpu.unknown_counts.values())

    total_taken = sum(v['taken'] for v in _branch_decisions.values())
    total_not = sum(v['not_taken'] for v in _branch_decisions.values())
    total = total_taken + total_not
    branch_balance = total_taken / max(total, 1)

    return {
        'steps': steps_run,
        'distinct_pcs': len(pc_set),
        'pc_set': pc_set,
        'max_pc': max_pc,
        'final_sp': cpu.sp,
        'branch_balance': branch_balance,
        'unknown_count': _unknown_opcode_count,
        'off_boundary': _off_boundary_fetches,
    }


def evaluate_multi_entry(ilm, dlm, conditions, cmp_semantics, shift_dirs,
                         ret_model, entries, steps_per_entry,
                         target_regions=None):
    all_pcs = set()
    total_steps = 0
    total_unknown = 0
    total_off_boundary = 0
    max_pc = 0
    all_balances = []
    all_sps = []

    for entry in entries:
        m = evaluate_single_entry(ilm, dlm, conditions, cmp_semantics,
                                  shift_dirs, ret_model, entry, steps_per_entry)
        all_pcs.update(m['pc_set'])
        total_steps += m['steps']
        total_unknown += m['unknown_count']
        total_off_boundary += m['off_boundary']
        max_pc = max(max_pc, m['max_pc'])
        all_balances.append(m['branch_balance'])
        all_sps.append(m['final_sp'])

    avg_balance = sum(all_balances) / max(len(all_balances), 1)
    balanced_sp = sum(1 for sp in all_sps if sp == 0)

    # Targeted region bonus
    region_bonus = 0.0
    if target_regions:
        for start, end in target_regions:
            region_pcs = {pc for pc in all_pcs if start <= pc <= end}
            region_bonus += len(region_pcs) * 5.0

    # Cross-validation
    valid_pcs = 0
    invalid_pcs = 0
    for pc in all_pcs:
        if pc < len(ilm):
            op = ilm[pc]
            if op in ne.OPCODE_HANDLERS or op in (0x48, 0x49, 0xdd):
                valid_pcs += 1
            else:
                invalid_pcs += 1

    score = 0.0
    score += len(all_pcs) * 10.0
    score += max_pc * 0.01
    score += balanced_sp * 100.0
    score -= sum(abs(sp) for sp in all_sps) * 2.0
    score += 200.0 * (1.0 - abs(0.5 - avg_balance))
    score += total_steps * 0.001
    score -= 50.0 * total_unknown
    score -= 200.0 * total_off_boundary
    if total_off_boundary == 0:
        score += 50.0
    score += region_bonus
    score += valid_pcs * 2.0
    score -= invalid_pcs * 20.0

    return {
        'score': score,
        'steps': total_steps,
        'distinct_pcs': len(all_pcs),
        'max_pc': max_pc,
        'balanced_entries': balanced_sp,
        'total_entries': len(entries),
        'branch_balance': avg_balance,
        'unknown_count': total_unknown,
        'off_boundary': total_off_boundary,
        'valid_pcs': valid_pcs,
        'invalid_pcs': invalid_pcs,
        'region_bonus': region_bonus,
        'pc_set': all_pcs,
    }


# ---------------------------------------------------------------------------
# Simulated Annealing
# ---------------------------------------------------------------------------

def simulated_annealing(ilm, dlm, initial_state, entries, steps_per_entry,
                        target_regions=None, iterations=3000,
                        temp_start=200.0, temp_end=0.5, verbose=True):
    current = {
        'conditions': initial_state['conditions'].copy(),
        'cmp_semantics': initial_state['cmp_semantics'].copy(),
        'shift_dirs': initial_state['shift_dirs'].copy(),
        'ret_model': initial_state['ret_model'],
    }

    current_metrics = evaluate_multi_entry(
        ilm, dlm, current['conditions'], current['cmp_semantics'],
        current['shift_dirs'], current['ret_model'], entries, steps_per_entry,
        target_regions
    )
    current_score = current_metrics['score']

    best = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
    best_score = current_score
    best_metrics = current_metrics

    if verbose:
        print(f"  SA initial: score={current_score:.1f}, pcs={current_metrics['distinct_pcs']}")

    for iteration in range(iterations):
        temp = temp_start * (temp_end / temp_start) ** (iteration / iterations)

        neighbor = {
            'conditions': current['conditions'].copy(),
            'cmp_semantics': current['cmp_semantics'].copy(),
            'shift_dirs': current['shift_dirs'].copy(),
            'ret_model': current['ret_model'],
        }

        move_type = random.random()
        if move_type < 0.5:
            op = random.choice(BRANCH_OPS)
            neighbor['conditions'][op] = random.choice(COND_NAMES)
        elif move_type < 0.8:
            op = random.choice(CMP_OPS)
            neighbor['cmp_semantics'][op] = random.choice(CMP_SEMANTICS)
        elif move_type < 0.95:
            op = random.choice(SHIFT_OPS)
            neighbor['shift_dirs'][op] = random.choice(SHIFT_DIRS)
        else:
            neighbor['ret_model'] = random.choice(RET_MODELS)

        neighbor_metrics = evaluate_multi_entry(
            ilm, dlm, neighbor['conditions'], neighbor['cmp_semantics'],
            neighbor['shift_dirs'], neighbor['ret_model'], entries,
            steps_per_entry, target_regions
        )
        neighbor_score = neighbor_metrics['score']
        delta = neighbor_score - current_score

        if delta > 0 or random.random() < math.exp(delta / max(temp, 0.01)):
            current = neighbor
            current_score = neighbor_score
            current_metrics = neighbor_metrics

            if current_score > best_score:
                best = {k: v.copy() if isinstance(v, dict) else v
                        for k, v in current.items()}
                best_score = current_score
                best_metrics = current_metrics

        if verbose and iteration % 200 == 0:
            print(f"  SA iter {iteration}: cur={current_score:.1f}, "
                  f"best={best_score:.1f}, temp={temp:.1f}, "
                  f"pcs={current_metrics['distinct_pcs']}")

    return best, best_score, best_metrics


# ---------------------------------------------------------------------------
# Joint Hill-Climbing
# ---------------------------------------------------------------------------

def joint_hill_climb(ilm, dlm, initial_state, entries, steps_per_entry,
                     target_regions=None, max_iter=20, verbose=True,
                     joint_moves=True):
    current = {
        'conditions': initial_state['conditions'].copy(),
        'cmp_semantics': initial_state['cmp_semantics'].copy(),
        'shift_dirs': initial_state['shift_dirs'].copy(),
        'ret_model': initial_state['ret_model'],
    }

    current_metrics = evaluate_multi_entry(
        ilm, dlm, current['conditions'], current['cmp_semantics'],
        current['shift_dirs'], current['ret_model'], entries, steps_per_entry,
        target_regions
    )
    current_score = current_metrics['score']

    if verbose:
        print(f"  Initial: score={current_score:.1f}, pcs={current_metrics['distinct_pcs']}, "
              f"max_pc=0x{current_metrics['max_pc']:06x}, "
              f"balanced={current_metrics['balanced_entries']}/{current_metrics['total_entries']}")

    best = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
    best_score = current_score
    best_metrics = current_metrics

    for iteration in range(max_iter):
        improved = False

        # Phase A: branch conditions
        for op in BRANCH_OPS:
            old_cond = current['conditions'][op]
            best_local_cond = old_cond
            best_local_score = current_score

            for new_cond in COND_NAMES:
                if new_cond == old_cond:
                    continue
                trial = {k: v.copy() if isinstance(v, dict) else v
                         for k, v in current.items()}
                trial['conditions'][op] = new_cond
                metrics = evaluate_multi_entry(
                    ilm, dlm, trial['conditions'], trial['cmp_semantics'],
                    trial['shift_dirs'], trial['ret_model'], entries,
                    steps_per_entry, target_regions
                )
                if metrics['score'] > best_local_score:
                    best_local_score = metrics['score']
                    best_local_cond = new_cond
                    best_local_metrics = metrics

            if best_local_cond != old_cond:
                current['conditions'][op] = best_local_cond
                current_score = best_local_score
                current_metrics = best_local_metrics
                improved = True
                if current_score > best_score:
                    best = {k: v.copy() if isinstance(v, dict) else v
                            for k, v in current.items()}
                    best_score = current_score
                    best_metrics = current_metrics

        # Phase B: compare semantics
        for op in CMP_OPS:
            old_sem = current['cmp_semantics'][op]
            best_local_sem = old_sem
            best_local_score = current_score
            best_local_metrics = current_metrics

            for new_sem in CMP_SEMANTICS:
                if new_sem == old_sem:
                    continue
                trial = {k: v.copy() if isinstance(v, dict) else v
                         for k, v in current.items()}
                trial['cmp_semantics'][op] = new_sem
                metrics = evaluate_multi_entry(
                    ilm, dlm, trial['conditions'], trial['cmp_semantics'],
                    trial['shift_dirs'], trial['ret_model'], entries,
                    steps_per_entry, target_regions
                )
                if metrics['score'] > best_local_score:
                    best_local_score = metrics['score']
                    best_local_sem = new_sem
                    best_local_metrics = metrics

            if best_local_sem != old_sem:
                current['cmp_semantics'][op] = best_local_sem
                current_score = best_local_score
                current_metrics = best_local_metrics
                improved = True
                if current_score > best_score:
                    best = {k: v.copy() if isinstance(v, dict) else v
                            for k, v in current.items()}
                    best_score = current_score
                    best_metrics = current_metrics

        # Phase C: shift directions
        for op in SHIFT_OPS:
            old_dir = current['shift_dirs'][op]
            best_local_dir = old_dir
            best_local_score = current_score
            best_local_metrics = current_metrics

            for new_dir in SHIFT_DIRS:
                if new_dir == old_dir:
                    continue
                trial = {k: v.copy() if isinstance(v, dict) else v
                         for k, v in current.items()}
                trial['shift_dirs'][op] = new_dir
                metrics = evaluate_multi_entry(
                    ilm, dlm, trial['conditions'], trial['cmp_semantics'],
                    trial['shift_dirs'], trial['ret_model'], entries,
                    steps_per_entry, target_regions
                )
                if metrics['score'] > best_local_score:
                    best_local_score = metrics['score']
                    best_local_dir = new_dir
                    best_local_metrics = metrics

            if best_local_dir != old_dir:
                current['shift_dirs'][op] = best_local_dir
                current_score = best_local_score
                current_metrics = best_local_metrics
                improved = True
                if current_score > best_score:
                    best = {k: v.copy() if isinstance(v, dict) else v
                            for k, v in current.items()}
                    best_score = current_score
                    best_metrics = current_metrics

        # Phase D: RET model
        old_ret = current['ret_model']
        best_local_ret = old_ret
        best_local_score = current_score
        best_local_metrics = current_metrics
        for new_ret in RET_MODELS:
            if new_ret == old_ret:
                continue
            trial = {k: v.copy() if isinstance(v, dict) else v
                     for k, v in current.items()}
            trial['ret_model'] = new_ret
            metrics = evaluate_multi_entry(
                ilm, dlm, trial['conditions'], trial['cmp_semantics'],
                trial['shift_dirs'], trial['ret_model'], entries,
                steps_per_entry, target_regions
            )
            if metrics['score'] > best_local_score:
                best_local_score = metrics['score']
                best_local_ret = new_ret
                best_local_metrics = metrics
        if best_local_ret != old_ret:
            current['ret_model'] = best_local_ret
            current_score = best_local_score
            current_metrics = best_local_metrics
            improved = True
            if current_score > best_score:
                best = {k: v.copy() if isinstance(v, dict) else v
                        for k, v in current.items()}
                best_score = current_score
                best_metrics = current_metrics

        # Phase E: joint moves
        if joint_moves and improved:
            for cond_op in [0xd5, 0xe8, 0xe9, 0xc8, 0xc0, 0xc1]:
                for cmp_op in [0xe2, 0xe6, 0xe0]:
                    old_cond = current['conditions'][cond_op]
                    old_sem = current['cmp_semantics'][cmp_op]
                    best_joint_score = current_score
                    best_joint_cond = old_cond
                    best_joint_sem = old_sem
                    best_joint_metrics = current_metrics

                    for new_cond in COND_NAMES:
                        if new_cond == old_cond:
                            continue
                        for new_sem in CMP_SEMANTICS:
                            if new_sem == old_sem:
                                continue
                            trial = {k: v.copy() if isinstance(v, dict) else v
                                     for k, v in current.items()}
                            trial['conditions'][cond_op] = new_cond
                            trial['cmp_semantics'][cmp_op] = new_sem
                            metrics = evaluate_multi_entry(
                                ilm, dlm, trial['conditions'], trial['cmp_semantics'],
                                trial['shift_dirs'], trial['ret_model'], entries,
                                steps_per_entry, target_regions
                            )
                            if metrics['score'] > best_joint_score:
                                best_joint_score = metrics['score']
                                best_joint_cond = new_cond
                                best_joint_sem = new_sem
                                best_joint_metrics = metrics

                    if best_joint_cond != old_cond or best_joint_sem != old_sem:
                        current['conditions'][cond_op] = best_joint_cond
                        current['cmp_semantics'][cmp_op] = best_joint_sem
                        current_score = best_joint_score
                        current_metrics = best_joint_metrics
                        improved = True
                        if current_score > best_score:
                            best = {k: v.copy() if isinstance(v, dict) else v
                                    for k, v in current.items()}
                            best_score = current_score
                            best_metrics = current_metrics

        if verbose:
            print(f"    iter {iteration}: score={current_score:.1f}, "
                  f"pcs={current_metrics['distinct_pcs']}, improved={improved}")

        if not improved:
            if verbose:
                print(f"    iter {iteration}: converged")
            break

    return best, best_score, best_metrics


# ---------------------------------------------------------------------------
# Starting points (16+)
# ---------------------------------------------------------------------------

def get_starting_points():
    points = {}

    r13_high_conds = {
        0xc0: 'NE', 0xc1: 'EQ', 0xc2: 'CS', 0xc3: 'CC',
        0xc4: 'MI', 0xc5: 'PL', 0xc6: 'VS', 0xc7: 'VC',
        0xc8: 'CC', 0xc9: 'LS', 0xca: 'GE', 0xcb: 'LT',
        0xcc: 'GT', 0xcd: 'LE', 0xce: 'AL', 0xcf: 'NV',
        0xd0: 'AL', 0xd5: 'PL', 0xd8: 'EQ', 0xd9: 'CC',
        0xda: 'MI', 0xe8: 'CC', 0xe9: 'GT',
    }
    r13_high_cmp = {
        0xe0: 'sub', 0xe1: 'sub', 0xe2: 'and', 0xe3: 'sub',
        0xe4: 'sub', 0xe5: 'sub', 0xe6: 'add', 0xe7: 'sub',
    }

    points['r13_high'] = {
        'conditions': r13_high_conds.copy(),
        'cmp_semantics': r13_high_cmp.copy(),
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['r13_low'] = {
        'conditions': {
            **{op: COND_NAMES[i] for i, op in enumerate(range(0xc0, 0xd0))},
            0xc8: 'CS', 0xd0: 'AL', 0xd5: 'EQ', 0xd8: 'CS', 0xd9: 'CC',
            0xda: 'MI', 0xe8: 'MI', 0xe9: 'CS',
        },
        'cmp_semantics': {op: 'sub' for op in CMP_OPS},
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['all_EQ_sub'] = {
        'conditions': {op: 'EQ' for op in BRANCH_OPS},
        'cmp_semantics': {op: 'sub' for op in CMP_OPS},
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['all_NE_sub'] = {
        'conditions': {op: 'NE' for op in BRANCH_OPS},
        'cmp_semantics': {op: 'sub' for op in CMP_OPS},
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['all_AL_sub'] = {
        'conditions': {op: 'AL' for op in BRANCH_OPS},
        'cmp_semantics': {op: 'sub' for op in CMP_OPS},
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['arm_convention'] = {
        'conditions': {
            **{op: COND_NAMES[i] for i, op in enumerate(range(0xc0, 0xd0))},
            0xd0: 'AL', 0xd5: 'NE', 0xd8: 'CS', 0xd9: 'CC', 0xda: 'MI',
            0xe8: 'NE', 0xe9: 'EQ',
        },
        'cmp_semantics': {op: 'sub' for op in CMP_OPS},
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['arm_inverted'] = {
        'conditions': {
            0xc0: 'NE', 0xc1: 'EQ', 0xc2: 'CC', 0xc3: 'CS',
            0xc4: 'PL', 0xc5: 'MI', 0xc6: 'VC', 0xc7: 'VS',
            0xc8: 'LS', 0xc9: 'HI', 0xca: 'LT', 0xcb: 'GE',
            0xcc: 'LE', 0xcd: 'GT', 0xce: 'NV', 0xcf: 'AL',
            0xd0: 'AL', 0xd5: 'EQ', 0xd8: 'CC', 0xd9: 'CS', 0xda: 'PL',
            0xe8: 'EQ', 0xe9: 'NE',
        },
        'cmp_semantics': {op: 'sub' for op in CMP_OPS},
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['all_EQ_xor'] = {
        'conditions': {op: 'EQ' for op in BRANCH_OPS},
        'cmp_semantics': {op: 'xor' for op in CMP_OPS},
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['all_NE_and'] = {
        'conditions': {op: 'NE' for op in BRANCH_OPS},
        'cmp_semantics': {op: 'and' for op in CMP_OPS},
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['all_CS_add'] = {
        'conditions': {op: 'CS' for op in BRANCH_OPS},
        'cmp_semantics': {op: 'add' for op in CMP_OPS},
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['r13_high_link'] = {
        'conditions': r13_high_conds.copy(),
        'cmp_semantics': r13_high_cmp.copy(),
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'ret_model': 'link',
    }

    points['r13_high_shr'] = {
        'conditions': r13_high_conds.copy(),
        'cmp_semantics': r13_high_cmp.copy(),
        'shift_dirs': {op: 'shr' for op in SHIFT_OPS},
        'ret_model': 'stack',
    }

    points['r13_high_mixed'] = {
        'conditions': r13_high_conds.copy(),
        'cmp_semantics': r13_high_cmp.copy(),
        'shift_dirs': {0xf5: 'shr', 0xf6: 'shl', 0xf7: 'rcl', 0x14: 'shl', 0x15: 'shr'},
        'ret_model': 'stack',
    }

    random.seed(42)
    points['random_1'] = {
        'conditions': {op: random.choice(COND_NAMES) for op in BRANCH_OPS},
        'cmp_semantics': {op: random.choice(CMP_SEMANTICS) for op in CMP_OPS},
        'shift_dirs': {op: random.choice(SHIFT_DIRS) for op in SHIFT_OPS},
        'ret_model': random.choice(RET_MODELS),
    }

    random.seed(123)
    points['random_2'] = {
        'conditions': {op: random.choice(COND_NAMES) for op in BRANCH_OPS},
        'cmp_semantics': {op: random.choice(CMP_SEMANTICS) for op in CMP_OPS},
        'shift_dirs': {op: random.choice(SHIFT_DIRS) for op in SHIFT_OPS},
        'ret_model': random.choice(RET_MODELS),
    }

    random.seed(456)
    points['random_3'] = {
        'conditions': {op: random.choice(COND_NAMES) for op in BRANCH_OPS},
        'cmp_semantics': {op: random.choice(CMP_SEMANTICS) for op in CMP_OPS},
        'shift_dirs': {op: random.choice(SHIFT_DIRS) for op in SHIFT_OPS},
        'ret_model': random.choice(RET_MODELS),
    }

    return points


# ---------------------------------------------------------------------------
# Consensus
# ---------------------------------------------------------------------------

def analyze_consensus(all_results):
    cond_consensus = {}
    cmp_consensus = {}
    shift_consensus = {}
    ret_counts = defaultdict(int)

    for op in BRANCH_OPS:
        values = [r['best']['conditions'].get(hex(op), 'AL') for r in all_results.values()]
        counts = defaultdict(int)
        for v in values:
            counts[v] += 1
        most_common = max(counts.items(), key=lambda x: x[1])
        cond_consensus[op] = {
            'value': most_common[0], 'count': most_common[1],
            'total': len(values), 'agreement': most_common[1] / len(values),
            'all_values': dict(counts),
        }

    for op in CMP_OPS:
        values = [r['best']['cmp_semantics'].get(hex(op), 'sub') for r in all_results.values()]
        counts = defaultdict(int)
        for v in values:
            counts[v] += 1
        most_common = max(counts.items(), key=lambda x: x[1])
        cmp_consensus[op] = {
            'value': most_common[0], 'count': most_common[1],
            'total': len(values), 'agreement': most_common[1] / len(values),
            'all_values': dict(counts),
        }

    for op in SHIFT_OPS:
        values = [r['best']['shift_dirs'].get(hex(op), 'shl') for r in all_results.values()]
        counts = defaultdict(int)
        for v in values:
            counts[v] += 1
        most_common = max(counts.items(), key=lambda x: x[1])
        shift_consensus[op] = {
            'value': most_common[0], 'count': most_common[1],
            'total': len(values), 'agreement': most_common[1] / len(values),
            'all_values': dict(counts),
        }

    for r in all_results.values():
        ret_counts[r['best']['ret_model']] += 1

    return cond_consensus, cmp_consensus, shift_consensus, dict(ret_counts)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description='r14 full semantic resolution solver')
    parser.add_argument('--steps', type=int, default=10000)
    parser.add_argument('--max-iter', type=int, default=15)
    parser.add_argument('--quick', action='store_true')
    parser.add_argument('--anneal', action='store_true')
    parser.add_argument('--anneal-iters', type=int, default=1000)
    parser.add_argument('--entries', type=int, default=8)
    parser.add_argument('--no-joint-moves', action='store_true')
    parser.add_argument('--starts', type=int, default=0, help='Number of starting points (0=all)')
    args = parser.parse_args()

    steps = 3000 if args.quick else args.steps
    max_iter = 8 if args.quick else args.max_iter
    joint_moves = not args.no_joint_moves
    num_entries = min(args.entries, len(MULTI_ENTRY_POINTS))
    entries = MULTI_ENTRY_POINTS[:num_entries]

    print("=" * 80)
    print("r14 FULL SEMANTIC RESOLUTION SOLVER (Optimized)")
    print("=" * 80)
    print(f"Entries: {num_entries} ({', '.join(hex(e) for e in entries)})")
    print(f"Steps/entry: {steps}, Max iter: {max_iter}, Mode: {'SA' if args.anneal else 'HC'}")
    print()

    with open(ILM_PATH, 'rb') as f:
        ilm = f.read()
    with open(DLM_PATH, 'rb') as f:
        dlm = f.read()

    # Load target regions
    target_regions = None
    r14_coverage_path = "/home/brutus/dev/linux-phone/novatek-analysis/out/r14_reached_pcs.json"
    if os.path.exists(r14_coverage_path):
        with open(r14_coverage_path) as f:
            cov_data = json.load(f)
        unreached = cov_data.get('unreached_pcs', [])
        if unreached:
            sorted_u = sorted(unreached)
            regions = []
            start = sorted_u[0]
            end = sorted_u[0]
            for pc in sorted_u[1:]:
                if pc - end <= 8:
                    end = pc
                else:
                    if end - start > 100:
                        regions.append((start, end))
                    start = pc
                    end = pc
            if end - start > 100:
                regions.append((start, end))
            target_regions = regions[:10]
            print(f"Targeted regions: {len(target_regions)}")
            print()

    starting_points = get_starting_points()
    if args.starts > 0:
        names = list(starting_points.keys())[:args.starts]
        starting_points = {k: starting_points[k] for k in names}

    all_results = {}

    for name, initial_state in starting_points.items():
        print(f"\n{'='*80}")
        print(f"Start: {name}")
        print(f"{'='*80}")

        t0 = time.time()

        if args.anneal:
            best, score, metrics = simulated_annealing(
                ilm, dlm, initial_state, entries, steps,
                target_regions=target_regions,
                iterations=args.anneal_iters,
                verbose=True,
            )
        else:
            best, score, metrics = joint_hill_climb(
                ilm, dlm, initial_state, entries, steps,
                target_regions=target_regions,
                max_iter=max_iter,
                verbose=True,
                joint_moves=joint_moves,
            )

        elapsed = time.time() - t0

        print(f"\n  Best: score={score:.1f} ({elapsed:.1f}s)")
        print(f"  pcs={metrics['distinct_pcs']}, max_pc=0x{metrics['max_pc']:06x}, "
              f"balanced={metrics['balanced_entries']}/{metrics['total_entries']}, "
              f"valid={metrics['valid_pcs']}, invalid={metrics['invalid_pcs']}, "
              f"unknowns={metrics['unknown_count']}, off_boundary={metrics['off_boundary']}")

        all_results[name] = {
            'best': {
                'conditions': {hex(k): v for k, v in best['conditions'].items()},
                'cmp_semantics': {hex(k): v for k, v in best['cmp_semantics'].items()},
                'shift_dirs': {hex(k): v for k, v in best['shift_dirs'].items()},
                'ret_model': best['ret_model'],
            },
            'score': score,
            'metrics': {k: v for k, v in metrics.items() if k != 'pc_set'},
            'elapsed': elapsed,
        }

    # Consensus
    print("\n" + "=" * 80)
    print("CONSENSUS ANALYSIS")
    print("=" * 80)

    cond_consensus, cmp_consensus, shift_consensus, ret_counts = analyze_consensus(all_results)

    print("\nBranch conditions:")
    for op in sorted(cond_consensus.keys()):
        c = cond_consensus[op]
        vals = ", ".join(f"{v}:{n}" for v, n in sorted(c['all_values'].items()))
        bar = "█" * int(c['agreement'] * 10) + "░" * (10 - int(c['agreement'] * 10))
        print(f"  0x{op:02x}  {c['value']:<6} {c['agreement']:.0%} {bar}  {vals}")

    print("\nCompare semantics:")
    for op in sorted(cmp_consensus.keys()):
        c = cmp_consensus[op]
        vals = ", ".join(f"{v}:{n}" for v, n in sorted(c['all_values'].items()))
        bar = "█" * int(c['agreement'] * 10) + "░" * (10 - int(c['agreement'] * 10))
        print(f"  0x{op:02x}  {c['value']:<6} {c['agreement']:.0%} {bar}  {vals}")

    print("\nShift directions:")
    for op in sorted(shift_consensus.keys()):
        c = shift_consensus[op]
        vals = ", ".join(f"{v}:{n}" for v, n in sorted(c['all_values'].items()))
        bar = "█" * int(c['agreement'] * 10) + "░" * (10 - int(c['agreement'] * 10))
        print(f"  0x{op:02x}  {c['value']:<6} {c['agreement']:.0%} {bar}  {vals}")

    print(f"\nRET model: {ret_counts}")

    # Best overall
    print("\n" + "=" * 80)
    print("BEST OVERALL")
    print("=" * 80)

    best_name = max(all_results.keys(), key=lambda k: all_results[k]['score'])
    best = all_results[best_name]
    print(f"\nBest: {best_name}, score={best['score']:.1f}")
    m = best['metrics']
    print(f"pcs={m['distinct_pcs']}, max_pc=0x{m['max_pc']:06x}, "
          f"balanced={m['balanced_entries']}/{m['total_entries']}, "
          f"valid={m['valid_pcs']}, invalid={m['invalid_pcs']}")

    # Consensus evaluation
    consensus_state = {
        'conditions': {op: c['value'] for op, c in cond_consensus.items()},
        'cmp_semantics': {op: c['value'] for op, c in cmp_consensus.items()},
        'shift_dirs': {op: c['value'] for op, c in shift_consensus.items()},
        'ret_model': max(ret_counts.items(), key=lambda x: x[1])[0] if ret_counts else 'stack',
    }

    print("\n" + "=" * 80)
    print("CONSENSUS EVALUATION")
    print("=" * 80)
    consensus_metrics = evaluate_multi_entry(
        ilm, dlm, consensus_state['conditions'], consensus_state['cmp_semantics'],
        consensus_state['shift_dirs'], consensus_state['ret_model'],
        entries, steps * 2, target_regions  # double steps for final eval
    )
    print(f"score={consensus_metrics['score']:.1f}, pcs={consensus_metrics['distinct_pcs']}, "
          f"max_pc=0x{consensus_metrics['max_pc']:06x}, "
          f"balanced={consensus_metrics['balanced_entries']}/{consensus_metrics['total_entries']}")

    # Save
    out_path = "/home/brutus/dev/linux-phone/novatek-analysis/out/r14_full_resolution_results.json"
    save_data = {
        'starting_points': all_results,
        'cond_consensus': {hex(k): v for k, v in cond_consensus.items()},
        'cmp_consensus': {hex(k): v for k, v in cmp_consensus.items()},
        'shift_consensus': {hex(k): v for k, v in shift_consensus.items()},
        'ret_counts': ret_counts,
        'consensus_state': {
            'conditions': {hex(k): v for k, v in consensus_state['conditions'].items()},
            'cmp_semantics': {hex(k): v for k, v in consensus_state['cmp_semantics'].items()},
            'shift_dirs': {hex(k): v for k, v in consensus_state['shift_dirs'].items()},
            'ret_model': consensus_state['ret_model'],
        },
        'consensus_metrics': {k: v for k, v in consensus_metrics.items() if k != 'pc_set'},
        'best_overall': {
            'name': best_name, 'score': best['score'],
            'state': best['best'], 'metrics': best['metrics'],
        },
        'config': {
            'steps': steps, 'max_iter': max_iter, 'joint_moves': joint_moves,
            'anneal': args.anneal, 'entries': [hex(e) for e in entries],
        },
    }
    with open(out_path, 'w') as f:
        json.dump(save_data, f, indent=2, default=str)
    print(f"\nSaved: {out_path}")


if __name__ == '__main__':
    main()
