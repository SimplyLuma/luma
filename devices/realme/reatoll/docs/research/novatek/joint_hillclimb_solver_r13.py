#!/usr/bin/env python3
"""
Joint Hill-Climbing Solver for Branch Conditions + Compare/ALU Semantics (r13).

Prior work (r12) established:
  - Branch conditions and compare semantics are JOINTLY COUPLED
  - SUB is the leading compare semantics (best for 5/6 assignments)
  - Hill-climbing converged to 258 distinct PCs, SP=0, balance=0.50
  - But: broad optimum — many assignments produce similar coherence

This solver addresses the coupling directly:
  1. Per-opcode compare semantics (0xe0-e7 each get their own operation)
  2. Alternating coordinate descent: conditions ↔ compare semantics
  3. Joint moves: change one condition AND one compare semantic simultaneously
  4. Multi-start with consensus: find assignments that converge from multiple
     starting points (higher confidence than single-run optima)
  5. Expanded coherence metrics for better discrimination

Search space:
  - 23 branch opcodes × 16 conditions = 368 dimensions
  -  8 compare opcodes (0xe0-e7) × 5 semantics = 40 dimensions
  - Total: 408 dimensions, jointly optimized

Compare semantics (flag effects):
  - sub:  result = a - b,  flags from subtraction (Z,N,C=borrow,V=overflow)
  - add:  result = a + b,  flags from addition (Z,N,C=carry,V=overflow)
  - xor:  result = a ^ b,  flags from logic (Z,N; C=V=false)
  - and:  result = a & b,  flags from logic (Z,N; C=V=false)
  - or:   result = a | b,  flags from logic (Z,N; C=V=false)

Usage:
    python3 joint_hillclimb_solver_r13.py [--steps N] [--restarts N] [--quick]
"""

import sys
import os
import json
import time
import argparse
import importlib.util
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

spec = importlib.util.spec_from_file_location(
    "novatek_emulator",
    "/home/brutus/dev/linux-phone/novatek-analysis/src/novatek_emulator.py"
)
ne = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ne)

ILM_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/inputs/ilm.bin"
DLM_PATH = "/home/brutus/dev/linux-phone/novatek-analysis/inputs/dlm.bin"

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

COND_NAMES = ['EQ', 'NE', 'CS', 'CC', 'MI', 'PL', 'VS', 'VC',
              'HI', 'LS', 'GE', 'LT', 'GT', 'LE', 'AL', 'NV']

CMP_SEMANTICS = ['sub', 'add', 'xor', 'and', 'or']

BRANCH_OPS = [0xc0, 0xc1, 0xc2, 0xc3, 0xc4, 0xc5, 0xc6, 0xc7,
              0xc8, 0xc9, 0xca, 0xcb, 0xcc, 0xcd, 0xce, 0xcf,
              0xd0, 0xd5, 0xd8, 0xd9, 0xda, 0xe8, 0xe9]

CMP_OPS = [0xe0, 0xe1, 0xe2, 0xe3, 0xe4, 0xe5, 0xe6, 0xe7]

ENTRY_POINT = 0x4df6

# ---------------------------------------------------------------------------
# Global state for handler overrides
# ---------------------------------------------------------------------------

_current_conditions = {}
_current_cmp_semantics = {}
_branch_decisions = defaultdict(lambda: {'taken': 0, 'not_taken': 0})
_cmp_executions = defaultdict(int)
_unknown_opcode_count = 0
_off_boundary_fetches = 0
_call_count = 0
_return_count = 0


def _branch_handler(cpu, operands, pc):
    """Branch handler with configurable condition per opcode."""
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
    """Create a compare handler with the given flag semantics."""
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


def _install_handlers():
    """Install our branch/compare handlers into the dispatch table."""
    for op in BRANCH_OPS:
        ne.OPCODE_HANDLERS[op] = _branch_handler
    for op in CMP_OPS:
        sem = _current_cmp_semantics.get(op, 'sub')
        ne.OPCODE_HANDLERS[op] = _make_cmp_handler(sem)


