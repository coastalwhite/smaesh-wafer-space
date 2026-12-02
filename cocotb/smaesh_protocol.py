# SPDX-FileCopyrightText: © 2025 Project Template Contributors
# SPDX-License-Identifier: Apache-2.0
"""The byte-wide protocol spoken by the SMAesH driver.

The driver moves one byte per clock on DataIn/DataOut and is strobe-paced in
both directions: it accepts a byte, or advances to the next result byte, only
on cycles where Strobe is high. A host therefore never has to stay
cycle-aligned with the chip for a whole frame -- it can stall anywhere by
dropping Strobe -- which is the main thing this protocol buys over the
bit-serial one it replaces.

A run is one header byte and then three fields:

    1 byte                  header (below)
    128*d bits              Din    -- the shared plaintext
    d*keysize bits          Key    -- the shared key
    80 bits                 Seed   -- PRNG seed

after which the driver raises Done and holds it for the whole readout, over
which it presents 128*d bits of shared result a byte at a time. Every field
is a whole number of bytes. Within a byte, and within a field, everything is
most-significant first.

The header byte is

    bit 0       must be 1; a strobed byte with it clear is rejected and the
                driver stays idle, so a stale or floating bus cannot start a
                run. It is what the bit-serial protocol's wake bit became.
    bit 1       ImplSelect (M2 / M3)
    bits 3:2    ModeSelect (SBox / AES128 / AES192 / AES256)
    bit 4       ModeDecrypt
    bits 7:5    unused, send 0

so the whole configuration is selected in the frame's first cycle rather than
over four of them. `header_byte` is the single definition of that layout.

ModeSelect.SBOX is a shorter frame over one byte instead of a block:

    1 byte                  header
    8*d bits                Din    -- the shared input byte
    18*d*(d-1) bits         Rnd    -- gadget randomness, in the Key field
                                      (36 bits at d=2, 108 at d=3)

and 8*d bits of shared result. There is no Seed field: the S-box path has no
PRNG, the host supplies its randomness directly, so the driver leaves the
receive path as soon as the Rnd field is in. It evaluates a single masked
S-box through the driver's own gen_sbox pair rather than through either
smaesh_hpc, and ModeDecrypt picks the inverse S-box.

Rnd is the one field that is not a whole number of bytes -- 36 and 108 bits
are both four short -- so it travels in 5 and 14 bytes with four zero bits
padding the *head* of the field, i.e. the top nibble of its first byte. That
is not a free choice. The driver's receive registers are plain left shifts, so
the last byte in lands in the register's low bits and head padding leaves the
randomness exactly where the gadgets' rnd_bus*w slices already read it, in
Key[35:0] / Key[107:0]; padding the tail would move every slice. `send_bytes`
gets this right for any field width without a special case, because sending a
value big-endian in ceil(nbits/8) bytes *is* head-padding it.

`d` is the number of shares, selected by the ImplSelect bit: the driver
instantiates one smaesh_hpc at d=2 and one at d=3, and the bit picks which
one the run goes through. It also sets every field width above, so the whole
frame length depends on it -- see `nshares` throughout this module. The
longest frame, AES-256 at d=3, is 155 bytes in and 48 out.

Sharing follows SMAesH's "stridded" convention: share i occupies the i'th
128-bit slice, each share little-endian. An unmasked value is therefore sent
as itself with the remaining d-1 shares zero, and the result is recombined by
XORing all d slices together.

The protocol does not care where the signals are probed, so `SmaeshLink`
takes callables rather than signal handles: smaesh_driver_tb drives the
driver's own ports, and chip_top_tb drives the same exchange through the
chip's pads.
"""

import re
from pathlib import Path

from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge

REPO_PATH = Path(__file__).resolve().parent.parent

# Width of the unshared AES state, in bits. The shared bus is this times the
# number of shares.
STATE_BITS = 128

# Share counts the driver implements, i.e. the legal values of `nshares`.
NSHARES = (2, 3)

# Any value; the core only needs the PRNG seeded before it will accept a key.
SEED = 0xDEADBEEFDEADBEEF


