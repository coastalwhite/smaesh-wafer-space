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

    // Interface select (changes only on reset)
    // - Parallel (0)
    // - SPI      (1)
    localparam IFSELECT_STRAP_PAD = 2;  // index into input_*
    localparam IFSELECT_SPARE_PAD = 3;  // index into input_*
    logic ifselect;

    localparam SPI_SCK_PAD   = 19;  // index into bidir_*
    localparam SPI_MISO_PAD  = 20;  // index into bidir_*

    localparam SPI_MOSI_PAD    = 0;  // index into input_*
    localparam SPI_CS_PAD      = 1;  // index into input_*

    localparam [NUM_BIDIR_PADS-1:0] DONE_MASK     = 1 << DONE_PAD;
    localparam [NUM_BIDIR_PADS-1:0] TRIGGER_MASK  = 1 << TRIGGER_PAD;
    localparam [NUM_BIDIR_PADS-1:0] STROBE_MASK   = 1 << STROBE_PAD;
    localparam [NUM_BIDIR_PADS-1:0] SPI_SCK_MASK  = 1 << SPI_SCK_PAD;
    localparam [NUM_BIDIR_PADS-1:0] SPI_MISO_MASK = 1 << SPI_MISO_PAD;
    localparam [NUM_BIDIR_PADS-1:0] DATA_IN_MASK  = ((1 << DATA_WIDTH) - 1) << DATA_IN_LSB;
    localparam [NUM_BIDIR_PADS-1:0] DATA_OUT_MASK = ((1 << DATA_WIDTH) - 1) << DATA_OUT_LSB;

    localparam [NUM_INPUT_PADS-1:0] SPI_CS_MASK      = 1 << SPI_CS_PAD;
    localparam [NUM_INPUT_PADS-1:0] IFSELECT_STRAP_MASK = 1 << IFSELECT_STRAP_PAD;

    // Making the reset buffered instead of directly wiring it from the port,
    // greatly reduces the amount of buffering needed.
    logic [1:0] rst_n_sync;
    always_ff @(posedge clk) begin
        rst_n_sync <= {rst_n_sync[0], rst_n};
    end
    wire rst_n_q = rst_n_sync[1];

    always_ff @(posedge clk) begin
        if (!rst_n_q) ifselect <= input_in[IFSELECT_STRAP_PAD];
    end

    // See here for usage: https://gf180mcu-pdk.readthedocs.io/en/latest/IPs/IO/gf180mcu_fd_io/digital.html

    // Declared ahead of the pad configuration below, which reads
    // spi_miso_oe; `default_nettype none leaves no implicit nets to lean on.
    wire [DATA_WIDTH-1:0] spi_byte;
    wire spi_strobe, spi_abort, spi_miso, spi_miso_oe;

    wire [DATA_WIDTH-1:0] smaesh_data_out;
    wire [3:0] smaesh_state;
    wire smaesh_done;
    wire smaesh_trigger;

    assign input_pu = SPI_CS_MASK;       // CS idle high
    assign input_pd = IFSELECT_STRAP_MASK;  // unstrapped means the parallel bus

    // Only the pads the selected interface uses are driven or sensed.
    // Everything else is left high-impedance with its input buffer off, which
    // is the lowest-load state and avoids a couple of dozen output drivers
    // held static across the ring.
    wire [NUM_BIDIR_PADS-1:0] data_out_oe =
        ifselect ? {NUM_BIDIR_PADS{1'b0}} : DATA_OUT_MASK;
    wire [NUM_BIDIR_PADS-1:0] miso_oe =
        (ifselect & spi_miso_oe) ? SPI_MISO_MASK : {NUM_BIDIR_PADS{1'b0}};

    assign bidir_oe = DONE_MASK | TRIGGER_MASK | data_out_oe | miso_oe;
    assign bidir_ie = ifselect ? SPI_SCK_MASK : (DATA_IN_MASK | STROBE_MASK);
    assign bidir_cs = ifselect ? SPI_SCK_MASK : STROBE_MASK;
    assign bidir_pd = ifselect ? SPI_SCK_MASK : STROBE_MASK;
    assign bidir_pu = '0;

    // Slew is a property of the pad, not of the mode, so it does not depend on
    // the strap; a pad whose driver is off does not care either way.
    assign bidir_sl = DONE_MASK | DATA_OUT_MASK | SPI_MISO_MASK;

    logic _unused;
    assign _unused = &{
        input_in[NUM_INPUT_PADS-1:IFSELECT_SPARE_PAD],
        bidir_in[DONE_PAD],
        bidir_in[TRIGGER_PAD],
        bidir_in[DATA_OUT_LSB +: DATA_WIDTH],
        bidir_in[NUM_BIDIR_PADS-1:SPI_MISO_PAD]
    };

    // ------------------------------------------------------------------
    // SPI front-end
    // ------------------------------------------------------------------

    spi_slave spi (
        .clk        (clk),
        .rst_n      (rst_n_q),

        .sck_pad    (bidir_in[SPI_SCK_PAD]),
        .cs_n_pad   (input_in[SPI_CS_PAD]),
        .mosi_pad   (input_in[SPI_MOSI_PAD]),
        .miso       (spi_miso),
        .miso_oe    (spi_miso_oe),

        .ByteOut    (spi_byte),
        .Strobe     (spi_strobe),
        .Abort      (spi_abort),

        .DriverData (smaesh_data_out),
        .Done       (smaesh_done),
        .State      (smaesh_state)
    );

    // ------------------------------------------------------------------
    // SMAesH driver
    // ------------------------------------------------------------------

    wire [DATA_WIDTH-1:0] driver_data_in =
        ifselect ? spi_byte : bidir_in[DATA_IN_LSB +: DATA_WIDTH];
    wire driver_strobe = ifselect ? spi_strobe : bidir_in[STROBE_PAD];
    wire driver_abort = ifselect ? spi_abort : 1'b0;

    smaesh_driver driver (
        .clk      (clk),
        .rst_n    (rst_n_q),

        .DataIn   (driver_data_in),
        .Strobe   (driver_strobe),
        .Abort    (driver_abort),

        .DataOut  (smaesh_data_out),
        .Done     (smaesh_done),
        .StateDbg (smaesh_state),

        .Trigger  (smaesh_trigger)
    );

    assign bidir_out[DONE_PAD]                   = smaesh_done;
    assign bidir_out[TRIGGER_PAD]                = smaesh_trigger;
    assign bidir_out[DATA_IN_LSB  +: DATA_WIDTH] = '0;
    assign bidir_out[DATA_OUT_LSB +: DATA_WIDTH] = smaesh_data_out;
    assign bidir_out[STROBE_PAD]                 = 1'b0;
    assign bidir_out[SPI_SCK_PAD]                = 1'b0;
    assign bidir_out[SPI_MISO_PAD]               = spi_miso;
    assign bidir_out[NUM_BIDIR_PADS-1:SPI_MISO_PAD+1] = '0;

endmodule

`default_nettype wire