def _count_unknown_handler(cpu, operands, pc):
    """Wrapper to count unknown opcodes."""
    global _unknown_opcode_count
    _unknown_opcode_count += 1


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate(ilm, dlm, conditions, cmp_semantics, entry=ENTRY_POINT, steps=20000):
    """Evaluate a joint (conditions, cmp_semantics) assignment.

    Returns coherence metrics dictionary.
    """
    global _current_conditions, _current_cmp_semantics, _branch_decisions
    global _cmp_executions, _unknown_opcode_count, _off_boundary_fetches
    global _call_count, _return_count

    _current_conditions = conditions.copy()
    _current_cmp_semantics = cmp_semantics.copy()
    _branch_decisions = defaultdict(lambda: {'taken': 0, 'not_taken': 0})
    _cmp_executions = defaultdict(int)
    _unknown_opcode_count = 0
    _off_boundary_fetches = 0
    _call_count = 0
    _return_count = 0

    _install_handlers()

    cpu = ne.CPU(ilm, dlm)
    cpu.pc = entry
    cpu.ret_model = 'stack'
    cpu.running = True

    pc_set = set()
    max_pc = 0
    steps_run = 0
    prev_pc = entry

    while cpu.running and steps_run < steps:
        pc_set.add(cpu.pc)
        if cpu.pc > max_pc:
            max_pc = cpu.pc

        # Track calls and returns for return-rate metric
        op = cpu.mem_read8(cpu.pc)
        if op == 0x49:  # CALL
            _call_count += 1
        elif op == 0xdd and cpu.mem_read8(cpu.pc + 1) == 0x9e:  # RET
            _return_count += 1

        # Track off-boundary fetches (PC not 2-byte aligned)
        if cpu.pc & 1:
            _off_boundary_fetches += 1

        prev_pc = cpu.pc
        cpu.step()
        steps_run += 1

    total_taken = sum(v['taken'] for v in _branch_decisions.values())
    total_not = sum(v['not_taken'] for v in _branch_decisions.values())
    total = total_taken + total_not
    branch_balance = total_taken / max(total, 1)

    # Return rate capped at 1.0 — reported as metric only, not scored.
    # CALL/RET semantics are not yet well-established, so this is informational.
    return_rate = min(_return_count / max(_call_count, 1), 1.0)

    # --- Coherence score (expanded from r12) ---
    score = 0.0
    score += len(pc_set) * 10.0                                    # Code coverage
    score += max_pc * 0.01                                          # Depth reached
    if cpu.sp == 0:
        score += 500.0                                              # Stack balanced
    else:
        score -= abs(cpu.sp) * 2.0                                  # Penalty for unbalanced
    score += 200.0 * (1.0 - abs(0.5 - branch_balance))             # Branch balance near 0.5
    score += steps_run * 0.01                                       # Completion
    score -= 50.0 * _unknown_opcode_count                           # Unknown opcode penalty
    # Strong per-occurrence penalty for off-boundary fetches — these indicate
    # the CPU has gone off into data/garbage and the trajectory is meaningless.
    score -= 200.0 * _off_boundary_fetches                          # Off-boundary penalty
    if _off_boundary_fetches == 0:
        score += 50.0                                               # Clean fetch bonus

    return {
        'score': score,
        'steps': steps_run,
        'distinct_pcs': len(pc_set),
        'max_pc': max_pc,
        'final_sp': cpu.sp,
        'final_pc': cpu.pc,
        'branches_taken': total_taken,
        'branches_not_taken': total_not,
        'branch_balance': branch_balance,
        'return_rate': return_rate,
        'unknown_count': _unknown_opcode_count,
        'off_boundary': _off_boundary_fetches,
        'running': cpu.running,
        'cmp_executions': dict(_cmp_executions),
    }


# ---------------------------------------------------------------------------
# Joint Hill-Climbing Solver
# ---------------------------------------------------------------------------

