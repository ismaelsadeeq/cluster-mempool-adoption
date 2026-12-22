#!/usr/bin/env bash
# Differential + mutation check of block_lin's L_v30 / L_v31 against the real v30.0 / v31.0
# BlockAssembler (harness/v30_order, harness/v31_order built from v30-src / v31-src), and L_v31
# against the real v32.1 BlockAssembler (harness/v32_order from v32-src).
# Needs the live node's RPC only for the real-block cases.
set -euo pipefail
cd "$(dirname "$0")/.."
heights=$(python3 -c "print(','.join(str(943130 + i*1890) for i in range(20)))")
python3 -I harness/gen_cases.py --out harness/cases.json --random 400 --seed 1 --blocks "$heights"
python3 -I harness/run_diff.py --model v30 --cases harness/cases.json --mutants harness/mutants
python3 -I harness/run_diff.py --model v31 --cases harness/cases.json --mutants harness/mutants
python3 -I harness/run_diff.py --model v31 --cases harness/cases.json --reference harness/v32_order --mutants harness/mutants
