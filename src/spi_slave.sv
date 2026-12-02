// SPDX-FileCopyrightText: © 2025 Project Template Contributors
// SPDX-License-Identifier: Apache-2.0

`default_nettype none

module spi_slave (
    input  wire clk,
    input  wire rst_n,

    input  wire sck_pad,
    input  wire cs_n_pad,
    input  wire mosi_pad, // Master-out Slave-in
    output wire miso,     // Master-in Slave-out
    output wire miso_oe,

    output wire [7:0] ByteOut,
    output wire       Strobe,
    output wire       Abort,

    // From the driver.
    input  wire [7:0] DriverData,
    input  wire       Done,
    input  wire [3:0] State
);
    // ------------------------------------------------------------------
    // Synchronizers
    // ------------------------------------------------------------------
    reg [2:0] sck_q;
    reg [2:0] cs_q;
    reg [1:0] mosi_q;

    always @(posedge clk) begin
        if (!rst_n) begin
            sck_q  <= 3'b000;
            cs_q   <= 3'b111;
            mosi_q <= 2'b00;
        end else begin
            sck_q  <= {sck_q[1:0], sck_pad};
            cs_q   <= {cs_q[1:0], cs_n_pad};
            mosi_q <= {mosi_q[0], mosi_pad};
        end
    end

    wire sck_rise  = sck_q[1] & ~sck_q[2];
    wire cs_active = ~cs_q[1];
    wire cs_deassert = cs_q[1] & ~cs_q[2];

    // ------------------------------------------------------------------
    // Byte assembly
    // ------------------------------------------------------------------
    reg [2:0] bit_cnt;      // bits received so far in the current byte
    reg [6:0] shift_in;     // the first seven; the eighth comes off mosi_q
    reg [7:0] byte_r;
    reg       strobe_r;

    // Whether a whole byte has completed in this window yet, and if so what
    // kind of window its bit 0 said this is.
    reg first_byte_done;
    reg write_window;

    wire [7:0] completed = {shift_in, mosi_q[1]};
    wire       byte_done = sck_rise & (bit_cnt == 3'd7);

    always @(posedge clk) begin
        if (!rst_n) begin
            bit_cnt         <= 3'd0;
            shift_in        <= 7'b0;
            byte_r          <= 8'b0;
            strobe_r        <= 1'b0;
            first_byte_done <= 1'b0;
            write_window    <= 1'b0;
        end else begin
            strobe_r <= 1'b0;

            if (!cs_active) begin
                // Between windows. Nothing is half-received, and the next
                // window starts over deciding what kind it is.
                bit_cnt         <= 3'd0;
                first_byte_done <= 1'b0;
                write_window    <= 1'b0;
            end else if (sck_rise) begin
                shift_in <= completed[6:0];
                bit_cnt  <= bit_cnt + 3'd1;

                if (byte_done) begin
                    byte_r <= completed;

                    if (!first_byte_done) begin
                        first_byte_done <= 1'b1;
                        write_window    <= completed[0];
                        // A header passes through; a status read does not.
                        strobe_r        <= completed[0];
                    end else begin
                        strobe_r <= 1'b1;
                    end
                end
            end
        end
    end

    assign ByteOut = write_window ? byte_r : 8'b0;
    assign Strobe  = strobe_r;
    assign Abort   = cs_deassert;

    // ------------------------------------------------------------------
    // Master-In Slave-Out
    // ------------------------------------------------------------------
    wire [7:0] status_byte = {Done, 3'b0, State};
    wire [7:0] miso_byte = (first_byte_done & ~write_window)
                         ? DriverData
                         : status_byte;

    assign miso = miso_byte[3'd7 - bit_cnt];

    // Tri-state between windows, as a slave sharing the bus must.
    assign miso_oe = cs_active;
endmodule

`default_nettype wire