def joint_hill_climb(ilm, dlm, initial_conditions, initial_cmp_semantics,
                      entry=ENTRY_POINT, steps=20000, max_iter=50,
                      verbose=True, joint_moves=True):
    """Joint hill-climbing over branch conditions AND compare semantics.

    Uses alternating coordinate descent with optional joint moves:
      Phase A: optimize each branch condition (fix compare semantics)
      Phase B: optimize each compare semantic (fix branch conditions)
      Phase C: joint moves — change one condition + one semantic together

    Returns (best_conditions, best_cmp_semantics, best_score, best_metrics)
    """
    current_conds = initial_conditions.copy()
    current_cmp = initial_cmp_semantics.copy()

    current_metrics = evaluate(ilm, dlm, current_conds, current_cmp, entry, steps)
    current_score = current_metrics['score']

    if verbose:
        print(f"  Initial: score={current_score:.1f}, pcs={current_metrics['distinct_pcs']}, "
              f"max_pc=0x{current_metrics['max_pc']:06x}, sp={current_metrics['final_sp']}, "
              f"balance={current_metrics['branch_balance']:.2f}, "
              f"ret_rate={current_metrics['return_rate']:.2f}")

    best_conds = current_conds.copy()
    best_cmp = current_cmp.copy()
    best_score = current_score
    best_metrics = current_metrics

    for iteration in range(max_iter):
        improved = False

        # --- Phase A: optimize branch conditions ---
        for op in BRANCH_OPS:
            old_cond = current_conds[op]
            best_local_cond = old_cond
            best_local_score = current_score
            best_local_metrics = current_metrics

            for new_cond in COND_NAMES:
                if new_cond == old_cond:
                    continue
                trial_conds = current_conds.copy()
                trial_conds[op] = new_cond
                metrics = evaluate(ilm, dlm, trial_conds, current_cmp, entry, steps)
                if metrics['score'] > best_local_score:
                    best_local_score = metrics['score']
                    best_local_cond = new_cond
                    best_local_metrics = metrics

            if best_local_cond != old_cond:
                if verbose:
                    print(f"    iter {iteration} A: 0x{op:02x} {old_cond}→{best_local_cond}: "
                          f"{current_score:.1f}→{best_local_score:.1f} "
                          f"(pcs={best_local_metrics['distinct_pcs']}, "
                          f"sp={best_local_metrics['final_sp']})")
                current_conds[op] = best_local_cond
                current_score = best_local_score
                current_metrics = best_local_metrics
                improved = True

                if current_score > best_score:
                    best_conds = current_conds.copy()
                    best_cmp = current_cmp.copy()
                    best_score = current_score
                    best_metrics = current_metrics

        # --- Phase B: optimize compare semantics ---
        for op in CMP_OPS:
            old_sem = current_cmp[op]
            best_local_sem = old_sem
            best_local_score = current_score
            best_local_metrics = current_metrics

            for new_sem in CMP_SEMANTICS:
                if new_sem == old_sem:
                    continue
                trial_cmp = current_cmp.copy()
                trial_cmp[op] = new_sem
                metrics = evaluate(ilm, dlm, current_conds, trial_cmp, entry, steps)
                if metrics['score'] > best_local_score:
                    best_local_score = metrics['score']
                    best_local_sem = new_sem
                    best_local_metrics = metrics

            if best_local_sem != old_sem:
                if verbose:
                    print(f"    iter {iteration} B: cmp 0x{op:02x} {old_sem}→{best_local_sem}: "
                          f"{current_score:.1f}→{best_local_score:.1f} "
                          f"(pcs={best_local_metrics['distinct_pcs']}, "
                          f"sp={best_local_metrics['final_sp']})")
                current_cmp[op] = best_local_sem
                current_score = best_local_score
                current_metrics = best_local_metrics
                improved = True

                if current_score > best_score:
                    best_conds = current_conds.copy()
                    best_cmp = current_cmp.copy()
                    best_score = current_score
                    best_metrics = current_metrics

        # --- Phase C: joint moves (condition + semantic together) ---
        if joint_moves and improved:
            # Try changing the most impactful condition + semantic pairs
            for cond_op in [0xd5, 0xe8, 0xe9, 0xc8]:  # highest-impact ops from r12
                for cmp_op in [0xe2, 0xe6, 0xe0]:  # most common compares
                    old_cond = current_conds[cond_op]
                    old_sem = current_cmp[cmp_op]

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
                            trial_conds = current_conds.copy()
                            trial_cmp = current_cmp.copy()
                            trial_conds[cond_op] = new_cond
                            trial_cmp[cmp_op] = new_sem
                            metrics = evaluate(ilm, dlm, trial_conds, trial_cmp, entry, steps)
                            if metrics['score'] > best_joint_score:
                                best_joint_score = metrics['score']
                                best_joint_cond = new_cond
                                best_joint_sem = new_sem
                                best_joint_metrics = metrics

                    if best_joint_cond != old_cond or best_joint_sem != old_sem:
                        if verbose:
                            print(f"    iter {iteration} C: JOINT 0x{cond_op:02x} {old_cond}→{best_joint_cond} + "
                                  f"cmp 0x{cmp_op:02x} {old_sem}→{best_joint_sem}: "
                                  f"{current_score:.1f}→{best_joint_score:.1f}")
                        current_conds[cond_op] = best_joint_cond
                        current_cmp[cmp_op] = best_joint_sem
                        current_score = best_joint_score
                        current_metrics = best_joint_metrics
                        improved = True

                        if current_score > best_score:
                            best_conds = current_conds.copy()
                            best_cmp = current_cmp.copy()
                            best_score = current_score
                            best_metrics = current_metrics

        if not improved:
            if verbose:
                print(f"    iter {iteration}: converged (no improvement)")
            break

    return best_conds, best_cmp, best_score, best_metrics


