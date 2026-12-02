`timescale 1ns/1ps

module tb;

    // ---------------------------------------------------------------- pads

    reg clk = 0, rst_n = 0;

    // Parallel interface.
    reg [7:0] data_in = 0;
    reg       strobe = 0;

    // SPI, and the strap that selects it. The strap is sampled while reset is
    // asserted, so do_reset takes which interface to come up in.
    reg sck = 0, cs_n = 1, mosi = 0, strap = 0;

    wire clk_PAD, rst_n_PAD;
    wire [3:0] analog_PAD, input_PAD;
    wire [45:0] bidir_PAD;

    assign clk_PAD = clk;
    assign rst_n_PAD = rst_n;

    // Pad map, mirroring the localparams in src/chip_core.sv. Only the bits
    // chip_core configures as inputs are driven here; the rest of bidir_PAD is
    // driven by its pad cells, so every bit still has exactly one driver. The
    // inactive interface's inputs have their buffers off, so driving both at
    // once is harmless.
    assign input_PAD = {1'b0, strap, cs_n, mosi};

    assign bidir_PAD[9:2] = data_in;
    assign bidir_PAD[18]  = strobe;
    assign bidir_PAD[19]  = sck;

    chip_top dut (
        .clk_PAD(clk_PAD),
        .rst_n_PAD(rst_n_PAD),
        .analog_PAD(analog_PAD),
        .bidir_PAD(bidir_PAD),
        .input_PAD(input_PAD)
    );

    wire        done     = bidir_PAD[0];
    wire        trigger  = bidir_PAD[1];
    wire [7:0]  data_out = bidir_PAD[17:10];
    wire        miso     = bidir_PAD[20];

    localparam integer CLK_PERIOD_NS = 50; // 20 MHz
    always #(CLK_PERIOD_NS / 2) clk = ~clk;

    // Counted rather than latched so a task can take a before/after snapshot
    // without assigning to a signal an always block also drives.
    integer trigger_count = 0;
    always @(posedge clk) if (trigger === 1'b1) trigger_count <= trigger_count + 1;

    // ----------------------------------------------------------- constants

    localparam [1:0] MODE_SBOX = 2'b00,
                     MODE_AES128 = 2'b01,
                     MODE_AES192 = 2'b10,
                     MODE_AES256 = 2'b11;

    // Cycles to wait for Done before giving up on a run. The longest frame
    // (AES-256 at d=3) answers in a few hundred.
    localparam integer TX_TIMEOUT = 20000;

    // SPI pacing: core clocks per SCK half-period, so SCK = clk/8, inside the
    // front-end's SCK <= clk/4 ceiling. SPI_SETTLE is the margin around a CS
    // edge -- a Strobe lands a few core clocks after the final SCK edge, and a
    // CS rise while the driver is still receiving aborts the frame on purpose.
    localparam integer SPI_HALF = 4;
    localparam integer SPI_SETTLE = 8;
    localparam integer SPI_MAX_POLLS = 400;

    // Vectors held per key size; see init_vectors below.
    localparam integer VEC_PER_KEYSIZE = 4;

`ifdef QUICK
    localparam integer NVEC = 1;
`else
    localparam integer NVEC = VEC_PER_KEYSIZE;
`endif

    // ------------------------------------------------- subset selection

`ifdef ONLY_SBOX
    localparam integer SEL_SBOX = 1;
`else
    localparam integer SEL_SBOX = 0;
`endif
`ifdef ONLY_AES128
    localparam integer SEL_AES128 = 1;
`else
    localparam integer SEL_AES128 = 0;
`endif
`ifdef ONLY_AES192
    localparam integer SEL_AES192 = 1;
`else
    localparam integer SEL_AES192 = 0;
`endif
`ifdef ONLY_AES256
    localparam integer SEL_AES256 = 1;
`else
    localparam integer SEL_AES256 = 0;
`endif
`ifdef ONLY_SWAP
    localparam integer SEL_SWAP = 1;
`else
    localparam integer SEL_SWAP = 0;
`endif
`ifdef ONLY_SPI
    localparam integer SEL_SPI = 1;
