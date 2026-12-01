// SPDX-FileCopyrightText: © 2025 XXX Authors
// SPDX-License-Identifier: Apache-2.0

`default_nettype none

module chip_core #(
    parameter NUM_INPUT_PADS,
    parameter NUM_BIDIR_PADS,
    parameter NUM_ANALOG_PADS
    )(
    `ifdef USE_POWER_PINS
    inout  wire VDD,
    inout  wire VSS,
    `endif
    
    input  wire clk,       // clock
    input  wire rst_n,     // reset (active low)

    input  wire [NUM_INPUT_PADS-1:0] input_in,   // Input value
    output wire [NUM_INPUT_PADS-1:0] input_pu,   // Pull-up
    output wire [NUM_INPUT_PADS-1:0] input_pd,   // Pull-down

    input  wire [NUM_BIDIR_PADS-1:0] bidir_in,   // Input value
    output wire [NUM_BIDIR_PADS-1:0] bidir_out,  // Output value
    output wire [NUM_BIDIR_PADS-1:0] bidir_oe,   // Output enable
    output wire [NUM_BIDIR_PADS-1:0] bidir_cs,   // Input type (0=CMOS Buffer, 1=Schmitt Trigger)
    output wire [NUM_BIDIR_PADS-1:0] bidir_sl,   // Slew rate (0=fast, 1=slow)
    output wire [NUM_BIDIR_PADS-1:0] bidir_ie,   // Input enable
    output wire [NUM_BIDIR_PADS-1:0] bidir_pu,   // Pull-up
    output wire [NUM_BIDIR_PADS-1:0] bidir_pd,   // Pull-down

    inout  wire [NUM_ANALOG_PADS-1:0] analog  // Analog
);

    // ------------------------------------------------------------------
    // Pad assignment
    // ------------------------------------------------------------------
    // The SMAesH driver speaks a byte-wide, strobe-paced protocol and raises
    // Trigger for the cycles in which the masked core computes, which is what
    // a side-channel setup arms the scope on.
    localparam DATA_WIDTH = 8;

    // Index into bidir_*.
    localparam DONE_PAD     = 0;
    localparam TRIGGER_PAD  = 1;
    localparam DATA_IN_LSB  = 2;   // .. DATA_IN_LSB  + DATA_WIDTH - 1
    localparam DATA_OUT_LSB = 10;  // .. DATA_OUT_LSB + DATA_WIDTH - 1
    localparam STROBE_PAD   = 18;

    // Reserved for the SPI front-end, which is not wired up yet: SCK and MISO
    // here, MOSI/CS/strap on the input-only pads. Until then they are left in
    // the same high-impedance, input-disabled state as every other spare pad.
    localparam SPI_SCK_PAD  = 19;  // index into bidir_*
    localparam SPI_MISO_PAD = 20;  // index into bidir_*

    localparam [NUM_BIDIR_PADS-1:0] DONE_MASK     = 1 << DONE_PAD;
    localparam [NUM_BIDIR_PADS-1:0] TRIGGER_MASK  = 1 << TRIGGER_PAD;
    localparam [NUM_BIDIR_PADS-1:0] STROBE_MASK   = 1 << STROBE_PAD;
    localparam [NUM_BIDIR_PADS-1:0] DATA_IN_MASK  = ((1 << DATA_WIDTH) - 1) << DATA_IN_LSB;
    localparam [NUM_BIDIR_PADS-1:0] DATA_OUT_MASK = ((1 << DATA_WIDTH) - 1) << DATA_OUT_LSB;

    // See here for usage: https://gf180mcu-pdk.readthedocs.io/en/latest/IPs/IO/gf180mcu_fd_io/digital.html

    // Nothing reads the input-only pads yet; the SPI front-end will.
    assign input_pu = '0;
    assign input_pd = '0;

    // Only the pads the interface uses are driven or sensed. Everything else
    // -- including the reserved SPI pads -- is left high-impedance with its
    // input buffer off, which is the lowest-load state and avoids 25-odd
    // output drivers held static across the ring.
    assign bidir_oe = DONE_MASK | TRIGGER_MASK | DATA_OUT_MASK;
    assign bidir_ie = DATA_IN_MASK | STROBE_MASK;
    assign bidir_cs = STROBE_MASK;
    assign bidir_sl = DONE_MASK | DATA_OUT_MASK;
    assign bidir_pu = '0;
    assign bidir_pd = STROBE_MASK;

    logic _unused;
    assign _unused = &{
        input_in,
        bidir_in[DONE_PAD],
        bidir_in[TRIGGER_PAD],
        bidir_in[DATA_OUT_LSB +: DATA_WIDTH],
        bidir_in[NUM_BIDIR_PADS-1:SPI_SCK_PAD]
    };

    // Making the reset buffered instead of directly wiring it from the port,
    // greatly reduces the amount of buffering needed.
    logic [1:0] rst_n_sync;
    always_ff @(posedge clk) begin
        rst_n_sync <= {rst_n_sync[0], rst_n};
    end
    wire rst_n_q = rst_n_sync[1];

    // ------------------------------------------------------------------
    // SMAesH driver
    // ------------------------------------------------------------------

    wire [DATA_WIDTH-1:0] smaesh_data_out;
    wire smaesh_done;
    wire smaesh_trigger;

    smaesh_driver driver (
        .clk     (clk),
        .rst_n   (rst_n_q),

        .DataIn  (bidir_in[DATA_IN_LSB +: DATA_WIDTH]),
        .Strobe  (bidir_in[STROBE_PAD]),

        .DataOut (smaesh_data_out),
        .Done    (smaesh_done),

        .Trigger (smaesh_trigger)
    );

    assign bidir_out[DONE_PAD]                   = smaesh_done;
    assign bidir_out[TRIGGER_PAD]                = smaesh_trigger;
    assign bidir_out[DATA_IN_LSB  +: DATA_WIDTH] = '0;
    assign bidir_out[DATA_OUT_LSB +: DATA_WIDTH] = smaesh_data_out;
    assign bidir_out[NUM_BIDIR_PADS-1:STROBE_PAD] = '0;

endmodule

`default_nettype wire