class Implementation:
    """The ImplSelect bit: which smaesh_hpc instance the run goes through."""

    M2 = 0b0
    M3 = 0b1


IMPL_FOR_NSHARES = {2: Implementation.M2, 3: Implementation.M3}


class ModeSelect:
    SBOX = 0b00
    AES128 = 0b01
    AES192 = 0b10
    AES256 = 0b11


class ModeDecrypt:
    ENCRYPT = 0b0
    DECRYPT = 0b1


MODE_FOR_KEYSIZE = {
    128: ModeSelect.AES128,
    192: ModeSelect.AES192,
    256: ModeSelect.AES256,
}


def header_byte(nshares, mode, decrypt=False) -> int:
    """The frame's first byte: the whole configuration in one cycle.

    Bit 0 is the "this is a real header" marker the driver checks; see the
    module docstring for the layout. This is the only place that layout is
    written down -- tb_post_impl.v mirrors it, and an SPI front-end feeding
    the same FSM sends the same byte.
    """
    assert nshares in NSHARES, f"nshares must be one of {NSHARES}, got {nshares}"
    assert 0 <= mode <= 3, f"mode must be a 2-bit ModeSelect, got {mode}"
    return (
        1
        | (IMPL_FOR_NSHARES[nshares] << 1)
        | (mode << 2)
        | ((ModeDecrypt.DECRYPT if decrypt else ModeDecrypt.ENCRYPT) << 4)
    )


def _gf_mul(a, b):
    """Multiply in GF(2^8) modulo the AES polynomial x^8+x^4+x^3+x+1."""
    out = 0
    for _ in range(8):
        if b & 1:
            out ^= a
        b >>= 1
        a <<= 1
        if a & 0x100:
            a ^= 0x11B
    return out


def _aes_sbox_table():
    """Build the AES S-box: inversion in GF(2^8) then the affine map.

    Derived instead of transcribed so there is nothing to typo, and
    spot-checked against three published entries below.
    """
    inverse = [0] * 256
    for a in range(1, 256):
        for b in range(1, 256):
            if _gf_mul(a, b) == 1:
                inverse[a] = b
                break

    def rotl(x, n):
        return ((x << n) | (x >> (8 - n))) & 0xFF

    table = []
    for a in range(256):
        x = inverse[a]
        table.append(x ^ rotl(x, 1) ^ rotl(x, 2) ^ rotl(x, 3) ^ rotl(x, 4) ^ 0x63)
    return table


SBOX = _aes_sbox_table()
INV_SBOX = [0] * 256
for _i, _v in enumerate(SBOX):
    INV_SBOX[_v] = _i

assert (SBOX[0x00], SBOX[0x01], SBOX[0x53]) == (0x63, 0x7C, 0xED), "S-box derivation"
assert sorted(SBOX) == list(range(256)), "S-box must be a permutation"


def sbox_rnd_bits(nshares):
    """Randomness one S-box consumes, 18*d*(d-1) -- 36 at d=2, 108 at d=3.

    The sum of gen_sbox's four rnd_bus widths; see the localparams in
    src/smaesh_driver.sv, which mirror canright_aes_sbox_dual.vh.
    """
    return 18 * nshares * (nshares - 1)


# Arbitrary non-zero randomness for the S-box mode. The result must not depend
# on it -- masking only changes how the value is represented -- so the tests
# use this by default and check a couple of other values give the same answer.
DEFAULT_SBOX_RND = 0x2D9F4E7B1C6A3058F7B2E49D5C1A8306


def default_sbox_rnd(nshares):
    return DEFAULT_SBOX_RND & ((1 << sbox_rnd_bits(nshares)) - 1)


def shared_bits(nshares, width=STATE_BITS):
    """Width of a `width`-bit value once shared `nshares` ways."""
    return width * nshares


