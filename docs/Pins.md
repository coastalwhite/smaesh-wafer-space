# SMAesH wafer.space GF180MCU Run 3 Pinout

This document lists every IO pad of the chip.

## Pinout

This section lists every IO pad of the chip.

### Orientation and Numbering

Look at the die from the top, rotated so that the wafer.space corner marker is
in the **top-right** corner and the wafer.space logo is in the **top-left**
corner. Pin 1 is the leftmost pad on the bottom edge (`CLK`). Pins are numbered
**counter-clockwise**:

| Pins  | Edge   | Direction     |
|-------|--------|---------------|
| 1–24  | Bottom | left to right  |
| 25–36 | Right  | bottom to top  |
| 37–60 | Top    | right to left  |
| 61–72 | Left   | top to bottom  |

```
logo                                 marker
     60 ......................... 37
  61 +-----------------------------+ 36
   : |                             | :
   : |                             | :
  72 +-----------------------------+ 25
      1 ......................... 24
     CLK
```

### Pin Table

Abbreviations:
- _in_ = input,
- _out_ = output,
- _PU_/_PD_ = on-chip pull-up/pull-down,
- _off_ = output driver disabled and its input buffer disabled, so it can be left floating.


| Pin | Name        | Parallel (`IFSEL`=0)       | SPI (`IFSEL`=1)                       |
|-----|-------------|----------------------------|---------------------------------------|
| 1   | `CLK`       | in: clock                  | in: clock                             |
| 2   | `RST_N`     | in: reset, active low      | in: reset, active low                 |
| 3   | `DONE`      | out                        | out                                   |
| 4   | `TRIGGER`   | out                        | out                                   |
| 5   | `DVSS`      | I/O ground                 | I/O ground                            |
| 6   | `DVDD`      | I/O supply                 | I/O supply                            |
| 7   | `DIN0`      | in: `DataIn[0]`            | off                                   |
| 8   | `DIN1`      | in: `DataIn[1]`            | off                                   |
| 9   | `DIN2`      | in: `DataIn[2]`            | off                                   |
| 10  | `DIN3`      | in: `DataIn[3]`            | off                                   |
| 11  | `DIN4`      | in: `DataIn[4]`            | off                                   |
| 12  | `DIN5`      | in: `DataIn[5]`            | off                                   |
| 13  | `DIN6`      | in: `DataIn[6]`            | off                                   |
| 14  | `DIN7`      | in: `DataIn[7]`            | off                                   |
| 15  | `DOUT0`     | out: `DataOut[0]`          | off                                   |
| 16  | `DOUT1`     | out: `DataOut[1]`          | off                                   |
| 17  | `DOUT2`     | out: `DataOut[2]`          | off                                   |
| 18  | `DOUT3`     | out: `DataOut[3]`          | off                                   |
| 19  | `DVSS`      | I/O ground                 | I/O ground                            |
| 20  | `DVDD`      | I/O supply                 | I/O supply                            |
| 21  | `DOUT4`     | out: `DataOut[4]`          | off                                   |
| 22  | `DOUT5`     | out: `DataOut[5]`          | off                                   |
| 23  | `DOUT6`     | out: `DataOut[6]`          | off                                   |
| 24  | `DOUT7`     | out: `DataOut[7]`          | off                                   |
| 25  | `DVSS`      | I/O ground                 | I/O ground                            |
| 26  | `DVDD`      | I/O supply                 | I/O supply                            |
| 27  | `STROBE`    | in, PD                     | off                                   |
| 28  | `SPI_SCK`   | off                        | in,, PD                               |
| 29  | `SPI_MISO`  | off                        | out; high-Z when not driven           |
| 30  | -           | off                        | off                                   |
| 31  | -           | off                        | off                                   |
| 32  | -           | off                        | off                                   |
| 33  | -           | off                        | off                                   |
| 34  | -           | off                        | off                                   |
| 35  | `DVSS`      | I/O ground                 | I/O ground                            |
| 36  | `DVDD`      | I/O supply                 | I/O supply                            |
| 37  | -           | off                        | off                                   |
| 38  | -           | off                        | off                                   |
| 39  | -           | off                        | off                                   |
| 40  | -           | off                        | off                                   |
| 41  | `DVDD`      | I/O supply                 | I/O supply                            |
| 42  | `DVSS`      | I/O ground                 | I/O ground                            |
| 43  | -           | off                        | off                                   |
| 44  | -           | off                        | off                                   |
| 45  | -           | off                        | off                                   |
| 46  | -           | off                        | off                                   |
| 47  | -           | off                        | off                                   |
| 48  | -           | off                        | off                                   |
| 49  | -           | off                        | off                                   |
| 50  | -           | off                        | off                                   |
| 51  | -           | off                        | off                                   |
| 52  | -           | off                        | off                                   |
| 53  | -           | off                        | off                                   |
| 54  | -           | off                        | off                                   |
| 55  | `DVDD`      | I/O supply                 | I/O supply                            |
| 56  | `DVSS`      | I/O ground                 | I/O ground                            |
| 57  | -           | off                        | off                                   |
| 58  | -           | off                        | off                                   |
| 59  | -           | off                        | off                                   |
| 60  | -           | off                        | off                                   |
| 61  | `DVDD`      | I/O supply                 | I/O supply                            |
| 62  | `DVSS`      | I/O ground                 | I/O ground                            |
| 63  | -           | analog, not connected      | analog, not connected                 |
| 64  | -           | analog, not connected      | analog, not connected                 |
| 65  | -           | analog, not connected      | analog, not connected                 |
| 66  | -           | analog, not connected      | analog, not connected                 |
| 67  | `SPI_MOSI`  | in: unused, tie low        | in: SPI data in                       |
| 68  | `SPI_CS_N`  | in, PU: unused             | in, PU: SPI chip select, active low   |
| 69  | `IFSEL`     | in, PD: strap low          | in, PD: strap high                    |
| 70  | -           | in: unused, tie low        | in: unused, tie low                   |
| 71  | `VDD`       | core supply                | core supply                           |
| 72  | `VSS`       | core ground                | core ground                           |

A few notes on the electrical properties:
- `CLK`, `STROBE` and `SPI_SCK` use Schmitt-trigger input buffers, so they
tolerate slow edges. All other inputs are plain CMOS buffers.
- `TRIGGER` uses the fast slew rate. All other outputs use the slow slew rate.

### Reset

A reset is triggered by setting the `RST_N` to low. The reset is synchronised
through two flip-flops. So the internal reset lags the pin by two `CLK` cycles.

### Interface Select

Several pads change function depending on the interface selected with the
`IFSEL` strap (pin 69):

- `IFSEL` low (or left open)
- `IFSEL` high

To select an interface, hold `RST_N` low with `CLK` running for at least 3
cycles, and keep `IFSEL` stable until 2 cycles after `RST_N` goes high. Before
the first such sample, the configuration of the mode-dependent pads is
undefined.
