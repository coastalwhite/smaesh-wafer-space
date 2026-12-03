// SPDX-FileCopyrightText: © 2025 Project Template Contributors
// SPDX-License-Identifier: Apache-2.0

// A thin wrapper around chip_top, for the cocotb testbench only. Since a cocotb
// testbench cannot write to individual bits in a vector.

`default_nettype none

`include "slot_defines.svh"

module chip_top_wrapper (
    input  wire       clk,
    input  wire       rst_n,

    input  wire [7:0] data_in,
    input  wire       strobe,

    output wire [7:0] data_out,
    output wire       done,
    output wire       trigger,

    // SPI, and the strap that selects it over the parallel bus.
    input  wire       ifselect_strap,
    input  wire       spi_sck,
    input  wire       spi_cs_n,
    input  wire       spi_mosi,
    output wire       spi_miso

`ifdef USE_POWER_PINS
    ,
    inout  wire VDD,
    inout  wire VSS,
    inout  wire DVDD,
    inout  wire DVSS
`endif
);
    localparam DONE_PAD     = 0;
    localparam TRIGGER_PAD  = 1;
    localparam DATA_IN_LSB  = 2;
    localparam DATA_OUT_LSB = 10;
    localparam STROBE_PAD   = 18;
    localparam SPI_SCK_PAD  = 19;
    localparam SPI_MISO_PAD = 20;

    localparam SPI_MOSI_PAD    = 0;
    localparam SPI_CS_PAD      = 1;
    localparam IFSELECT_STRAP_PAD = 2;

    wire [`NUM_INPUT_PADS-1:0]  input_PAD;
    wire [`NUM_BIDIR_PADS-1:0]  bidir_PAD;
    wire [`NUM_ANALOG_PADS-1:0] analog_PAD;

    // MOSI, CS and the strap are the only input-only pads anything reads.
    assign input_PAD = {
        {(`NUM_INPUT_PADS - 3){1'b0}},
        ifselect_strap,
        spi_cs_n,
        spi_mosi
    };

    // Drive only the bits chip_core configures as inputs. Every other bit of
    // bidir_PAD is driven by its pad cell, so each bit still has one driver.
    // The pads the inactive interface does not use have their input buffers
    // off, so driving both interfaces' inputs at once is harmless.
    assign bidir_PAD[DATA_IN_LSB +: 8] = data_in;
    assign bidir_PAD[STROBE_PAD]       = strobe;
    assign bidir_PAD[SPI_SCK_PAD]      = spi_sck;

    assign data_out = bidir_PAD[DATA_OUT_LSB +: 8];
    assign done     = bidir_PAD[DONE_PAD];
    assign trigger  = bidir_PAD[TRIGGER_PAD];
    assign spi_miso = bidir_PAD[SPI_MISO_PAD];

    chip_top chip (
`ifdef USE_POWER_PINS
        .VDD        (VDD),
        .VSS        (VSS),
`ifndef GL
        .DVDD       (DVDD),
        .DVSS       (DVSS),
`endif
`endif
        .clk_PAD    (clk),
        .rst_n_PAD  (rst_n),
        .input_PAD  (input_PAD),
        .bidir_PAD  (bidir_PAD),
        .analog_PAD (analog_PAD)
    );
endmodule

`default_nettype wire
