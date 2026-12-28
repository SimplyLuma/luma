<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Novatek NT36672C Touch MCU Research

Clean-room analysis of the Novatek NT36672C touch controller firmware
running on the Realme 6 Pro (SM7125, reatoll).

## Contents

- `joint_hillclimb_solver_r1{3,4,5}.py` — Joint solver scripts for firmware
  analysis
- `r14_efficient_solver.py` — Efficient solver variant
- `novatek-*.md` — Analysis reports for each solver round
- `r15_*.json` — Solver result data

## Limitations

Firmware coverage is approximately **35.4%**. Large regions of the Novatek
NT36672C MCU firmware remain unanalyzed. The solver scripts in this
directory are research tools, not production code.
