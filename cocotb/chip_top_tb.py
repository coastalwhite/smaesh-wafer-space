# SPDX-FileCopyrightText: © 2025 Project Template Contributors
# SPDX-License-Identifier: Apache-2.0

import os
import logging
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Timer, RisingEdge, ClockCycles
from cocotb_tools.runner import get_runner

from smaesh_protocol import SmaeshLink, SpiLink, check, header_byte, load_kat

proj_path = Path(__file__).resolve().parent
repo_path = proj_path.parent

sim = os.getenv("SIM", "icarus")
gl = os.getenv("GL", False)
pdk_root = os.getenv("PDK_ROOT", repo_path / "gf180mcu")
pdk = os.getenv("PDK", "gf180mcuD")
scl = os.getenv("SCL", "gf180mcu_fd_sc_mcu7t5v0")
pad = os.getenv("PAD", "gf180mcu_fd_io")
slot = os.getenv("SLOT", "1x1")

# Flattened SMAesH tree built by `nix build .#smaesh-hdl`; the `result`
# symlink is what that produces. Only needed for an RTL run -- a gate-level
# run reads the synthesised netlist instead.
smaesh_hdl = Path(os.getenv("SMAESH_HDL", repo_path / "result" / "hdl"))

# chip_top wrapped so the interface pads can be driven individually; see
# chip_top_wrapper.v for why the wrapper exists at all.
chip_top = "chip_top"
hdl_toplevel = "chip_top_wrapper"


async def set_defaults(dut, spi=False):
    dut.data_in.value = 0
    dut.strobe.value = 0
    # The strap is sampled while reset is asserted, so it has to be settled
    # before start_up releases rst_n. 0 selects the parallel bus.
    dut.ifselect_strap.value = 1 if spi else 0
    dut.spi_sck.value = 0
    dut.spi_cs_n.value = 1
    dut.spi_mosi.value = 0

async def enable_power(dut):
    dut.VDD.value = 1
    dut.VSS.value = 0
    dut.DVDD.value = 1
    dut.DVSS.value = 0

async def start_clock(clock, freq=50):
    """Start the clock @ freq MHz"""
    c = Clock(clock, 1 / freq * 1000, "ns")
    cocotb.start_soon(c.start())


async def reset(reset, active_low=True, time_ns=1000):
    """Reset dut"""
    cocotb.log.info("Reset asserted...")

    reset.value = not active_low
    await Timer(time_ns, "ns")
    reset.value = active_low

    cocotb.log.info("Reset deasserted.")


async def start_up(dut, spi=False):
    """Startup sequence"""
    await set_defaults(dut, spi=spi)
    if gl:
        await enable_power(dut)
    await start_clock(dut.clk)
    await reset(dut.rst_n)
    # chip_core passes rst_n through a two-flop synchronizer, so the logic
    # leaves reset two clocks after the pad does. Give it a little margin.
    await ClockCycles(dut.clk, 4)


def smaesh_link(dut):
    """A SmaeshLink onto the chip's pads, via the wrapper's broken-out ports."""

    def set_data_in(byte):
        dut.data_in.value = byte

    def set_strobe(bit):
        dut.strobe.value = bit

    def get_data_out():
        return int(dut.data_out.value)

    def get_done():
        return int(dut.done.value)

    return SmaeshLink(dut.clk, set_data_in, set_strobe, get_data_out, get_done)


def spi_link(dut):
    """A SpiLink onto the chip's SPI pads."""

    def set_sck(bit):
        dut.spi_sck.value = bit

    def set_cs_n(bit):
        dut.spi_cs_n.value = bit

    def set_mosi(bit):
        dut.spi_mosi.value = bit

    def get_miso():
        return int(dut.spi_miso.value)

    return SpiLink(dut.clk, set_sck, set_cs_n, set_mosi, get_miso)


