ZCU216, tProc v2 standard (16 generators)
=========================================

Files: qick_216_standard.bit, qick_216_standard.hwh (keep them together, qick
loads the .hwh with the same name as the .bit).
Built 2025-08-10 with Vivado 2023.1 (part xczu49dr-ffvf1760-2-e) by the QICK
developers, not by us.
bit md5: e140655b87a315d311762ab08f27511e
Source: https://s3df.slac.stanford.edu/people/meeg/qick/tprocv2/2025-08-10_216_tprocv2r26_standard/
(the same folder has the block design tcl, constraints and full timing report)

tProcessor
- qick_processor (tProc v2) rev 26, 4096 program words (PMEM_AW 12)
- timing clock 430.08 MHz, core clock 215.04 MHz

Generators (qick channel -> DAC, envelope memory)
- gen 0: axis_signal_gen_v6 -> DAC 0_228, 9.58464 GS/s, 65536 samples (6.8 us)
- gen 1: axis_signal_gen_v6 -> DAC 1_228, 9.58464 GS/s, 16384 samples (1.7 us)
- gen 2: axis_signal_gen_v6 -> DAC 2_228, 9.58464 GS/s, 32768 samples (3.4 us)
- gen 3: axis_signal_gen_v6 -> DAC 3_228, 9.58464 GS/s, 16384 samples (1.7 us)
- gen 4: axis_sg_mixmux8_v1 (multiplexed, 8 tones) -> DAC 0_229, 6.88128 GS/s
- gen 5: axis_sg_int4_v2 -> DAC 1_229, 6.88128 GS/s, 16384 samples (38.1 us)
- gen 6: axis_sg_int4_v2 -> DAC 2_229, 6.88128 GS/s, 8192 samples (19.0 us)
- gen 7: axis_sg_int4_v2 -> DAC 3_229, 6.88128 GS/s, 16384 samples (38.1 us)
- gens 8-15: axis_sg_int4_v2 -> DACs 0_230, 1_230, 2_230, 3_230, 0_231,
  1_231, 2_231, 3_231, 6.88128 GS/s, 8192 samples (19.0 us)
Rectangular pulses use no envelope memory. The interpolated generators
(axis_sg_int4_v2) play within +- 860 MHz around their mixer, which qibosoq
centres on the frequencies of each generator. The multiplexed generator
plays only rectangular readout pulses.

Readouts (qick channel -> ADC, buffer)
- readout 0: axis_dyn_readout_v1 <- ADC 0_226, axis_avg_buffer
- readout 1: axis_dyn_readout_v1 <- ADC 2_226, axis_avg_buffer
- readouts 2-9: axis_pfb_readout_v4 <- ADC 1_226, axis_avg_buffer
ADCs at 2.4576 GS/s. Readouts 0 and 1 are dynamic (configured by the tProc,
needed by conditionals), output 307.2 MHz. Readouts 2-9 are the 8 tones of a
multiplexed readout, static (configured by PYNQ), output 38.4 MHz each. There
is no weighted buffer.

Also in the firmware, unused by qibosoq: a DDR4 buffer and an MR buffer.
PMOD1_0_LS starts the tProc.

Checks
- The .hwh channel map matches the QICK README. All IPs and versions are
  supported by qick 0.2.421.
- Timing is NOT fully met: WNS -0.022 ns with 35 failing setup paths, all in
  the DAC tile 0 fabric clock (gens 0-3). Hold is met. Such small misses
  usually work in practice, but could cause rare wrong output samples.
- The DAC tile 0 generators (gens 0-3) are not clocked with the tProc timing
  clock, so their timing relative to the other channels may not be exactly
  repeatable.
