#!/usr/bin/env python3
"""
Novatek NT36672C Full Semantic Resolution Solver (r15) — Extended Coverage.

Key innovations over r14:
  1. ALL-entry-point evaluation (414 clean entries from 418 discovered)
  2. ALU opcode semantic resolution as search dimensions (~56 generic ops)
  3. Memory addressing mode inference and documentation
  4. Entry point screening (filter dirty entries)
  5. Coherence metrics to prevent degenerate solutions
  6. r14 conservative assignment as strong prior

Usage:
    python3 joint_hillclimb_solver_r15.py [--quick] [--alu-search] [--entries N]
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
    self.pc += length
ne.CPU._handle_unknown = _quiet_handle_unknown

ILM_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/inputs/ilm.bin"
DLM_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/inputs/dlm.bin"
ENTRIES_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/out/r15_entry_points.json"
SCREENING_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/out/r15_entry_screening.json"
ALU_RES_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/out/r15_alu_resolution.json"

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

COND_NAMES = ['EQ', 'NE', 'CS', 'CC', 'MI', 'PL', 'VS', 'VC',
              'HI', 'LS', 'GE', 'LT', 'GT', 'LE', 'AL', 'NV']

CMP_SEMANTICS = ['sub', 'add', 'xor', 'and', 'or']
SHIFT_DIRS = ['shl', 'shr', 'rcl', 'ror']
ALU_SEMANTICS = ['add', 'sub', 'and', 'or', 'xor', 'mov', 'shl', 'shr', 'cmp', 'nop']

BRANCH_OPS = [0xc0, 0xc1, 0xc2, 0xc3, 0xc4, 0xc5, 0xc6, 0xc7,
              0xc8, 0xc9, 0xca, 0xcb, 0xcc, 0xcd, 0xce, 0xcf,
              0xd0, 0xd5, 0xd8, 0xd9, 0xda, 0xe8, 0xe9]

CMP_OPS = [0xe0, 0xe1, 0xe2, 0xe3, 0xe4, 0xe5, 0xe6, 0xe7]
SHIFT_OPS = [0xf5, 0xf6, 0xf7, 0x14, 0x15]
RET_MODELS = ['stack', 'link']

# Generic ALU ops that need semantic resolution
GENERIC_ALU_OPS = [
    0x82, 0x83, 0x85, 0x87, 0x89, 0x8a, 0x8b, 0x8d, 0x8f, 0x90,
    0x91, 0x92, 0x93, 0x95, 0x98, 0x99, 0x9a, 0x9b, 0x9c, 0x9d,
    0x9e, 0x9f, 0xa0, 0xa1, 0xa2, 0xa3, 0xa5, 0xa7, 0xa8, 0xa9,
    0xaa, 0xab, 0xaf, 0xb5, 0xb7, 0xb8, 0xb9, 0xba, 0xbb, 0xbc,
    0xd1, 0xd2, 0xd3, 0xd7, 0xdb, 0xdc, 0xde, 0xe1, 0xe3, 0xe5,
    0xe7, 0xed, 0xee, 0xff, 0xfb, 0xfd,
]

# ---------------------------------------------------------------------------
# Global state
# ---------------------------------------------------------------------------

_current_conditions = {}
_current_cmp_semantics = {}
_current_shift_dirs = {}
_current_alu_semantics = {}
_branch_decisions = defaultdict(lambda: {'taken': 0, 'not_taken': 0})
_cmp_executions = defaultdict(int)
_alu_executions = defaultdict(int)


# ---------------------------------------------------------------------------
# Handler factories
# ---------------------------------------------------------------------------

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


def _make_alu_handler(semantics):
    def handler(cpu, operands, pc):
        global _alu_executions
        op = cpu.mem_read8(pc)
        _alu_executions[op] += 1
        if len(operands) < 1:
            return
        src, dst, flag = ne.CPU.decode_reg_operand(operands[0])
        a = cpu.R[dst]
        b = cpu.R[src]

        if semantics == 'add':
            result = (a + b) & 0xFFFF
            cpu.set_flags_add(a, b, result)
            cpu.R[dst] = result
        elif semantics == 'sub':
            result = (a - b) & 0xFFFF
            cpu.set_flags_sub(a, b, result)
            cpu.R[dst] = result
        elif semantics == 'and':
            result = a & b
            cpu.set_flags_logic(result)
            cpu.R[dst] = result
        elif semantics == 'or':
            result = a | b
            cpu.set_flags_logic(result)
            cpu.R[dst] = result
        elif semantics == 'xor':
            result = a ^ b
            cpu.set_flags_logic(result)
            cpu.R[dst] = result
        elif semantics == 'mov':
            cpu.R[dst] = b
            cpu.set_flags_zn(b)
        elif semantics == 'shl':
            cpu.flags.C = (a >> 15) & 1
            cpu.R[dst] = (a << 1) & 0xFFFF
            cpu.set_flags_zn(cpu.R[dst])
        elif semantics == 'shr':
            cpu.flags.C = a & 1
            cpu.R[dst] = (a >> 1) & 0xFFFF
            cpu.set_flags_zn(cpu.R[dst])
        elif semantics == 'cmp':
            result = (a - b) & 0xFFFF
            cpu.set_flags_sub(a, b, result)
        elif semantics == 'nop':
            pass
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
    for op in GENERIC_ALU_OPS:
        sem = _current_alu_semantics.get(op, 'add')
        ne.OPCODE_HANDLERS[op] = _make_alu_handler(sem)


# ---------------------------------------------------------------------------
# Entry point loading
# ---------------------------------------------------------------------------

def load_clean_entries():
    """Load screened clean entry points."""
    if os.path.exists(SCREENING_PATH):
        with open(SCREENING_PATH) as f:
            data = json.load(f)
        return data.get('clean_entries', [])
    # Fallback: load all entries
    if os.path.exists(ENTRIES_PATH):
        with open(ENTRIES_PATH) as f:
            data = json.load(f)
        return data.get('all_entries', [])
    return []


def load_alu_hypotheses():
    """Load ALU semantic hypotheses from pattern analysis."""
    if os.path.exists(ALU_RES_PATH):
        with open(ALU_RES_PATH) as f:
            data = json.load(f)
        results = data.get('results', {})
        hypotheses = {}
        for hex_op, info in results.items():
            op = int(hex_op, 16)
            sem = info.get('semantics', 'ADD').lower()
            conf = info.get('confidence', 'UNKNOWN')
            if sem in ALU_SEMANTICS and conf in ('HIGH', 'MEDIUM'):
                hypotheses[op] = sem
        return hypotheses
    return {}


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate_single_entry(ilm, dlm, conditions, cmp_semantics, shift_dirs,
                          alu_semantics, ret_model, entry, steps):
    global _current_conditions, _current_cmp_semantics, _current_shift_dirs
    global _current_alu_semantics, _branch_decisions, _cmp_executions
    global _alu_executions

    _current_conditions = conditions.copy()
    _current_cmp_semantics = cmp_semantics.copy()
    _current_shift_dirs = shift_dirs.copy()
    _current_alu_semantics = alu_semantics.copy()
    _branch_decisions = defaultdict(lambda: {'taken': 0, 'not_taken': 0})
    _cmp_executions = defaultdict(int)
    _alu_executions = defaultdict(int)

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
    off_boundary = 0
    out_of_range = 0

    while cpu.running and steps_run < steps:
        pc_set.add(cpu.pc)
        if cpu.pc > max_pc:
            max_pc = cpu.pc
        if cpu.pc & 1:
            off_boundary += 1
        if cpu.pc < ne.CODE_START or cpu.pc >= ne.CODE_END:
            out_of_range += 1
            break
        cpu.step()
        steps_run += 1

    unknown_count = sum(cpu.unknown_counts.values())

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
        'unknown_count': unknown_count,
        'off_boundary': off_boundary,
        'out_of_range': out_of_range,
    }


def evaluate_multi_entry(ilm, dlm, conditions, cmp_semantics, shift_dirs,
                         alu_semantics, ret_model, entries, steps_per_entry):
    all_pcs = set()
    total_steps = 0
    total_unknown = 0
    total_off_boundary = 0
    total_out_of_range = 0
    max_pc = 0
    all_balances = []
    all_sps = []
    entry_results = []

    for entry in entries:
        m = evaluate_single_entry(ilm, dlm, conditions, cmp_semantics,
                                  shift_dirs, alu_semantics, ret_model,
                                  entry, steps_per_entry)
        all_pcs.update(m['pc_set'])
        total_steps += m['steps']
        total_unknown += m['unknown_count']
        total_off_boundary += m['off_boundary']
        total_out_of_range += m['out_of_range']
        max_pc = max(max_pc, m['max_pc'])
        all_balances.append(m['branch_balance'])
        all_sps.append(m['final_sp'])
        entry_results.append({
            'entry': entry,
            'pcs': m['distinct_pcs'],
            'sp': m['final_sp'],
            'steps': m['steps'],
            'unknowns': m['unknown_count'],
        })

    avg_balance = sum(all_balances) / max(len(all_balances), 1)
    balanced_sp = sum(1 for sp in all_sps if sp == 0)

    # Cross-validation
    valid_pcs = 0
    invalid_pcs = 0
    for pc in all_pcs:
        if ne.CODE_START <= pc < ne.CODE_END and pc < len(ilm):
            op = ilm[pc]
            if op in ne.OPCODE_HANDLERS or op in (0x48, 0x49, 0xdd):
                valid_pcs += 1
            else:
                invalid_pcs += 1

    # Coherence score — STRONG penalties for degenerate execution
    score = 0.0
    score += len(all_pcs) * 10.0
    score += max_pc * 0.01
    score += balanced_sp * 100.0
    score -= sum(abs(sp) for sp in all_sps) * 2.0
    score += 200.0 * (1.0 - abs(0.5 - avg_balance))
    score += total_steps * 0.001
    score -= 100.0 * total_unknown       # Stronger unknown penalty
    score -= 500.0 * total_off_boundary  # Much stronger off-boundary penalty
    score -= 1000.0 * total_out_of_range # Very strong out-of-range penalty
    if total_off_boundary == 0 and total_out_of_range == 0:
        score += 200.0  # Clean execution bonus
    score += valid_pcs * 2.0
    score -= invalid_pcs * 50.0  # Stronger invalid PC penalty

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
        'out_of_range': total_out_of_range,
        'valid_pcs': valid_pcs,
        'invalid_pcs': invalid_pcs,
        'pc_set': all_pcs,
        'entry_results': entry_results,
    }


# ---------------------------------------------------------------------------
# Hill-climbing
# ---------------------------------------------------------------------------

def hill_climb(ilm, dlm, initial_state, entries, steps_per_entry,
               max_iter=5, verbose=True, search_alu=False,
               anchor=None, anchor_weight=500.0):
    """Hill-climb with optional anchoring to prevent degenerate solutions.

    anchor: dict with 'conditions', 'cmp_semantics', etc. to anchor to.
    anchor_weight: penalty per dimension that deviates from anchor.
    """
    current = {
        'conditions': initial_state['conditions'].copy(),
        'cmp_semantics': initial_state['cmp_semantics'].copy(),
        'shift_dirs': initial_state['shift_dirs'].copy(),
        'alu_semantics': initial_state.get('alu_semantics', {}).copy(),
        'ret_model': initial_state['ret_model'],
    }

    def anchored_score(state, metrics):
        """Compute score with anchor penalty."""
        s = metrics['score']
        if anchor:
            for op, val in anchor.get('conditions', {}).items():
                if state['conditions'].get(op) != val:
                    s -= anchor_weight
            for op, val in anchor.get('cmp_semantics', {}).items():
                if state['cmp_semantics'].get(op) != val:
                    s -= anchor_weight
        return s

    current_metrics = evaluate_multi_entry(
        ilm, dlm, current['conditions'], current['cmp_semantics'],
        current['shift_dirs'], current['alu_semantics'], current['ret_model'],
        entries, steps_per_entry
    )
    current_score = anchored_score(current, current_metrics)

    if verbose:
        print(f"  Initial: score={current_score:.1f}, pcs={current_metrics['distinct_pcs']}, "
              f"max_pc=0x{current_metrics['max_pc']:06x}, "
              f"balanced={current_metrics['balanced_entries']}/{current_metrics['total_entries']}, "
              f"off_bound={current_metrics['off_boundary']}, oor={current_metrics['out_of_range']}")

    best = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
    best_score = current_score
    best_metrics = current_metrics

    for iteration in range(max_iter):
        improved = False

        # Phase A: branch conditions
        for op in BRANCH_OPS:
            old_cond = current['conditions'].get(op, 'AL')
            best_local_cond = old_cond
            best_local_score = current_score
            best_local_metrics = current_metrics

            for new_cond in COND_NAMES:
                if new_cond == old_cond:
                    continue
                trial = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
                trial['conditions'][op] = new_cond
                metrics = evaluate_multi_entry(
                    ilm, dlm, trial['conditions'], trial['cmp_semantics'],
                    trial['shift_dirs'], trial['alu_semantics'], trial['ret_model'],
                    entries, steps_per_entry
                )
                s = anchored_score(trial, metrics)
                if s > best_local_score:
                    best_local_score = s
                    best_local_cond = new_cond
                    best_local_metrics = metrics

            if best_local_cond != old_cond:
                current['conditions'][op] = best_local_cond
                current_score = best_local_score
                current_metrics = best_local_metrics
                improved = True
                if verbose:
                    print(f"    cond 0x{op:02x}: {old_cond}->{best_local_cond} "
                          f"(score={current_score:.1f}, pcs={current_metrics['distinct_pcs']}, "
                          f"offb={current_metrics['off_boundary']}, oor={current_metrics['out_of_range']})")
                if current_score > best_score:
                    best = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
                    best_score = current_score
                    best_metrics = current_metrics

        # Phase B: compare semantics
        for op in CMP_OPS:
            old_sem = current['cmp_semantics'].get(op, 'sub')
            best_local_sem = old_sem
            best_local_score = current_score
            best_local_metrics = current_metrics

            for new_sem in CMP_SEMANTICS:
                if new_sem == old_sem:
                    continue
                trial = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
                trial['cmp_semantics'][op] = new_sem
                metrics = evaluate_multi_entry(
                    ilm, dlm, trial['conditions'], trial['cmp_semantics'],
                    trial['shift_dirs'], trial['alu_semantics'], trial['ret_model'],
                    entries, steps_per_entry
                )
                s = anchored_score(trial, metrics)
                if s > best_local_score:
                    best_local_score = s
                    best_local_sem = new_sem
                    best_local_metrics = metrics

            if best_local_sem != old_sem:
                current['cmp_semantics'][op] = best_local_sem
                current_score = best_local_score
                current_metrics = best_local_metrics
                improved = True
                if verbose:
                    print(f"    cmp 0x{op:02x}: {old_sem}->{best_local_sem} "
                          f"(score={current_score:.1f}, pcs={current_metrics['distinct_pcs']})")
                if current_score > best_score:
                    best = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
                    best_score = current_score
                    best_metrics = current_metrics

        # Phase C: shift directions
        for op in SHIFT_OPS:
            old_dir = current['shift_dirs'].get(op, 'shl')
            best_local_dir = old_dir
            best_local_score = current_score
            best_local_metrics = current_metrics

            for new_dir in SHIFT_DIRS:
                if new_dir == old_dir:
                    continue
                trial = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
                trial['shift_dirs'][op] = new_dir
                metrics = evaluate_multi_entry(
                    ilm, dlm, trial['conditions'], trial['cmp_semantics'],
                    trial['shift_dirs'], trial['alu_semantics'], trial['ret_model'],
                    entries, steps_per_entry
                )
                s = anchored_score(trial, metrics)
                if s > best_local_score:
                    best_local_score = s
                    best_local_dir = new_dir
                    best_local_metrics = metrics

            if best_local_dir != old_dir:
                current['shift_dirs'][op] = best_local_dir
                current_score = best_local_score
                current_metrics = best_local_metrics
                improved = True
                if verbose:
                    print(f"    shift 0x{op:02x}: {old_dir}->{best_local_dir} "
                          f"(score={current_score:.1f}, pcs={current_metrics['distinct_pcs']})")
                if current_score > best_score:
                    best = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
                    best_score = current_score
                    best_metrics = current_metrics

        # Phase D: ALU semantics (if enabled)
        if search_alu:
            for op in GENERIC_ALU_OPS:
                old_sem = current['alu_semantics'].get(op, 'add')
                best_local_sem = old_sem
                best_local_score = current_score
                best_local_metrics = current_metrics

                for new_sem in ALU_SEMANTICS:
                    if new_sem == old_sem:
                        continue
                    trial = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
                    trial['alu_semantics'][op] = new_sem
                    metrics = evaluate_multi_entry(
                        ilm, dlm, trial['conditions'], trial['cmp_semantics'],
                        trial['shift_dirs'], trial['alu_semantics'], trial['ret_model'],
                        entries, steps_per_entry
                    )
                    s = anchored_score(trial, metrics)
                    if s > best_local_score:
                        best_local_score = s
                        best_local_sem = new_sem
                        best_local_metrics = metrics

                if best_local_sem != old_sem:
                    current['alu_semantics'][op] = best_local_sem
                    current_score = best_local_score
                    current_metrics = best_local_metrics
                    improved = True
                    if verbose:
                        print(f"    alu 0x{op:02x}: {old_sem}->{best_local_sem} "
                              f"(score={current_score:.1f}, pcs={current_metrics['distinct_pcs']})")
                    if current_score > best_score:
                        best = {k: v.copy() if isinstance(v, dict) else v for k, v in current.items()}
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
# Starting points
# ---------------------------------------------------------------------------

def get_starting_points(alu_hypotheses):
    points = {}

    r14_conds = {
        0xc0: 'NE', 0xc1: 'EQ', 0xc2: 'CS', 0xc3: 'CC',
        0xc4: 'MI', 0xc5: 'PL', 0xc6: 'VS', 0xc7: 'VC',
        0xc8: 'CC', 0xc9: 'LS', 0xca: 'GE', 0xcb: 'LT',
        0xcc: 'GT', 0xcd: 'LE', 0xce: 'AL', 0xcf: 'NV',
        0xd0: 'AL', 0xd5: 'PL', 0xd8: 'EQ', 0xd9: 'CC',
        0xda: 'MI', 0xe8: 'CC', 0xe9: 'GT',
    }
    r14_cmp = {
        0xe0: 'sub', 0xe1: 'sub', 0xe2: 'and', 0xe3: 'sub',
        0xe4: 'sub', 0xe5: 'sub', 0xe6: 'add', 0xe7: 'sub',
    }

    points['r14_conservative'] = {
        'conditions': r14_conds.copy(),
        'cmp_semantics': r14_cmp.copy(),
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'alu_semantics': alu_hypotheses.copy(),
        'ret_model': 'stack',
    }

    points['r14_conservative_noalu'] = {
        'conditions': r14_conds.copy(),
        'cmp_semantics': r14_cmp.copy(),
        'shift_dirs': {op: 'shl' for op in SHIFT_OPS},
        'alu_semantics': {},
        'ret_model': 'stack',
    }

    return points


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description='r15 extended coverage solver')
    parser.add_argument('--steps', type=int, default=10000)
    parser.add_argument('--fast-steps', type=int, default=2000)
    parser.add_argument('--max-iter', type=int, default=5)
    parser.add_argument('--quick', action='store_true')
    parser.add_argument('--alu-search', action='store_true')
    parser.add_argument('--entries', type=int, default=0, help='Max entries (0=all clean)')
    parser.add_argument('--anchor-weight', type=float, default=500.0)
    args = parser.parse_args()

    steps = 3000 if args.quick else args.steps
    fast_steps = 500 if args.quick else args.fast_steps
    max_iter = 3 if args.quick else args.max_iter

    print("=" * 80)
    print("r15 EXTENDED COVERAGE SOLVER")
    print("=" * 80)

    with open(ILM_PATH, 'rb') as f:
        ilm = f.read()
    with open(DLM_PATH, 'rb') as f:
        dlm = f.read()

    clean_entries = load_clean_entries()
    alu_hypotheses = load_alu_hypotheses()

    if args.entries > 0:
        clean_entries = clean_entries[:args.entries]

    print(f"\nClean entries: {len(clean_entries)}")
    print(f"ALU hypotheses: {len(alu_hypotheses)}")
    print(f"Steps/entry: {steps} (fast: {fast_steps})")

    starting_points = get_starting_points(alu_hypotheses)

    # Phase 1: Baseline evaluation
    print(f"\n{'='*80}")
    print("PHASE 1: Baseline evaluation (r14 conservative)")
    print(f"{'='*80}")

    baseline_state = starting_points['r14_conservative']
    t0 = time.time()
    baseline_metrics = evaluate_multi_entry(
        ilm, dlm, baseline_state['conditions'], baseline_state['cmp_semantics'],
        baseline_state['shift_dirs'], baseline_state['alu_semantics'],
        baseline_state['ret_model'], clean_entries, steps
    )
    elapsed = time.time() - t0

    print(f"\nBaseline (r14_conservative + {len(clean_entries)} entries):")
    print(f"  Score: {baseline_metrics['score']:.1f}")
    print(f"  Distinct PCs: {baseline_metrics['distinct_pcs']}")
    print(f"  Max PC: 0x{baseline_metrics['max_pc']:06x}")
    print(f"  Balanced SP: {baseline_metrics['balanced_entries']}/{baseline_metrics['total_entries']}")
    print(f"  Unknown: {baseline_metrics['unknown_count']}")
    print(f"  Off-boundary: {baseline_metrics['off_boundary']}")
    print(f"  Out-of-range: {baseline_metrics['out_of_range']}")
    print(f"  Valid PCs: {baseline_metrics['valid_pcs']}, Invalid: {baseline_metrics['invalid_pcs']}")
    print(f"  Branch balance: {baseline_metrics['branch_balance']:.3f}")
    print(f"  Time: {elapsed:.1f}s")

    r14_pcs = 1411
    improvement = baseline_metrics['distinct_pcs'] - r14_pcs
    pct = (improvement / r14_pcs) * 100
    print(f"\n  vs r14 ({r14_pcs} PCs): {improvement:+d} ({pct:+.1f}%)")

    target = 3000
    if baseline_metrics['distinct_pcs'] >= target:
        print(f"  *** TARGET {target}+ ACHIEVED! ***")

    # Phase 2: Hill-climbing (anchored to r14 conservative)
    if not args.quick:
        print(f"\n{'='*80}")
        print(f"PHASE 2: Anchored hill-climbing (anchor_weight={args.anchor_weight})")
        print(f"{'='*80}")

        anchor = {
            'conditions': baseline_state['conditions'].copy(),
            'cmp_semantics': baseline_state['cmp_semantics'].copy(),
        }

        for name, state in starting_points.items():
            print(f"\n--- Start: {name} ---")
            t0 = time.time()
            best, score, metrics = hill_climb(
                ilm, dlm, state, clean_entries, fast_steps,
                max_iter=max_iter, verbose=True,
                search_alu=args.alu_search,
                anchor=anchor, anchor_weight=args.anchor_weight
            )
            elapsed = time.time() - t0

            print(f"  Best: score={score:.1f} ({elapsed:.1f}s)")
            print(f"  pcs={metrics['distinct_pcs']}, off_bound={metrics['off_boundary']}, "
                  f"oor={metrics['out_of_range']}, unknown={metrics['unknown_count']}")

    # Save results
    out = {
        'r15_baseline_pcs': baseline_metrics['distinct_pcs'],
        'r14_pcs': r14_pcs,
        'improvement': improvement,
        'improvement_pct': pct,
        'target': target,
        'target_achieved': baseline_metrics['distinct_pcs'] >= target,
        'clean_entries_count': len(clean_entries),
        'alu_hypotheses_count': len(alu_hypotheses),
        'baseline_score': baseline_metrics['score'],
        'max_pc': baseline_metrics['max_pc'],
        'balanced_entries': baseline_metrics['balanced_entries'],
        'unknown_count': baseline_metrics['unknown_count'],
        'off_boundary': baseline_metrics['off_boundary'],
        'out_of_range': baseline_metrics['out_of_range'],
        'valid_pcs': baseline_metrics['valid_pcs'],
        'invalid_pcs': baseline_metrics['invalid_pcs'],
        'branch_balance': baseline_metrics['branch_balance'],
        'conditions': {hex(k): v for k, v in baseline_state['conditions'].items()},
        'cmp_semantics': {hex(k): v for k, v in baseline_state['cmp_semantics'].items()},
        'shift_dirs': {hex(k): v for k, v in baseline_state['shift_dirs'].items()},
        'alu_semantics': {hex(k): v for k, v in baseline_state['alu_semantics'].items()},
        'ret_model': baseline_state['ret_model'],
        'reached_pcs': sorted(baseline_metrics['pc_set']),
        'entry_results': baseline_metrics['entry_results'],
        'config': {
            'steps': steps,
            'fast_steps': fast_steps,
            'max_iter': max_iter,
            'alu_search': args.alu_search,
        },
    }

    out_path = "/home/brutus/dev/linux-phone/novatek-analysis/out/r15_final_results.json"
    with open(out_path, 'w') as f:
        json.dump(out, f, indent=2, default=str)
    print(f"\nSaved: {out_path}")


if __name__ == '__main__':
    main()
