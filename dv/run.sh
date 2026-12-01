#!/usr/bin/env bash
#     FINAL_DIR=./final dv/run.sh -D ONLY_AES128
set -euo pipefail

: "${FINAL_DIR:?set FINAL_DIR to a LibreLane --save-views-to directory (e.g. ./final)}"

CORNER="${CORNER:-max_ff_n40C_5v50}"
PDK_ROOT="${PDK_ROOT:?set PDK_ROOT to the PDK root (make clone-pdk)}"
PDK="${PDK:-gf180mcuD}"
SCL="${SCL:-gf180mcu_fd_sc_mcu7t5v0}"
PAD="${PAD:-gf180mcu_fd_io}"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TB="${TB:-$here/tb_post_impl.v}"
IP_DIR="${IP_DIR:-$(dirname "$here")/ip}"
LOG="${LOG:-$here/sim.log}"

nl="$FINAL_DIR/nl/chip_top.nl.v"
sdf="$FINAL_DIR/sdf/$CORNER/chip_top__$CORNER.sdf"
scl_v="$PDK_ROOT/$PDK/libs.ref/$SCL/verilog"
pad_v="$PDK_ROOT/$PDK/libs.ref/$PAD/verilog"

if [ ! -f "$nl" ]; then
    echo "No netlist at $nl." >&2
    echo "Implement the chip first (make librelane), or set FINAL_DIR to a saved run." >&2
    exit 1
fi
if [ ! -f "$sdf" ]; then
    echo "No SDF at $sdf." >&2
    echo "Available corners: $(ls "$FINAL_DIR/sdf" 2>/dev/null | tr '\n' ' ')" >&2
    exit 1
fi
if [ ! -d "$scl_v" ]; then
    echo "No cell models at $scl_v. Run: make clone-pdk" >&2
    exit 1
fi

# Everything the netlist instantiates. Source order is irrelevant to Vogls.
sources=("$TB" "$nl" "$scl_v/$SCL.v" "$pad_v/$PAD.v")
# gf180mcu_as_sc_mcu7t3v3 ships no separate UDP primitives, as in cocotb/chip_top_tb.py.
[ -f "$scl_v/primitives.v" ] && sources+=("$scl_v/primitives.v")
# The wafer.space marker and ID macros.
sources+=("$IP_DIR"/gf180mcu_ws_ip__*/vh/*.v)

echo "--- final-dir $FINAL_DIR"
echo "--- corner    $CORNER"
echo "--- pdk       $PDK_ROOT ($PDK, $SCL, $PAD)"

mkdir -p "$(dirname "$LOG")"
set -o pipefail
vogls \
    --top-level-module tb \
    --sdf "tb.dut=$sdf"   \
    --opt-rounds=2        \
    "$@"                  \
    "${sources[@]}"       \
    2>&1 | tee "$LOG"

if ! grep -qx 'ALL TESTS PASSED' "$LOG"; then
    echo "post-implementation simulation did not report ALL TESTS PASSED" >&2
    exit 1
fi
