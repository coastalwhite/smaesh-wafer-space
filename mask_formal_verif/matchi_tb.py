# SPDX-License-Identifier: Apache-2.0
"""Simulation run that produces the VCD MATCHI needs for the two SMAesH cores.

It simulates the converted chip_top netlist inside the project's
cocotb/chip_top_wrapper.v and talks to it over the parallel interface with the
protocol from the project's cocotb testbenches: one AES-128 block through the
d=2 core, then one through the d=3 core, each checked against the NIST
known-answer vector. Toplevel, wrapper and defines are taken from chip_top_tb.py,
as its gate-level run sets them (without power pins).

The VCD is written by a second simulation root (matchi_dump in the Makefile)
and only holds the ports of the two MSKaes_32bits_core instances, which is all
MATCHI reads: their clock, inputs and the valid_in/out_valid signals used as
matchi_active.

Run by the Makefile; the settings come from the environment:
  MATCHI_SOURCES  whitespace-separated Verilog sources (netlist and models)
  MATCHI_VCD      absolute path of the VCD to write
  MATCHI_BUILD    build directory for the simulator
  MATCHI_INCLUDES whitespace-separated include directories (the project's src/)
  the project's cocotb/ directory must be on PYTHONPATH
"""

import logging
import os
from pathlib import Path

import cocotb
from cocotb.triggers import RisingEdge

import chip_top_tb
from chip_top_tb import smaesh_link, start_up
from smaesh_protocol import check, load_kat

logger = logging.getLogger("matchi_tb")


@cocotb.test()
async def test_matchi_trace(dut):
    """One d=2 and one d=3 AES-128 encryption over the parallel interface."""
    await start_up(dut)
    await RisingEdge(dut.clk)

    key, plaintext, ciphertext = load_kat("ECBGFSbox128.rsp", limit=1)[0]
    link = smaesh_link(dut)
    for nshares in (2, 3):
        got = await link.run_block(key, plaintext, nshares=nshares)
        check(got, ciphertext, f"d={nshares} AES-128 through the pads", key, plaintext)
        logger.info("d=%d: %s -> %s", nshares, plaintext.hex(),
                    got.to_bytes(16, "little").hex())


def main():
    from cocotb_tools.runner import Icarus

    class IcarusVcd(Icarus):
        # The runner passes -none to vvp unless waves are on, and waves would
        # dump the whole chip as FST. Let matchi_dump's $dumpvars write VCD.
        def _test_command(self):
            return [["-vcd" if a == "-none" else a for a in cmd]
                    for cmd in super()._test_command()]

    tb = chip_top_tb
    sources = [Path(s) for s in os.environ["MATCHI_SOURCES"].split()]
    sources.append(tb.proj_path / "chip_top_wrapper.v")
    build = Path(os.environ["MATCHI_BUILD"])
    # as chip_top_runner() sets them for a gate-level run, minus power pins
    defines = {
        f"SLOT_{tb.slot.upper()}": True,
        f"PDK_{tb.pdk.replace('-', '_')}": True,
        f"SCL_{tb.scl}": True,
        f"PAD_{tb.pad}": True,
        "FUNCTIONAL": True,
        "GL": True,
    }
    runner = IcarusVcd()
    runner.build(
        sources=sources,
        hdl_toplevel=tb.hdl_toplevel,
        build_dir=build,
        always=True,
        # the project's src/ (slot_defines.svh for chip_top_wrapper.v), given
        # by the Makefile rather than derived from chip_top_tb's location
        includes=[Path(d) for d in os.environ["MATCHI_INCLUDES"].split()],
        # Second root module that only writes the VCD.
        build_args=["-s", "matchi_dump"],
        defines=defines,
    )
    results = runner.test(
        hdl_toplevel=tb.hdl_toplevel,
        test_module="matchi_tb",
        # VCD path as a plusarg: string defines are quoted differently by
        # different cocotb versions
        plusargs=[f"+matchi_vcd={os.environ['MATCHI_VCD']}"],
        build_dir=build,
        test_dir=build,
    )
    # get_runner().test() does not raise on a failing test: check the results.
    from cocotb_tools.check_results import get_results
    total, failed = get_results(results)
    if failed or not total:
        raise SystemExit(f"matchi_tb: {failed} of {total} test(s) failed")
    merge_scopes(os.environ["MATCHI_VCD"])


def merge_scopes(path):
    """Merge same-named sibling scopes in the VCD header, in place.

    icarus writes the whole scope path again for every $dumpvars argument
    (top > chip > aes_core_m2 > ..., then top > chip > aes_core_m3 > ...),
    and MATCHI only searches the first scope of a name.
    """
    with open(path) as f:
        lines = f.readlines()
    end = next(i for i, l in enumerate(lines) if l.startswith("$enddefinitions"))
    root = {"items": [], "scopes": {}}
    stack = [root]
    pre = []
    for l in lines[:end]:
        if l.startswith("$scope"):
            key = l.split()[1:3]
            key = (key[0], key[1])
            cur = stack[-1]
            if key not in cur["scopes"]:
                node = {"head": l, "items": [], "scopes": {}}
                cur["scopes"][key] = node
                cur["items"].append(node)
            stack.append(cur["scopes"][key])
        elif l.startswith("$upscope"):
            stack.pop()
        elif len(stack) == 1:
            pre.append(l)
        else:
            stack[-1]["items"].append(l)

    def emit(node, out):
        for it in node["items"]:
            if isinstance(it, dict):
                out.append(it["head"])
                emit(it, out)
                out.append("$upscope $end\n")
            else:
                out.append(it)

    out = list(pre)
    emit(root, out)
    with open(path, "w") as f:
        f.writelines(out + lines[end:])


if __name__ == "__main__":
    main()