def load_kat(filename, limit=None):
    """Parse NIST ECB vectors out of one of SMAesH's .rsp files.

    Returns (key, plaintext, ciphertext) byte strings, in file order. Only the
    [ENCRYPT] section is read -- the files repeat each vector under [DECRYPT]
    with plaintext and ciphertext swapped.
    """
    text = (REPO_PATH / "ip" / "SMAesH" / "func_tests" / "KAT" / filename).read_text()
    text = text.split("[DECRYPT]")[0]

    cases = [
        (bytes.fromhex(k), bytes.fromhex(p), bytes.fromhex(c))
        for k, p, c in re.findall(
            r"KEY = ([0-9A-Fa-f]+)\s*\n"
            r"PLAINTEXT = ([0-9A-Fa-f]+)\s*\n"
            r"CIPHERTEXT = ([0-9A-Fa-f]+)",
            text,
        )
    ]
    assert cases, f"no vectors parsed out of {filename}"
    return cases[:limit] if limit else cases


def share_unmasked(value_bytes, nshares):
    """Encode an unmasked value as a `nshares`-way sharing.

    The value goes in share 0 and the remaining shares are zero, which
    recombines to the value itself. The core re-randomises the sharing
    internally from the PRNG, so the output shares are never trivial even
    though the input ones are.
    """
    pad = bytes(len(value_bytes) * (nshares - 1))
    return int.from_bytes(value_bytes + pad, "little")


def recombine(shared: int, nshares, nbytes=16) -> int:
    """XOR the `nshares` slices of a stridded sharing back together."""
    mask = (1 << (8 * nbytes)) - 1
    out = 0
    for i in range(nshares):
        out ^= (shared >> (8 * nbytes * i)) & mask
    return out


def check(got, expected_bytes, what, key, data_in):
    expected = int.from_bytes(expected_bytes, "little")
    assert got == expected, (
        f"{what} mismatch\n"
        f"  key      {key.hex()}\n"
        f"  input    {data_in.hex()}\n"
        f"  expected {expected.to_bytes(16, 'little').hex()}\n"
        f"  got      {got.to_bytes(16, 'little').hex()}"
    )


