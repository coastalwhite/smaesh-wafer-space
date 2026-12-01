`timescale 1ns/1ps

module tb;

    // ---------------------------------------------------------------- pads

    reg clk = 0, rst_n = 0;
    reg rx = 0;

    wire clk_PAD, rst_n_PAD;
    wire [3:0] analog_PAD, input_PAD;
    wire [45:0] bidir_PAD;

    assign clk_PAD = clk;
    assign rst_n_PAD = rst_n;
    // The other input pads stay low so the counter on the bidir pads does not run.
    assign input_PAD = {3'b000, rx};

    chip_top dut (
        .clk_PAD(clk_PAD),
        .rst_n_PAD(rst_n_PAD),
        .analog_PAD(analog_PAD),
        .bidir_PAD(bidir_PAD),
        .input_PAD(input_PAD)
    );

    wire tx = bidir_PAD[0];
    wire trigger = bidir_PAD[1];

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

    // Cycles to wait for the Tx start pulse before giving up on a run. The
    // longest frame (AES-256 at d=3) answers in a few hundred.
    localparam integer TX_TIMEOUT = 20000;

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

    // With no ONLY_* define everything runs.
    localparam integer ANY_SEL = SEL_SBOX | SEL_AES128 | SEL_AES192 | SEL_AES256 | SEL_SWAP;
    localparam integer DO_SWAP = ANY_SEL ? SEL_SWAP : 1;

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

    // Rx changes on the falling edge and is sampled by the driver on the next
    // rising edge, so a bit written here lands in the driver's shift register
    // one cycle later. Most-significant bit first.
    task send;
        input [767:0] value;
        input integer nbits;
        integer i;
        for (i = nbits - 1; i >= 0; i = i - 1) begin
            @(negedge clk);
            rx = value[i];
        end
    endtask

    // Park the line low, which the driver reads as "no request".
    task idle;
        begin
            @(negedge clk);
            rx = 0;
        end
    endtask

    task do_reset;
        begin
            rx = 0;
            rst_n = 0;
            repeat (5) @(posedge clk);
            rst_n = 1;
            // chip_core synchronises rst_n through two flops; give it the same
            // margin cocotb's start_up does.
            repeat (5) @(posedge clk);
        end
    endtask

    // Tx is combinational on the driver's state, so it is sampled mid-cycle on
    // the falling edge rather than racing the posedge that changes it.
    task wait_tx_start;
        output ok;
        integer i;
        begin
            ok = 1'b1;
            i = 0;
            while (tx !== 1'b1 && ok === 1'b1) begin
                @(negedge clk);
                i = i + 1;
                if (i == TX_TIMEOUT) ok = 1'b0;
            end
        end
    endtask

    // That pulse was the start cycle; the next cycle carries the top bit.
    task recv;
        input integer nbits;
        output [383:0] res;
        integer i;
        begin
            res = 0;
            for (i = 0; i < nbits; i = i + 1) begin
                @(negedge clk);
                res = {res[382:0], tx};
            end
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
    reg tx_ok;
    integer keybits, out_bits, trig_before, ki;

    // Drive one vector of one configuration: d shares, implementation
    // `impl` (0..3), direction `dec`, vector index `v`. Does not reset, so
    // the caller decides whether a run starts from a known state.
    task run_vector;
        input integer d;
        input integer impl;
        input integer dec;
        input integer v;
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

            send(1, 1);                   // wake
            send(d == 3, 1);              // ImplSelect: M2 / M3
            send(mode, 2);                // ModeSelect
            send(dec != 0, 1);            // ModeDecrypt

            if (impl == 0) begin
                send(din_shared, 8 * d);
                send(rnd, 18 * d * (d - 1));
            end else begin
                send(din_shared, 128 * d);
                send(key_shared, keybits * d);
                send(seed, 80);
            end

            // Idle the line while the core reseeds, loads the key and runs.
            idle;

            wait_tx_start(tx_ok);
            if (tx_ok !== 1'b1) begin
                fails = fails + 1;
                $display("FAIL %0s d=%0d %0s vec %0d: no Tx start pulse within %0d cycles",
                         impl_name(impl), d, dec ? "decrypt" : "encrypt", v, TX_TIMEOUT);
                // The driver is wedged; the caller's next reset recovers it.
            end else begin
                recv(out_bits, result);

                // Recombine the stridded sharing.
                if (impl == 0)
                    got = result[7:0] ^ result[15:8] ^ (d == 3 ? result[23:16] : 8'h00);
                else
                    got = result[127:0] ^ result[255:128]
                          ^ (d == 3 ? result[383:256] : 128'h0);

                if (got !== expected) begin
                    fails = fails + 1;
                    $display("FAIL %0s d=%0d %0s vec %0d: got %h expected %h",
                             impl_name(impl), d, dec ? "decrypt" : "encrypt", v,
                             got, expected);
                end else if (trigger_count === trig_before) begin
                    fails = fails + 1;
                    $display("FAIL %0s d=%0d %0s vec %0d: result correct but Trigger never pulsed",
                             impl_name(impl), d, dec ? "decrypt" : "encrypt", v);
                end else begin
                    $display("ok   %0s d=%0d %0s vec %0d: %h",
                             impl_name(impl), d, dec ? "decrypt" : "encrypt", v, got);
                end

                // recv returns mid-cycle on the last transmitted bit, and it
                // is the *next* rising edge that leaves the transmit state.
                // Driving a wake bit before then would spend it in a state
                // that ignores Rx, so settle back into STATE_DEFAULT first.
                idle;
                @(posedge clk);
                @(posedge clk);
            end
        end
    endtask

    // ------------------------------------------------------------- main

    integer i_impl, i_d, i_dec, i_v, i_swap;

    initial begin
        init_vectors;

        rst_n = 0;
        rx = 0;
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
                        do_reset;
                        for (i_v = 0; i_v < NVEC; i_v = i_v + 1)
                            run_vector(i_d, i_impl, i_dec, i_v);
                    end
                end
            end
        end

        // Configuration swapping with no intervening reset: one reset up
        // front, then every run reconfigures the driver on the fly.
        if (DO_SWAP) begin
            $display("--- configuration swap, %0d runs, no reset in between", NSWAP);
            do_reset;
            for (i_swap = 0; i_swap < NSWAP; i_swap = i_swap + 1)
                run_vector(swap_d[i_swap], swap_impl[i_swap], swap_dec[i_swap],
                           i_swap % VEC_PER_KEYSIZE);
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