# ---------------------------------------------------------------------------
# Starting point generators
# ---------------------------------------------------------------------------

def get_starting_points():
    """Generate diverse starting points for multi-start optimization."""
    points = {}

    # 1. r12 best (from "hypothesis" start)
    points['r12_best'] = (
        {
            **{op: COND_NAMES[i] for i, op in enumerate(range(0xc0, 0xd0))},
            0xc8: 'CS', 0xd0: 'AL', 0xd5: 'EQ', 0xd8: 'CS', 0xd9: 'CC',
            0xda: 'MI', 0xe8: 'MI', 0xe9: 'CS',
        },
        {op: 'sub' for op in CMP_OPS},
    )

    # 2. all_EQ conditions + all_SUB compares
    points['all_EQ_sub'] = (
        {op: 'EQ' for op in BRANCH_OPS},
        {op: 'sub' for op in CMP_OPS},
    )

    # 3. all_NE conditions + all_SUB compares
    points['all_NE_sub'] = (
        {op: 'NE' for op in BRANCH_OPS},
        {op: 'sub' for op in CMP_OPS},
    )

    # 4. Static hypothesis + all_SUB compares
    points['hypothesis_sub'] = (
        {
            **{op: COND_NAMES[i] for i, op in enumerate(range(0xc0, 0xd0))},
            0xd0: 'AL', 0xd5: 'NE', 0xd8: 'CS', 0xd9: 'CC', 0xda: 'MI',
            0xe8: 'NE', 0xe9: 'EQ',
        },
        {op: 'sub' for op in CMP_OPS},
    )

    # 5. all_EQ conditions + all_XOR compares (test logic-based compares)
    points['all_EQ_xor'] = (
        {op: 'EQ' for op in BRANCH_OPS},
        {op: 'xor' for op in CMP_OPS},
    )

    # 6. r12 best conditions + mixed compare semantics
    points['r12_mixed_cmp'] = (
        {
            **{op: COND_NAMES[i] for i, op in enumerate(range(0xc0, 0xd0))},
            0xc8: 'CS', 0xd0: 'AL', 0xd5: 'EQ', 0xd8: 'CS', 0xd9: 'CC',
            0xda: 'MI', 0xe8: 'MI', 0xe9: 'CS',
        },
        {0xe0: 'sub', 0xe1: 'xor', 0xe2: 'sub', 0xe3: 'and',
         0xe4: 'sub', 0xe5: 'or', 0xe6: 'sub', 0xe7: 'xor'},
    )

    # 7. all_AL (unconditional) + all_SUB — baseline
    points['all_AL_sub'] = (
        {op: 'AL' for op in BRANCH_OPS},
        {op: 'sub' for op in CMP_OPS},
    )

    # 8. Inverted key conditions from r12 (test opposite direction)
    points['r12_inverted'] = (
        {
            **{op: COND_NAMES[i] for i, op in enumerate(range(0xc0, 0xd0))},
            0xc8: 'HI', 0xd0: 'AL', 0xd5: 'NE', 0xd8: 'CS', 0xd9: 'CC',
            0xda: 'MI', 0xe8: 'NE', 0xe9: 'EQ',
        },
        {op: 'sub' for op in CMP_OPS},
    )

    return points


# ---------------------------------------------------------------------------
# Consensus analysis
# ---------------------------------------------------------------------------

