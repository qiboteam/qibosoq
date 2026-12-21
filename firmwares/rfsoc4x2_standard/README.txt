RFSoC4x2, tProc v2 standard (9.8304 GS/s DACs)
===============================================

Files: qick_4x2_standard.bit, qick_4x2_standard.hwh (keep them together, qick
loads the .hwh with the same name as the .bit).
Built 2025-12-09 with Vivado 2023.1 (part xczu48dr-ffvg1517-2-e) by the QICK
developers, not by us.
bit md5: f47e1488b7688820299454c6beddba91
Source: https://s3df.slac.stanford.edu/people/meeg/qick/tprocv2/2025-12-09_4x2_tprocv2r27_standard/
(the same folder has the block design tcl, constraints and full timing report)

tProcessor
- qick_processor (tProc v2) rev 27, 4096 program words (PMEM_AW 12)
- timing clock 614.4 MHz, core clock 204.8 MHz

Generators (qick channel -> DAC, envelope memory)
- gen 0: axis_signal_gen_v6 -> DAC tile 0 block 0 (DAC_B), 9.8304 GS/s, 65536 samples (6.7 us)
- gen 1: axis_signal_gen_v6 -> DAC tile 2 block 0 (DAC_A), 9.8304 GS/s, 65536 samples (6.7 us)
Rectangular pulses use no envelope memory.

Readouts (qick channel -> ADC, buffer)
- readout 0: axis_dyn_readout_v1 <- ADC tile 0 block 0 (ADC_D), axis_avg_buffer_0
- readout 1: axis_dyn_readout_v1 <- ADC tile 0 block 2 (ADC_C), axis_avg_buffer_1
- readout 2: axis_dyn_readout_v1 <- ADC tile 2 block 0 (ADC_B), axis_weighted_buffer_0
ADCs at 4.42368 GS/s, readout output 552.96 MHz. All readouts are dynamic
(configured by the tProc). Weighted buffer: 4096 weights. All buffers: 16384
decimated samples, 16384 averages.

Also in the firmware, unused by qibosoq: a time tagger on ADC tile 2 block 2
(ADC_A), a DDR4 buffer and an MR buffer. PMOD0_0-7 are tProc outputs,
PMOD1_0 starts the tProc.

Compared with rfsoc4x2_weighted: faster DACs (9.8304 instead of 7.86432
GS/s, so shorter envelopes, 6.7 instead of 8.3 us), the weighted buffer has
its own ADC instead of sharing readout 0, and one more readout.

Checks
- The .hwh channel map matches the QICK README. All IPs and versions are
  supported by qick 0.2.421.
- Timing is NOT fully met: WNS -0.016 ns with 41 failing setup paths, all in
  the ADC fabric clock (readout data). Hold and pulse width are met. Such
  small misses usually work in practice, but could cause rare wrong readout
  samples.
- Not yet tested on hardware with qibosoq.
