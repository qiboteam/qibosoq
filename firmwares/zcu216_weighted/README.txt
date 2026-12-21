ZCU216, tProc v2 with weighted buffers
======================================

Files: qick_216_weighted.bit, qick_216_weighted.hwh (keep them together, qick
loads the .hwh with the same name as the .bit).
Built 2026-12-02 with Vivado 2023.2 (part xczu49dr-ffvf1760-2-e).
bit md5: a64411d1197c4e18c12a043fee0c8c3a

Source: the stock QICK design qick_tprocv2_216_standard, trimmed, with the
RF data converter of the bigenv firmware. Vivado project in
/home/rodolfo/Documents/work/firmwares/bigenv/tprocv2_weighted.

tProcessor
- qick_processor (tProc v2), 16384 program words (PMEM_AW 14)
- timing clock 307.2 MHz (clk_dac3), core clock 215.04 MHz

Generators (qick channel -> DAC, envelope memory)
- gen 0: axis_signal_gen_v6 -> DAC 0_231, 4.9152 GS/s, 32768 samples (6.7 us)
- gen 1: axis_signal_gen_v6 -> DAC 0_230, 9.8304 GS/s, 65536 samples (6.7 us)
- gen 2: axis_signal_gen_v6 -> DAC 2_230, 9.8304 GS/s, 65536 samples (6.7 us)
- gen 3: axis_signal_gen_v6 -> DAC 0_229, 6.88128 GS/s, 32768 samples (4.8 us)
Rectangular pulses use no envelope memory.

Readouts (qick channel -> ADC, buffer)
- readout 0: axis_dyn_readout_v1 <- ADC 0_226, axis_weighted_buffer_0
- readout 1: axis_dyn_readout_v1 <- ADC 2_226, axis_weighted_buffer_1
ADCs at 2.4576 GS/s, readout output 307.2 MHz. Both readouts are dynamic
(configured by the tProc). Weighted buffers: 8192 weights, 16384 decimated
samples, 16384 averages. There is no plain average buffer.

PMOD: tProc triggers 0-7 on PMOD0_0-7, PMOD1_0 starts the tProc.

Checks
- Implementation meets timing: WNS +0.001 ns, WHS +0.010 ns, 0 failing
  endpoints (all user specified timing constraints met). The setup margin is
  very small.
- Tested on hardware (jarvis, qick 0.2.421 on the board): weighted buffer
  scaling and alignment, loopback time of flight 134 tProc ticks, the full
  qibocal single-qubit protocol list through qibolab (44/44 with a kernel),
  conditionals.