def analyze_consensus(all_results):
    """Analyze consensus across multiple starting points.

    Returns per-opcode consensus (most common value + agreement rate).
    Note: result dicts use hex-string keys (e.g. "0xc0"), so we convert.
    """
    cond_consensus = {}
    cmp_consensus = {}

    for op in BRANCH_OPS:
        key = hex(op)
        values = [r['best_conditions'].get(key, 'AL') for r in all_results.values()]
        counts = defaultdict(int)
        for v in values:
            counts[v] += 1
        most_common = max(counts.items(), key=lambda x: x[1])
        cond_consensus[op] = {
            'value': most_common[0],
            'count': most_common[1],
            'total': len(values),
            'agreement': most_common[1] / len(values),
            'all_values': dict(counts),
        }

    for op in CMP_OPS:
        key = hex(op)
        values = [r['best_cmp_semantics'].get(key, 'sub') for r in all_results.values()]
        counts = defaultdict(int)
        for v in values:
            counts[v] += 1
        most_common = max(counts.items(), key=lambda x: x[1])
        cmp_consensus[op] = {
            'value': most_common[0],
            'count': most_common[1],
            'total': len(values),
            'agreement': most_common[1] / len(values),
            'all_values': dict(counts),
        }

    return cond_consensus, cmp_consensus


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description='Joint hill-climbing solver (r13)')
    parser.add_argument('--steps', type=int, default=20000, help='Steps per evaluation')
    parser.add_argument('--max-iter', type=int, default=50, help='Max iterations per restart')
    parser.add_argument('--quick', action='store_true', help='Quick mode (fewer steps/iterations)')
    parser.add_argument('--no-joint-moves', action='store_true', help='Disable joint moves (Phase C)')
    args = parser.parse_args()

    steps = 5000 if args.quick else args.steps
    max_iter = 20 if args.quick else args.max_iter
    joint_moves = not args.no_joint_moves

    print("=" * 80)
    print("JOINT HILL-CLIMBING SOLVER (r13)")
    print("Branch Conditions × Compare/ALU Semantics — Simultaneous Optimization")
    print("=" * 80)
    print()
    print(f"Search space: {len(BRANCH_OPS)} branch ops × {len(COND_NAMES)} conditions + "
          f"{len(CMP_OPS)} compare ops × {len(CMP_SEMANTICS)} semantics")
    print(f"Steps per eval: {steps}, Max iterations: {max_iter}, Joint moves: {joint_moves}")
    print()

    with open(ILM_PATH, 'rb') as f:
        ilm = f.read()
    with open(DLM_PATH, 'rb') as f:
        dlm = f.read()

    starting_points = get_starting_points()
    all_results = {}

    for name, (init_conds, init_cmp) in starting_points.items():
        print(f"\n{'='*80}")
        print(f"Starting point: {name}")
        print(f"{'='*80}")

        t0 = time.time()
        best_conds, best_cmp, score, metrics = joint_hill_climb(
            ilm, dlm, init_conds, init_cmp,
            entry=ENTRY_POINT, steps=steps, max_iter=max_iter,
            verbose=True, joint_moves=joint_moves,
        )
        elapsed = time.time() - t0

        print(f"\n  Best score: {score:.1f} (took {elapsed:.1f}s)")
        print(f"  Metrics: pcs={metrics['distinct_pcs']}, max_pc=0x{metrics['max_pc']:06x}, "
              f"sp={metrics['final_sp']}, balance={metrics['branch_balance']:.2f}, "
              f"ret_rate={metrics['return_rate']:.2f}, "
              f"unknowns={metrics['unknown_count']}")

        print(f"\n  Best conditions:")
        for op in sorted(best_conds.keys()):
            changed = " *" if best_conds[op] != init_conds.get(op) else ""
            print(f"    0x{op:02x}: {best_conds[op]}{changed}")

        print(f"\n  Best compare semantics:")
        for op in sorted(best_cmp.keys()):
            changed = " *" if best_cmp[op] != init_cmp.get(op) else ""
            print(f"    0x{op:02x}: {best_cmp[op]}{changed}")

        all_results[name] = {
            'best_conditions': {hex(k): v for k, v in best_conds.items()},
            'best_cmp_semantics': {hex(k): v for k, v in best_cmp.items()},
            'score': score,
            'metrics': metrics,
            'elapsed': elapsed,
        }

    # --- Consensus analysis ---
    print("\n" + "=" * 80)
    print("CONSENSUS ANALYSIS")
    print("=" * 80)

    cond_consensus, cmp_consensus = analyze_consensus(all_results)

    print("\nBranch condition consensus:")
    print(f"  {'Op':<6} {'Consensus':<10} {'Agreement':<12} {'All values'}")
    print("  " + "-" * 60)
    for op in sorted(cond_consensus.keys()):
        c = cond_consensus[op]
        values_str = ", ".join(f"{v}:{n}" for v, n in sorted(c['all_values'].items()))
        bar = "█" * int(c['agreement'] * 10) + "░" * (10 - int(c['agreement'] * 10))
        print(f"  0x{op:02x}  {c['value']:<10} {c['agreement']:.0%} {bar}  {values_str}")

    print("\nCompare semantics consensus:")
    print(f"  {'Op':<6} {'Consensus':<10} {'Agreement':<12} {'All values'}")
    print("  " + "-" * 60)
    for op in sorted(cmp_consensus.keys()):
        c = cmp_consensus[op]
        values_str = ", ".join(f"{v}:{n}" for v, n in sorted(c['all_values'].items()))
        bar = "█" * int(c['agreement'] * 10) + "░" * (10 - int(c['agreement'] * 10))
        print(f"  0x{op:02x}  {c['value']:<10} {c['agreement']:.0%} {bar}  {values_str}")

    # --- Best overall ---
    print("\n" + "=" * 80)
    print("BEST OVERALL RESULT")
    print("=" * 80)

    best_name = max(all_results.keys(), key=lambda k: all_results[k]['score'])
    best = all_results[best_name]
    print(f"\nBest starting point: {best_name}")
    print(f"Best score: {best['score']:.1f}")
    print(f"Metrics: pcs={best['metrics']['distinct_pcs']}, "
          f"max_pc=0x{best['metrics']['max_pc']:06x}, "
          f"sp={best['metrics']['final_sp']}, "
          f"balance={best['metrics']['branch_balance']:.2f}, "
          f"ret_rate={best['metrics']['return_rate']:.2f}")

    # Build consensus assignment (most common value per opcode)
    consensus_conds = {op: c['value'] for op, c in cond_consensus.items()}
    consensus_cmp = {op: c['value'] for op, c in cmp_consensus.items()}

    # Evaluate the consensus assignment
    print("\n" + "=" * 80)
    print("CONSENSUS ASSIGNMENT EVALUATION")
    print("=" * 80)
    consensus_metrics = evaluate(ilm, dlm, consensus_conds, consensus_cmp,
                                  entry=ENTRY_POINT, steps=steps)
    print(f"\nConsensus score: {consensus_metrics['score']:.1f}")
    print(f"Metrics: pcs={consensus_metrics['distinct_pcs']}, "
          f"max_pc=0x{consensus_metrics['max_pc']:06x}, "
          f"sp={consensus_metrics['final_sp']}, "
          f"balance={consensus_metrics['branch_balance']:.2f}, "
          f"ret_rate={consensus_metrics['return_rate']:.2f}")

    print("\nConsensus conditions:")
    for op in sorted(consensus_conds.keys()):
        agree = cond_consensus[op]['agreement']
        conf = "HIGH" if agree >= 0.75 else "MED" if agree >= 0.5 else "LOW"
        print(f"  0x{op:02x}: {consensus_conds[op]:<4} (agreement={agree:.0%}, conf={conf})")

    print("\nConsensus compare semantics:")
    for op in sorted(consensus_cmp.keys()):
        agree = cmp_consensus[op]['agreement']
        conf = "HIGH" if agree >= 0.75 else "MED" if agree >= 0.5 else "LOW"
        print(f"  0x{op:02x}: {consensus_cmp[op]:<4} (agreement={agree:.0%}, conf={conf})")

    # --- Save results ---
    out_path = "/home/brutus/dev/linux-phone/novatek-analysis/out/r13_joint_solver_results.json"
    save_data = {
        'starting_points': all_results,
        'cond_consensus': {hex(k): v for k, v in cond_consensus.items()},
        'cmp_consensus': {hex(k): v for k, v in cmp_consensus.items()},
        'consensus_conditions': {hex(k): v for k, v in consensus_conds.items()},
        'consensus_cmp_semantics': {hex(k): v for k, v in consensus_cmp.items()},
        'consensus_metrics': consensus_metrics,
        'best_overall': {
            'name': best_name,
            'score': best['score'],
            'conditions': best['best_conditions'],
            'cmp_semantics': best['best_cmp_semantics'],
            'metrics': best['metrics'],
        },
        'config': {
            'steps': steps,
            'max_iter': max_iter,
            'joint_moves': joint_moves,
            'entry_point': hex(ENTRY_POINT),
        },
    }
    with open(out_path, 'w') as f:
        json.dump(save_data, f, indent=2, default=str)
    print(f"\nResults saved to: {out_path}")


if __name__ == '__main__':
    main()