@cocotb.test()
async def test_smaesh_aes128(dut):
    """One AES-128 vector driven through the pads.

    This is the chip-level wiring check: that the eight data-input pads and
    Strobe reach the driver, that the eight data-output pads and Done come
    back out, and that Trigger pulses. It is also the only test that proves
    chip_core's bidir_oe/bidir_ie masks are right -- smaesh_driver_tb drives
    the driver's ports directly and so never sees a pad configured the wrong
    way round. The functional coverage (every key size, decryption,
    back-to-back runs) lives in smaesh_driver_tb.
    """
    logger = logging.getLogger("chip_top_tb")

    await start_up(dut)
    await RisingEdge(dut.clk)

    key, plaintext, ciphertext = load_kat("ECBGFSbox128.rsp", limit=1)[0]

    # Watch Trigger for the duration: the driver raises it for the cycle in
    # which the masked core latches its input, and a side-channel setup has
    # nothing to arm the scope on if it never fires.
    trigger_seen = False

    async def watch_trigger():
        nonlocal trigger_seen
        while True:
            await RisingEdge(dut.clk)
            if int(dut.trigger.value) == 1:
                trigger_seen = True

    watcher = cocotb.start_soon(watch_trigger())

    got = await smaesh_link(dut).run_block(key, plaintext)
    watcher.cancel()

    check(got, ciphertext, "AES-128 ciphertext through the pads", key, plaintext)
    assert trigger_seen, "Trigger never pulsed"

    logger.info(
        "AES-128 through pads: %s -> %s",
        plaintext.hex(),
        got.to_bytes(16, "little").hex(),
    )


@cocotb.test()
async def test_spi_aes128(dut):
    """One AES-128 vector through the SPI front-end instead of the pads.

    The same vector as test_smaesh_aes128, and deliberately the same
    SmaeshLink.run_block above it: the whole point of Q12's front-end-only
    design is that the FSM cannot tell the interfaces apart, so if this passes
    and the parallel test passes, the shared path is proven once and does not
    need the full configuration matrix a second time.

    It also exercises the window protocol end to end -- a write window, status
    polling with one-byte read windows, and a 1+N-byte read window -- and the
    status byte's Done bit, which is the only thing telling the host when to
    stop polling.
    """
    logger = logging.getLogger("chip_top_tb")

    await start_up(dut, spi=True)
    await RisingEdge(dut.clk)

    key, plaintext, ciphertext = load_kat("ECBGFSbox128.rsp", limit=1)[0]

    trigger_seen = False

    async def watch_trigger():
        nonlocal trigger_seen
        while True:
            await RisingEdge(dut.clk)
            if int(dut.trigger.value) == 1:
                trigger_seen = True

    watcher = cocotb.start_soon(watch_trigger())

    got = await spi_link(dut).run_block(key, plaintext)
    watcher.cancel()

    check(got, ciphertext, "AES-128 ciphertext over SPI", key, plaintext)
    assert trigger_seen, "Trigger never pulsed during the SPI run"

    logger.info(
        "AES-128 over SPI: %s -> %s",
        plaintext.hex(),
        got.to_bytes(16, "little").hex(),
    )


@cocotb.test()
async def test_spi_abort_recovers(dut):
    """Deasserting CS part way through a write window abandons the frame.

    This is the thing the parallel interface has no equivalent of: a host that
    loses sync there needs rst_n, whereas an SPI host just drops CS. The proof
    is that a complete frame works immediately afterwards -- without the
    abort, the FSM would still be sitting in STATE_RX_DATA_IN waiting for the
    rest of the truncated frame, and the next header would be swallowed as
    plaintext.
    """
    await start_up(dut, spi=True)
    await RisingEdge(dut.clk)

    spi = spi_link(dut)

    # A valid header and a few plaintext bytes, then CS high mid-field.
    await spi._open()
    await spi._xfer(header_byte(2, 0b01))  # AES-128, d=2, encrypt
    for _ in range(5):
        await spi._xfer(0x5A)
    await spi._close()

    key, plaintext, ciphertext = load_kat("ECBGFSbox128.rsp", limit=1)[0]
    got = await spi.run_block(key, plaintext)
    check(got, ciphertext, "AES-128 over SPI after an aborted frame", key, plaintext)