`else
    localparam integer SEL_SPI = 0;
`endif

    // With no ONLY_* define everything runs.
    localparam integer ANY_SEL = SEL_SBOX | SEL_AES128 | SEL_AES192 | SEL_AES256
                               | SEL_SWAP | SEL_SPI;
    localparam integer DO_SWAP = ANY_SEL ? SEL_SWAP : 1;
    localparam integer DO_SPI  = ANY_SEL ? SEL_SPI  : 1;

    function integer do_impl;
        input integer impl;
        begin
            if (!ANY_SEL) do_impl = 1;
            else case (impl)
                0: do_impl = SEL_SBOX;
                1: do_impl = SEL_AES128;
                2: do_impl = SEL_AES192;
                default: do_impl = SEL_AES256;
            endcase
        end
    endfunction

    // ------------------------------------------------------------- vectors

    // Key sizes are indexed by ModeSelect - 1, so slot i*VEC_PER_KEYSIZE
    // holds the vectors for AES-(128 + 64*i).
    reg [255:0] kat_key [0:3*VEC_PER_KEYSIZE-1];
    reg [127:0] kat_din [0:3*VEC_PER_KEYSIZE-1];
    reg [127:0] kat_res [0:3*VEC_PER_KEYSIZE-1];

    reg [7:0] sbox_in  [0:VEC_PER_KEYSIZE-1];
    reg [7:0] sbox_enc [0:VEC_PER_KEYSIZE-1];
    reg [7:0] sbox_dec [0:VEC_PER_KEYSIZE-1];

    // The no-reset swap test: eight runs that change implementation, share
    // count and direction every time.
    localparam integer NSWAP = 8;
    integer swap_impl [0:NSWAP-1];
    integer swap_d    [0:NSWAP-1];
    integer swap_dec  [0:NSWAP-1];

    // The SPI smoke set. SPI is a front-end that hands bytes to the same FSM
    // and cannot change its behaviour, so what needs proving is the front-end
    // -- byte assembly, the window protocol, the status byte -- not the crypto
    // again. One run per implementation covers every frame shape, and the
    // fifth follows the fourth with no reset in between.
    localparam integer NSPI = 5;
    integer spi_impl [0:NSPI-1];
    integer spi_d    [0:NSPI-1];
    integer spi_dec  [0:NSPI-1];
    // Chosen rather than derived: vectors 2 and 3 of each key size are the
    // ECBKeySbox ones, whose plaintext is zero, so a *decrypt* run on them
    // expects all-zeros and would pass even if the readout returned nothing.
    // With only five runs there is no room for one that cannot fail.
    integer spi_vec  [0:NSPI-1];

    task init_vectors;
        begin
            // NIST ECB known-answer vectors from ip/SMAesH/func_tests/KAT,
            // byte-reversed (byte 0 of the AES block in bits [7:0]).

            // ECBGFSbox128.rsp COUNT = 0
            kat_key[ 0] = 256'h0000000000000000000000000000000000000000000000000000000000000000;
            kat_din[ 0] = 128'he673f208fbc35dcdba27c63cec8144f3;
            kat_res[ 0] = 128'h5e7f53cec97c565a59926d963e763603;
            // ECBGFSbox128.rsp COUNT = 1
            kat_key[ 1] = 256'h0000000000000000000000000000000000000000000000000000000000000000;
            kat_din[ 1] = 128'h724e1710b97d22c3c775ad0b64c49897;
            kat_res[ 1] = 128'h8945237b9593c0eb546999f41b63a1a9;
            // ECBKeySbox128.rsp COUNT = 0
            kat_key[ 2] = 256'h00000000000000000000000000000000593847fb7c86cf74a3e54bd76988a510;
            kat_din[ 2] = 128'h00000000000000000000000000000000;
            kat_res[ 2] = 128'h6584f7dbb46faa4ee051b044691e256d;
            // ECBKeySbox128.rsp COUNT = 1
            kat_key[ 3] = 256'h000000000000000000000000000000007546e5e6eb22cd9e16e975bbcd65eaca;
            kat_din[ 3] = 128'h00000000000000000000000000000000;
            kat_res[ 3] = 128'hbb10f6de398105eef42d15901120296e;

            // ECBGFSbox192.rsp COUNT = 0
            kat_key[ 4] = 256'h0000000000000000000000000000000000000000000000000000000000000000;
            kat_din[ 4] = 128'h39b616756d78de2982f9b7f46a7a071b;
            kat_res[ 4] = 128'h720f1d9b85c31305b7ccd81304fc5c27;
            // ECBGFSbox192.rsp COUNT = 1
            kat_key[ 5] = 256'h0000000000000000000000000000000000000000000000000000000000000000;
            kat_din[ 5] = 128'hf19a239ad3058264578ff4e542882d9c;
            kat_res[ 5] = 128'h6dd91bb253d0df13c4adb5f15f13b8c9;
            // ECBKeySbox192.rsp COUNT = 0
            kat_key[ 6] = 256'h0000000000000000cdf7d04b6a9f48536cb1fb7d3575787f587335c1d765f0e9;
            kat_din[ 6] = 128'h00000000000000000000000000000000;
            kat_res[ 6] = 128'h06de0c3853ca1c18d0cfd59c9c255609;
            // ECBKeySbox192.rsp COUNT = 1
            kat_key[ 7] = 256'h0000000000000000297f7984948a7c96badae607b1765bd99f647ebc6e0fd215;
            kat_din[ 7] = 128'h00000000000000000000000000000000;
            kat_res[ 7] = 128'h94856ff176086f5b3d1a594e42184e8e;

            // ECBGFSbox256.rsp COUNT = 0
            kat_key[ 8] = 256'h0000000000000000000000000000000000000000000000000000000000000000;
            kat_din[ 8] = 128'h7d54fd0bc626f084fe25c60af8304701;
            kat_res[ 8] = 128'hd7c7944f6a5d5e0885986fd44e849d5c;
            // ECBGFSbox256.rsp COUNT = 1
            kat_key[ 9] = 256'h0000000000000000000000000000000000000000000000000000000000000000;
            kat_din[ 9] = 128'h989c74b4d725285f66e43c1936af240b;
            kat_res[ 9] = 128'h040c6d3b7cc731373d61f67cbd75ffa9;
            // ECBKeySbox256.rsp COUNT = 0
            kat_key[10] = 256'h58c56b07ab8bf31d693bd3c33047ca8735eefe2ff25747ec0feebbdb94027bc4;
            kat_din[10] = 128'h00000000000000000000000000000000;
            kat_res[10] = 128'h5f2c2401c56f4777b40a6f2d34fbf246;
            // ECBKeySbox256.rsp COUNT = 1
            kat_key[11] = 256'h64ac415fcade0e91fdaf75660718b5452bfc12e7914a2194315358a1ff6cd428;
            kat_din[11] = 128'h00000000000000000000000000000000;
            kat_res[11] = 128'hd40a44b101294f795766eb9aa6b0f34b;

            // S-box of one byte, forward and inverse.
            sbox_in[0] = 8'h00; sbox_enc[0] = 8'h63; sbox_dec[0] = 8'h52;
            sbox_in[1] = 8'h01; sbox_enc[1] = 8'h7c; sbox_dec[1] = 8'h09;
            sbox_in[2] = 8'h53; sbox_enc[2] = 8'hed; sbox_dec[2] = 8'h50;
            sbox_in[3] = 8'hff; sbox_enc[3] = 8'h16; sbox_dec[3] = 8'h7d;

            // Every step changes at least the implementation, and the share
            // count and direction move around independently of it.
            swap_impl[0] = 1; swap_d[0] = 2; swap_dec[0] = 0;  // AES-128 d=2 enc
            swap_impl[1] = 3; swap_d[1] = 3; swap_dec[1] = 1;  // AES-256 d=3 dec
            swap_impl[2] = 0; swap_d[2] = 2; swap_dec[2] = 0;  // S-box   d=2 enc
            swap_impl[3] = 2; swap_d[3] = 3; swap_dec[3] = 0;  // AES-192 d=3 enc
            swap_impl[4] = 3; swap_d[4] = 2; swap_dec[4] = 1;  // AES-256 d=2 dec
            swap_impl[5] = 0; swap_d[5] = 3; swap_dec[5] = 1;  // S-box   d=3 dec
            swap_impl[6] = 2; swap_d[6] = 2; swap_dec[6] = 1;  // AES-192 d=2 dec
            swap_impl[7] = 1; swap_d[7] = 3; swap_dec[7] = 0;  // AES-128 d=3 enc

            // One per implementation, varying share count and direction so no
            // two are the same shape; [4] repeats [3]'s implementation to run
            // back-to-back over SPI without a reset.
            spi_impl[0] = 0; spi_d[0] = 2; spi_dec[0] = 0; spi_vec[0] = 0;  // S-box   d=2 enc
            spi_impl[1] = 1; spi_d[1] = 3; spi_dec[1] = 1; spi_vec[1] = 1;  // AES-128 d=3 dec
            spi_impl[2] = 2; spi_d[2] = 2; spi_dec[2] = 0; spi_vec[2] = 2;  // AES-192 d=2 enc
            spi_impl[3] = 3; spi_d[3] = 3; spi_dec[3] = 1; spi_vec[3] = 0;  // AES-256 d=3 dec
            spi_impl[4] = 3; spi_d[4] = 2; spi_dec[4] = 0; spi_vec[4] = 3;  // AES-256 d=2 enc
        end
    endtask

    // --------------------------------------------------------- randomness

    // Masks, gadget randomness and PRNG seeds are drawn from here. Fixed
    // start value: a failing run has to be reproducible.
    integer rseed = 32'h5eed1234;

    task rand_bits;
        output [767:0] v;
        input integer nbits;
        integer j, rem;
        reg [767:0] w;
        begin
            v = 0;
            for (j = 0; j + 32 <= nbits; j = j + 32) begin
                w = $random(rseed) & 32'hffffffff;
                v = v | (w << j);
            end
            // $random hands out whole words; the top of a field that is not a
            // multiple of 32 bits (36 and 108 bits of S-box randomness, 80
            // bits of seed) has to be masked down so nothing spills over.
            rem = nbits - j;
            if (rem > 0) begin
                w = $random(rseed) & ((32'h1 << rem) - 1);
                v = v | (w << j);
            end
        end
    endtask

    // ------------------------------------------------------------ protocol

    // The byte protocol is specified in cocotb/smaesh_protocol.py; this is its
    // Verilog equivalent, for both interfaces.

    // A field travels in ceil(nbits/8) bytes with `value` right-aligned in
    // them, most-significant byte first. That right-alignment is what head-pads
    // the one field whose width is not a byte multiple -- the 36 and 108 bits
    // of S-box randomness -- and head padding is the only placement that leaves
    // the driver's rnd_bus slices where the gadgets already read them.
    //
    // data_in and strobe change on the falling edge and are sampled on the next
    // rising edge. Strobe stays high across a field, so contiguous fields move
    // a byte per clock.
    task send_field;
        input [767:0] value;
        input integer nbits;
        integer i;
        for (i = (nbits + 7) / 8 - 1; i >= 0; i = i - 1) begin
            @(negedge clk);
            data_in = value >> (8 * i);
            strobe  = 1'b1;
        end
    endtask

    task send_byte;
        input [7:0] value;
        begin
            send_field({760'b0, value}, 8);
        end
    endtask

    // Park the bus: Strobe low, so nothing on data_in is consumed.
    task idle;
        begin
            @(negedge clk);
            data_in = 8'h00;
            strobe  = 1'b0;
        end
    endtask

    task do_reset;
        input use_spi;
        begin
            data_in = 8'h00;
            strobe  = 1'b0;
            sck     = 1'b0;
            cs_n    = 1'b1;
            mosi    = 1'b0;
            strap   = use_spi;
            rst_n = 0;
            repeat (5) @(posedge clk);
            rst_n = 1;
            // chip_core synchronises rst_n through two flops; give it the same
            // margin cocotb's start_up does.
            repeat (5) @(posedge clk);
        end
    endtask

    // Done is combinational on the driver's state, so it is sampled mid-cycle
    // on the falling edge rather than racing the posedge that changes it.
    task wait_done;
        output ok;
        integer i;
        begin
            ok = 1'b1;
            i = 0;
            while (done !== 1'b1 && ok === 1'b1) begin
                @(negedge clk);
                i = i + 1;
                if (i == TX_TIMEOUT) ok = 1'b0;
            end
        end
    endtask

    // Done rises in the start state, which advances whatever Strobe does; one
    // more falling edge puts us in the send state, where Strobe is what moves
    // to the next byte.
    task recv_field;
        input integer nbits;
        output [383:0] res;
        integer i;
        begin
            res = 0;
            @(negedge clk);
            for (i = 0; i < (nbits + 7) / 8; i = i + 1) begin
                res = {res[375:0], data_out};
                strobe = 1'b1;
                @(posedge clk);
                strobe = 1'b0;
                @(negedge clk);
            end
        end
    endtask

    // ---------------------------------------------------------------- SPI
    // Mode 0: MOSI is set up while SCK is low and the master samples MISO on
    // the rising edge, so MISO is read just before SCK is driven high.
    //
    // A CS-low window is either a write window -- first byte's bit 0 set, so
    // it is a header, and every byte in the window reaches the driver -- or a
    // read window, whose first byte returns the status and is not passed on.
    // See spi_slave.sv.
    task spi_xfer;
        input  [7:0] tx_byte;
        output [7:0] rx_byte;
        integer i;
        begin
            rx_byte = 8'h00;
            for (i = 7; i >= 0; i = i - 1) begin
                mosi = tx_byte[i];
                repeat (SPI_HALF) @(posedge clk);
                rx_byte = {rx_byte[6:0], miso};
                sck = 1'b1;
                repeat (SPI_HALF) @(posedge clk);
                sck = 1'b0;
            end
        end
    endtask

    task spi_open;
        begin
            sck  = 1'b0;
            cs_n = 1'b0;
            repeat (SPI_SETTLE) @(posedge clk);
        end
    endtask

    task spi_close;
        begin
            repeat (SPI_SETTLE) @(posedge clk);
            cs_n = 1'b1;
            repeat (SPI_SETTLE) @(posedge clk);
        end
    endtask

    task spi_send_field;
        input [767:0] value;
        input integer nbits;
        integer i;
        reg [7:0] rx_ignored;
        for (i = (nbits + 7) / 8 - 1; i >= 0; i = i - 1)
            spi_xfer(value >> (8 * i), rx_ignored);
    endtask

    task spi_poll_done;
        output ok;
        integer i;
        reg [7:0] status;
        begin
            ok = 1'b0;
            for (i = 0; i < SPI_MAX_POLLS && ok !== 1'b1; i = i + 1) begin
                spi_open;
                spi_xfer(8'h00, status);
                spi_close;
                if (status[7]) ok = 1'b1;
            end
        end
    endtask

    task spi_recv_field;
        input integer nbits;
        output [383:0] res;
        integer i;
        reg [7:0] b;
        begin
            res = 0;
            spi_open;
            spi_xfer(8'h00, b);   // byte 0 of a read window is the status
            for (i = 0; i < (nbits + 7) / 8; i = i + 1) begin
                spi_xfer(8'h00, b);
                res = {res[375:0], b};
            end
            spi_close;
        end
    endtask

    // ------------------------------------------------------------ reporting

    integer runs = 0, fails = 0;

    function [8*8-1:0] impl_name;
        input integer impl;
        begin
            case (impl)
                0: impl_name = "SBOX";
                1: impl_name = "AES-128";
                2: impl_name = "AES-192";
                default: impl_name = "AES-256";
            endcase
        end
    endfunction

    // ----------------------------------------------------------- one run

    reg [767:0] mask1, mask2, din_shared, key_shared, rnd, seed;
    reg [383:0] result;
    reg [127:0] got, expected;
    reg [1:0] mode;
    reg [7:0] header;
    reg tx_ok;
    integer keybits, out_bits, trig_before, ki;

    // Drive one vector of one configuration: d shares, implementation
    // `impl` (0..3), direction `dec`, vector index `v`, over the parallel pads
    // or over SPI. Does not reset, so the caller decides whether a run starts
    // from a known state -- and, since the strap is sampled at reset, the
    // caller is also responsible for having come up in the right interface.
    //
    // Everything but the transport is shared between the two: the same
    // vectors, the same sharing, the same recombination and the same checks.
    task run_vector;
        input integer d;
        input integer impl;
        input integer dec;
        input integer v;
        input integer use_spi;
        begin
            runs = runs + 1;
            trig_before = trigger_count;
            mode = impl[1:0];

            if (impl == 0) begin
                // One masked S-box on a single byte. The host supplies the
                // gadget randomness; there is no key and no PRNG seed.
                out_bits = 8 * d;
                rand_bits(mask1, 8);
                rand_bits(mask2, 8);
                if (d < 3) mask2 = 0;
                din_shared = ((sbox_in[v] ^ mask1[7:0] ^ mask2[7:0])
                              | (mask1[7:0] << 8) | (mask2[7:0] << 16));
                rand_bits(rnd, 18 * d * (d - 1));
                expected = dec ? sbox_dec[v] : sbox_enc[v];
            end else begin
                keybits = 64 * (impl + 1);  // 128, 192, 256
                out_bits = 128 * d;
                ki = (impl - 1) * VEC_PER_KEYSIZE + v;

                // The same vector runs either way round: encryption feeds the
                // plaintext and expects the ciphertext, decryption feeds the
                // ciphertext and expects the plaintext back.
                expected = dec ? kat_din[ki] : kat_res[ki];

                rand_bits(mask1, 128);
                rand_bits(mask2, 128);
                if (d < 3) mask2 = 0;
                din_shared = ((dec ? kat_res[ki] : kat_din[ki]) ^ mask1[127:0] ^ mask2[127:0])
                             | (mask1 << 128) | (mask2 << 256);

                rand_bits(mask1, keybits);
                rand_bits(mask2, keybits);
                if (d < 3) mask2 = 0;
                key_shared = (kat_key[ki] ^ mask1 ^ mask2)
                             | (mask1 << keybits) | (mask2 << (2 * keybits));

                rand_bits(seed, 80);
            end

            // The header byte: bit 0 marks it as one, and the rest is the
            // whole configuration, selected in the frame's first cycle.
            header = {3'b000, dec != 0, mode, d == 3, 1'b1};

            if (use_spi) begin
                spi_open;
                spi_send_field({760'b0, header}, 8);
                if (impl == 0) begin
                    spi_send_field(din_shared, 8 * d);
                    spi_send_field(rnd, 18 * d * (d - 1));
                end else begin
                    spi_send_field(din_shared, 128 * d);
                    spi_send_field(key_shared, keybits * d);
                    spi_send_field(seed, 80);
                end
                spi_close;

                spi_poll_done(tx_ok);
            end else begin
                send_byte(header);
                if (impl == 0) begin
                    send_field(din_shared, 8 * d);
                    send_field(rnd, 18 * d * (d - 1));
                end else begin
                    send_field(din_shared, 128 * d);
                    send_field(key_shared, keybits * d);
                    send_field(seed, 80);
                end

                // Idle the bus while the core reseeds, loads the key and runs.
                idle;

                wait_done(tx_ok);
            end

            if (tx_ok !== 1'b1) begin
                fails = fails + 1;
                $display("FAIL %0s d=%0d %0s vec %0d %0s: Done never rose within %0d cycles",
                         impl_name(impl), d, dec ? "decrypt" : "encrypt", v,
                         use_spi ? "spi" : "par", TX_TIMEOUT);
                // The driver is wedged; the caller's next reset recovers it.
            end else begin
                if (use_spi) spi_recv_field(out_bits, result);
                else         recv_field(out_bits, result);

                // Recombine the stridded sharing.
                if (impl == 0)
                    got = result[7:0] ^ result[15:8] ^ (d == 3 ? result[23:16] : 8'h00);
                else
                    got = result[127:0] ^ result[255:128]
                          ^ (d == 3 ? result[383:256] : 128'h0);

                if (got !== expected) begin
                    fails = fails + 1;
                    $display("FAIL %0s d=%0d %0s vec %0d %0s: got %h expected %h",
                             impl_name(impl), d, dec ? "decrypt" : "encrypt", v,
                             use_spi ? "spi" : "par", got, expected);
                end else if (trigger_count === trig_before) begin
                    fails = fails + 1;
                    $display("FAIL %0s d=%0d %0s vec %0d %0s: result correct but Trigger never pulsed",
                             impl_name(impl), d, dec ? "decrypt" : "encrypt", v,
                             use_spi ? "spi" : "par");
                end else begin
                    $display("ok   %0s d=%0d %0s vec %0d %0s: %h",
                             impl_name(impl), d, dec ? "decrypt" : "encrypt", v,
                             use_spi ? "spi" : "par", got);
                end

                if (!use_spi) begin
                    // recv_field returns mid-cycle on the last byte, and it is
                    // the *next* rising edge that leaves the transmit state.
                    // Strobing a header before then would spend it in a state
                    // that ignores the bus, so settle into idle first.
                    idle;
                    @(posedge clk);
                    @(posedge clk);
                end
            end
        end
    endtask

    // ------------------------------------------------------------- main

    integer i_impl, i_d, i_dec, i_v, i_swap, i_spi;

    initial begin
        init_vectors;

        rst_n = 0;
        // Hold reset over the first 20 clocks, as cocotb's start_up does
        // before it releases rst_n_PAD.
        #(20 * CLK_PERIOD_NS);

        // The configuration matrix: a reset in front of every configuration.
        for (i_impl = 0; i_impl <= 3; i_impl = i_impl + 1) begin
            if (do_impl(i_impl)) begin
                for (i_d = 2; i_d <= 3; i_d = i_d + 1) begin
                    for (i_dec = 0; i_dec <= 1; i_dec = i_dec + 1) begin
                        $display("--- %0s d=%0d %0s (%0d vectors, after reset)",
                                 impl_name(i_impl), i_d,
                                 i_dec ? "decrypt" : "encrypt", NVEC);
                        do_reset(0);
                        for (i_v = 0; i_v < NVEC; i_v = i_v + 1)
                            run_vector(i_d, i_impl, i_dec, i_v, 0);
                    end
                end
            end
        end

        // Configuration swapping with no intervening reset: one reset up
        // front, then every run reconfigures the driver on the fly.
        if (DO_SWAP) begin
            $display("--- configuration swap, %0d runs, no reset in between", NSWAP);
            do_reset(0);
            for (i_swap = 0; i_swap < NSWAP; i_swap = i_swap + 1)
                run_vector(swap_d[i_swap], swap_impl[i_swap], swap_dec[i_swap],
                           i_swap % VEC_PER_KEYSIZE, 0);
        end

        // The same driver reached over SPI instead of the parallel pads. The
        // strap is sampled at reset, so each of these comes up in SPI mode;
        // the last run follows the one before it without a reset.
        if (DO_SPI) begin
            $display("--- SPI front-end, %0d runs", NSPI);
            for (i_spi = 0; i_spi < NSPI; i_spi = i_spi + 1) begin
                if (i_spi < NSPI - 1) do_reset(1);
                run_vector(spi_d[i_spi], spi_impl[i_spi], spi_dec[i_spi],
                           spi_vec[i_spi], 1);
            end
        end

        $display("--- %0d runs, %0d failures", runs, fails);
        if (fails == 0 && runs > 0)
            $display("ALL TESTS PASSED");
        else
            $display("TESTS FAILED");

        // Non-zero exit status for the CLI.
        $vogls_assert_eq(fails, 0);
        $vogls_assert_ne(runs, 0);
        $finish;
    end
endmodule
