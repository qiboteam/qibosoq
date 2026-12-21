RFSoC4x2, tProc v2 with a weighted buffer
=========================================

Files: qick_4x2_weighted.bit, qick_4x2_weighted.hwh (keep them together, qick
loads the .hwh with the same name as the .bit).
Built 2026-11-30 with Vivado 2023.2 (part xczu48dr-ffvg1517-2-e).
bit md5: 0007cffc382f906229208e538ba12fca

Source: the stock QICK design qick_tprocv2_4x2_standard, without DDR4, the
MR buffer, the time tagger and the third readout, plus a weighted buffer.
Build scripts in the qibosoq repo, firmware_test/ (not tracked by git).

tProcessor
- qick_processor (tProc v2), 4096 program words (PMEM_AW 12)
- timing clock 491.52 MHz (clk_dac2), core clock 245.76 MHz

Generators (qick channel -> DAC, envelope memory)
- gen 0: axis_signal_gen_v6 -> DAC tile 0 block 0, 7.86432 GS/s, 65536 samples (8.3 us)
- gen 1: axis_signal_gen_v6 -> DAC tile 2 block 0, 7.86432 GS/s, 65536 samples (8.3 us)
Rectangular pulses use no envelope memory.

Readouts (qick channel -> ADC, buffer)
- readout 0: axis_dyn_readout_v1 <- ADC tile 0 block 0, axis_avg_buffer_0
- readout 1: axis_dyn_readout_v1 <- ADC tile 0 block 2, axis_avg_buffer_1
- readout 2: the same readout as readout 0, axis_weighted_buffer_0
ADCs at 4.42368 GS/s, readout output 552.96 MHz. The readouts are dynamic
(configured by the tProc). Readouts 0 and 2 acquire the same signal, without
and with weights. Weighted buffer: 4096 weights. All buffers: 16384 decimated
samples, 16384 averages.

Checks
- Implementation meets timing: WNS +0.008 ns, WHS +0.010 ns, 0 failing
  endpoints (all user specified timing constraints met).
- Tested on hardware (jarvis3, qick 0.2.430 on the board) with
  extras/weighted_buffer_test.ipynb: two buffers on one readout acquire
  together, weighted buffer scaling (-j/2 mean(w x)), shots consistent with
  averages, too long readouts refused. wgt_maxlen read by qick: 4096.