def chip_top_runner():

    sources = []
    defines = {f"SLOT_{slot.upper()}": True}
    includes = [proj_path / "../src/"]

    # Set the LibreLane PDK/SCL/PAD defines
    defines[f"PDK_{pdk.replace('-','_')}"] = True
    defines[f"SCL_{scl}"] = True
    defines[f"PAD_{pad}"] = True

    if gl:
        # SCL models
        sources.append(Path(pdk_root) / pdk / "libs.ref" / scl / "verilog" / f"{scl}.v")
        if scl != "gf180mcu_as_sc_mcu7t3v3":
            sources.append(Path(pdk_root) / pdk / "libs.ref" / scl / "verilog" / "primitives.v")

        # We use the powered netlist
        sources.append(proj_path / f"../spi-final/final/pnl/{chip_top}.pnl.v")

        defines.update({"FUNCTIONAL": True, "USE_POWER_PINS": True, "GL": True})
    else:
        if not smaesh_hdl.is_dir():
            raise SystemExit(
                f"SMAesH HDL tree not found at {smaesh_hdl}.\n"
                "chip_core instantiates smaesh_driver, which needs it.\n"
                "Build it first:  nix build .#smaesh-hdl\n"
                "or point SMAESH_HDL at an existing tree."
            )

        sources.append(proj_path / "../src/chip_top.sv")
        sources.append(proj_path / "../src/chip_core.sv")

        # The SMAesH driver, its SPI front-end, and the masked core it wraps.
        sources.append(proj_path / "../src/smaesh_driver.sv")
        sources.append(proj_path / "../src/spi_slave.sv")
        sources += sorted(smaesh_hdl.glob("*.sv"))
        sources += sorted(smaesh_hdl.glob("*.v"))
        includes.append(proj_path / "../src")
        includes.append(smaesh_hdl)

    # The wrapper instantiates chip_top, which is either the RTL above or the
    # netlist read in GL mode.
    sources.append(proj_path / "chip_top_wrapper.v")

    sources += [
        # IO pad models
        Path(pdk_root) / pdk / f"libs.ref/{pad}/verilog/{pad}.v",

        # Custom IP
        proj_path / "../ip/gf180mcu_ws_ip__logo/vh/gf180mcu_ws_ip__logo.v",
        proj_path / "../ip/gf180mcu_ws_ip__marker/vh/gf180mcu_ws_ip__marker.v",
        proj_path / "../ip/gf180mcu_ws_ip__qrcode_id/vh/gf180mcu_ws_ip__qrcode_id.v",
        proj_path / "../ip/gf180mcu_ws_ip__shuttle_id/vh/gf180mcu_ws_ip__shuttle_id.v",
        proj_path / "../ip/gf180mcu_ws_ip__project_id/vh/gf180mcu_ws_ip__project_id.v",

    ]

    # Tracing is off by default: with the masked core in the design a full
    # dump runs to hundreds of MB. WAVES=1 turns it back on.
    waves = bool(os.getenv("WAVES"))

    build_args = []

    if sim == "icarus":
        # For debugging
        # build_args = ["-Winfloop", "-pfileline=1"]
        pass

    if sim == "verilator":
        build_args = ["--timing", "-Wno-fatal"]
        if waves:
            build_args += ["--trace-structs"]

    runner = get_runner(sim)
    runner.build(
        sources=sources,
        hdl_toplevel=hdl_toplevel,
        defines=defines,
        always=True,
        includes=includes,
        build_args=build_args,
        waves=waves,
    )

    plusargs = []

    runner.test(
        hdl_toplevel=hdl_toplevel,
        test_module="chip_top_tb",
        plusargs=plusargs,
        waves=waves,
    )


if __name__ == "__main__":
    chip_top_runner()
