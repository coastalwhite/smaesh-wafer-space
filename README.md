# SMAesH for WaferSpace

> Templated on [WaferSpace gf180mcu Project Template][Template] (latest changes from 48bdcd3523d717058729a10a1b3212d2a7d5a1bb).

This is an implementation of [SMAesH], the masked AES block cipher IP, for
a wafer.space multi-project wafer run. The goal is for this chip to be used for
side-channel analysis and fault-injection experiments. Furthermore, since the
PDK is fully open, it is possible to compare the RTL, gate-level, full-timing
gate-level, FPGA and ASIC implementations.

Most of this repository is just a wrapper around the existing SMAesH source
code, including:
- A top-level that receives, feeds and sends data to and from SMAesH
- A trigger signal to simplify trace collection
- End-to-end testing of the RTL and the gate-level
- Synthesis configuration and instructions
- A [table][Pinout Table] of the final pinout

## Building

Dependencies are managed using Nix. You can use the instructions in
<https://librelane.readthedocs.io/en/latest/installation/nix_installation/index.html>
to set up your environment. To activate a shell with all the dependencies,
simply run `nix-shell`. This might take some time on the first invocation. All
the following commands assume you are in this shell.

When setting up, you should clone the SMAesH source code in its submodule, run
`git submodule update --init --recursive`.

To clone the latest PDK version via
[Ciel](https://github.com/fossi-foundation/ciel), run `make clone-pdk`.

To compile the SMAesH source code run `nix build .#smaesh-hdl`.

To implement the full chip design including signoff, run `make librelane`.
This will take a while (~2 hours) and place all final artifacts in a `final/`
directory.

RTL testing is done by `make sim` and post-implementation testing is `make dv`.

## Masking Security Formal Verification

The [SMAesH] IP comes with formal verification of its masking security. To
make sure that the verified properties are maintained throughout synthesis,
placement and routing we have integrated a flow that takes a gf180mcu netlist
and safely converts it into a format understood by formal verification tools
such as [SILVER](https://github.com/Chair-for-Security-Engineering/SILVER),
[VERICA](https://github.com/Chair-for-Security-Engineering/VERICA) and
[MATCHI](https://github.com/cassiersg/matchi).

Go to the `mask_formal_verif` folder and run `make quick` for a quick SILVER
check of the 2-share 2-bit multiplication gadgets as well as a MATCHI compositional
security check of both SMAesH cores (~20 minutes). To check all gadgets in the
netlist, run `make all`. This may take many hours.

[Template]: https://github.com/wafer-space/gf180mcu-project-template
[SMAesH]: https://github.com/simple-crypto/SMAesH
[Pinout Table]: ./docs/Pins.md