class SmaeshLink:
    """One end of the driver's byte-wide link.

    `set_data_in(byte)` and `set_strobe(bit)` drive the receive side,
    `get_data_out()` and `get_done()` sample the transmit side; all four are
    supplied by the testbench so that the same exchange works against the
    driver's ports or against the chip's pads.
    """

    def __init__(self, clk, set_data_in, set_strobe, get_data_out, get_done):
        self.clk = clk
        self._set_data_in = set_data_in
        self._set_strobe = set_strobe
        self._get_data_out = get_data_out
        self._get_done = get_done

    def idle(self):
        """Park the bus: Strobe low, so nothing on DataIn is consumed."""
        self._set_strobe(0)
        self._set_data_in(0)

    async def begin_frame(self):
        """Called before a frame's first byte. The parallel bus has no framing
        to open; SpiLink opens its write window here."""

    async def end_frame(self):
        """Called after a frame's result has been read."""

    async def send_bytes(self, value: int, nbits: int, gap=0):
        """Shift `value` in on DataIn, most-significant byte first.

        The field travels in ceil(nbits/8) bytes with `value` right-aligned in
        them, which head-pads any field that is not a whole number of bytes --
        see the module docstring for why that is the only correct choice for
        the S-box randomness.

        Strobe stays high across a field, so contiguous fields move a byte per
        clock. `gap` inserts that many Strobe-low cycles after each byte, which
        is how the stall path gets exercised; the driver must hold its state
        and its counter across them.

        DataIn is written just after an edge and sampled on the next one, which
        is the edge this coroutine returns on.
        """
        for i in reversed(range((nbits + 7) // 8)):
            self._set_data_in((value >> (8 * i)) & 0xFF)
            self._set_strobe(1)
            await RisingEdge(self.clk)
            for _ in range(gap):
                self._set_strobe(0)
                await RisingEdge(self.clk)

    async def send_byte(self, value: int, gap=0):
        """One byte, for the header and for malformed-frame tests."""
        await self.send_bytes(value, 8, gap=gap)

    async def recv_result(self, nbits: int, timeout_cycles=20_000, gap=0) -> int:
        """Wait for Done, then clock out `nbits` of result a byte at a time.

        Done and DataOut are combinational on State, so they are sampled
        mid-cycle on the falling edge rather than racing the posedge that
        changes them.
        """
        for _ in range(timeout_cycles):
            await FallingEdge(self.clk)
            if self._get_done() == 1:
                break
        else:
            raise AssertionError(
                f"Done never rose within {timeout_cycles} cycles -- the driver "
                "never reached STATE_TX_START"
            )

        # Done rises in STATE_TX_START, which is a setup cycle that advances
        # whatever Strobe does; one more falling edge puts us in STATE_TX_SEND,
        # where Strobe is what moves to the next byte.
        await FallingEdge(self.clk)

        result = 0
        for _ in range((nbits + 7) // 8):
            result = (result << 8) | int(self._get_data_out())
            self._set_strobe(1)
            await RisingEdge(self.clk)
            self._set_strobe(0)
            for _ in range(gap):
                await RisingEdge(self.clk)
            await FallingEdge(self.clk)

        self._set_strobe(0)
        return result

    async def run_sbox(
        self, value: int, rnd=None, decrypt=False, nshares=2, gap=0, raw=False
    ) -> int:
        """Drive one standalone masked S-box evaluation and return the byte.

        `rnd` is the gadget randomness, which the host supplies rather than a
        PRNG; it defaults to `default_sbox_rnd(nshares)`. Passing 0 runs the
        gadgets with no randomness at all, which is useful as a known-answer
        check and useless as a masked implementation.
        """
        assert nshares in NSHARES, f"nshares must be one of {NSHARES}, got {nshares}"
        assert 0 <= value <= 0xFF, f"value must be a byte, got {value:#x}"

        byte_bits = shared_bits(nshares, 8)
        rnd_bits = sbox_rnd_bits(nshares)
        if rnd is None:
            rnd = default_sbox_rnd(nshares)
        assert 0 <= rnd < (1 << rnd_bits), (
            f"rnd must fit {rnd_bits} bits at d={nshares}, got {rnd:#x}"
        )

        await self.begin_frame()
        await self.send_byte(header_byte(nshares, ModeSelect.SBOX, decrypt), gap=gap)
        await self.send_bytes(
            share_unmasked(bytes([value]), nshares), byte_bits, gap=gap
        )
        # The Key field carries the randomness in this mode, and there is no
        # Seed field -- the driver starts computing as soon as this is in. This
        # is the field whose width is not a byte multiple; send_bytes pads it.
        await self.send_bytes(rnd, rnd_bits, gap=gap)

        self.idle()

        shares = await self.recv_result(byte_bits, gap=gap)
        # `raw` hands back the sharing instead of the value it recombines to.
        # The value cannot depend on the randomness -- that is what masking
        # means -- so the sharing is the only place a randomness bug shows.
        result = shares if raw else recombine(shares, nshares, nbytes=1)

        self.idle()
        await RisingEdge(self.clk)
        await RisingEdge(self.clk)
        await self.end_frame()

        return result

    async def run_block(self, key, plaintext, decrypt=False, nshares=2, gap=0) -> int:
        """Drive one full encryption/decryption and return the recombined result.

        `nshares` picks the implementation (2 -> M2, 3 -> M3) and so sets the
        width of the data, key and result fields.
        """
        assert nshares in NSHARES, f"nshares must be one of {NSHARES}, got {nshares}"

        keysize = len(key) * 8
        mode = MODE_FOR_KEYSIZE[keysize]
        din_bits = shared_bits(nshares)

        # The header both starts the frame and selects the configuration.
        await self.begin_frame()
        await self.send_byte(header_byte(nshares, mode, decrypt), gap=gap)
        await self.send_bytes(share_unmasked(plaintext, nshares), din_bits, gap=gap)
        await self.send_bytes(
            share_unmasked(key, nshares), shared_bits(nshares, keysize), gap=gap
        )
        await self.send_bytes(SEED, 80, gap=gap)

        # Idle the bus while the core reseeds, loads the key and runs.
        self.idle()

        result = recombine(await self.recv_result(din_bits, gap=gap), nshares)
        await self.end_frame()

        # recv_result returns mid-cycle on the last transmitted byte, and it is
        # the *next* rising edge that leaves STATE_TX_SEND. Strobing a header
        # before then would spend it in a state that ignores the bus, so settle
        # into STATE_DEFAULT idle before returning.
        self.idle()
        await RisingEdge(self.clk)
        await RisingEdge(self.clk)

        return result


class SpiLink(SmaeshLink):
    """The same exchange over the SPI front-end, in SPI mode 0, MSB first.

    Every SPI transfer is full duplex, so it always delivers a byte and a
    Strobe to the FSM -- and a Strobe during the readout consumes a result
    byte. A status poll is therefore indistinguishable from a readout unless
    the front-end is told which is meant, so a CS-low window is one or the
    other, keyed off the first byte's bit 0 (see spi_slave.sv):

      * a **write window** carries the request: the header, whose bit 0 is
        always set, and then every field byte.
      * a **read window** starts with a byte whose bit 0 is clear -- 0x00
        here. That byte returns the status and is not passed to the FSM, so
        polling disturbs nothing; each byte after it returns one result byte
        and advances the readout.

    so a frame is: one write window, then one-byte read windows until the
    status shows Done, then a read window of 1 + N bytes.

    CS must not go high until the last byte of a window has been consumed --
    the Strobe lands a few core clocks after the final SCK edge, and a CS rise
    while the FSM is still receiving aborts the frame on purpose. `settle`
    is that margin.
    """

    def __init__(
        self, clk, set_sck, set_cs_n, set_mosi, get_miso, half=4, settle=8
    ):
        # The parallel callables are unused; SPI drives the FSM through the
        # front-end rather than through DataIn/Strobe.
        super().__init__(clk, None, None, None, None)
        self._set_sck = set_sck
        self._set_cs_n = set_cs_n
        self._set_mosi = set_mosi
        self._get_miso = get_miso
        # Core clocks per SCK half-period. 4 means SCK = clk/8, inside the
        # front-end's SCK <= clk/4 ceiling.
        self.half = half
        self.settle = settle

    def idle(self):
        """Park SCK low. CS is the frame's business, not this method's."""
        self._set_sck(0)

    async def _open(self):
        self._set_sck(0)
        self._set_cs_n(0)
        await ClockCycles(self.clk, self.settle)

    async def _close(self):
        await ClockCycles(self.clk, self.settle)
        self._set_cs_n(1)
        await ClockCycles(self.clk, self.settle)

    async def _xfer(self, tx_byte: int) -> int:
        """One 8-bit full-duplex transfer. Returns what came back on MISO.

        Mode 0: MOSI is set up while SCK is low and the master samples MISO on
        the rising edge, so MISO is read just before SCK is driven high.
        """
        rx = 0
        for i in range(8):
            self._set_mosi((tx_byte >> (7 - i)) & 1)
            await ClockCycles(self.clk, self.half)
            rx = (rx << 1) | int(self._get_miso())
            self._set_sck(1)
            await ClockCycles(self.clk, self.half)
            self._set_sck(0)
        return rx

    async def begin_frame(self):
        await self._open()

    async def end_frame(self):
        # recv_result closed the read window it opened.
        pass

    async def send_bytes(self, value: int, nbits: int, gap=0):
        """`gap` has no meaning here: SCK already paces every byte."""
        for i in reversed(range((nbits + 7) // 8)):
            await self._xfer((value >> (8 * i)) & 0xFF)

    async def send_byte(self, value: int, gap=0):
        await self._xfer(value)

    async def recv_result(self, nbits: int, timeout_cycles=20_000, gap=0) -> int:
        # Close the write window the frame opened, then poll.
        await self._close()

        per_poll = 16 * self.half + 3 * self.settle
        for _ in range(timeout_cycles // per_poll + 1):
            await self._open()
            status = await self._xfer(0x00)
            await self._close()
            if status & 0x80:
                break
        else:
            raise AssertionError(
                f"Done never set in the SPI status byte within "
                f"{timeout_cycles} cycles (last status {status:#04x}, "
                f"State={status & 0xF:#x})"
            )

        await self._open()
        await self._xfer(0x00)  # byte 0 of a read window is the status

        result = 0
        for _ in range((nbits + 7) // 8):
            result = (result << 8) | await self._xfer(0x00)

        await self._close()
        return result
