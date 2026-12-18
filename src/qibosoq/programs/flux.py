"""Flux program used by qibosoq to execute sequences and sweeps."""

import logging
from typing import Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
from qick import QickSoc
from qick.asm_v1 import QickRegister
from qick.helpers import gauss

import qibosoq.configuration as qibosoq_cfg
from qibosoq.components.base import Config, Qubit
from qibosoq.components.pulses import (
    Arbitrary,
    Drag,
    Element,
    FlatTop,
    FluxExponential,
    Gaussian,
    Hann,
    Pulse,
    Rectangular,
    SequenceItem,
    samples_digest,
)
from qibosoq.programs.base import (
    BaseProgram,
    BaseProgramV2,
    param_extremes,
    resample_envelope,
)

logger = logging.getLogger(qibosoq_cfg.MAIN_LOGGER_NAME)

BIAS_SETTLE_TIME = 0.1
"""Time (us) waited after setting a flux bias, before playing other pulses."""

MIN_PULSE_CYCLES = 3
"""Shortest pulse a generator plays (fabric cycles)."""


def flux_envelope(pulse: Pulse, n_samples: int, max_envelope: float) -> np.ndarray:
    """Return the samples of a flux pulse, amplitude included, without bias.

    The flux generators play the samples as they are (no modulation), so only
    the I component of the shapes is used. The shapes follow the drive ones.
    """
    peak = pulse.amplitude * max_envelope
    if isinstance(pulse, Rectangular):
        return np.full(n_samples, np.trunc(peak))
    if isinstance(pulse, FluxExponential):
        return pulse.i_values(n_samples, max_envelope)
    if isinstance(pulse, (Gaussian, Drag)):
        if isinstance(pulse, Drag):
            logger.info("Drag shaped flux pulse. Its Q component will be ignored.")
        sigma = n_samples / pulse.rel_sigma
        return gauss(mu=n_samples / 2 - 0.5, si=sigma, length=n_samples, maxv=peak)
    if isinstance(pulse, FlatTop):
        # as for the drive: the Gaussian ramps take half of the duration
        ramp = 2 * (n_samples // 4)
        edges = gauss(
            mu=ramp / 2 - 0.5, si=ramp / pulse.rel_sigma, length=ramp, maxv=peak
        )
        flat = np.full(n_samples - ramp, peak)
        return np.concatenate([edges[: ramp // 2], flat, edges[ramp // 2 :]])
    if isinstance(pulse, Hann):
        return pulse.i_values(n_samples, peak)
    if isinstance(pulse, Arbitrary):
        # normalized envelope, flux pulses carry the amplitude in the samples
        logger.info("Arbitrary shaped flux pulse. q_vals will be ignored.")
        return resample_envelope(pulse.i_values, n_samples) * peak
    raise NotImplementedError(f"Shape {type(pulse).__name__} of flux pulses.")


def delay_tag(index: int) -> str:
    """Tag of the swept delay of the ``index``-th element."""
    return f"delay_{index}"


class FluxProgram(BaseProgram):
    """Abstract class for flux-tunable qubits programs."""

    def __init__(
        self, soc: QickSoc, qpcfg: Config, sequence: List[Element], qubits: List[Qubit]
    ):
        """Define an empty dictionary for bias sweepers and call super().__init__."""
        self.bias_sweep_registers: Dict[int, Tuple[QickRegister, QickRegister]] = {}
        super().__init__(soc, qpcfg, sequence, qubits)

    def set_bias(self, mode: str = "sweetspot"):
        """Set qubits flux lines to a bias level.

        Note that this fuction acts only on the qubits used in self.sequence.
        Args:
            mode (str): can be 'sweetspot' or 'zero'
        """
        duration = 48  # minimum len

        for qubit in self.qubits:
            # if bias is zero, just skip the qubit
            if qubit.bias is None or qubit.dac is None or qubit.bias == 0:
                continue

            flux_ch = qubit.dac
            max_gain = int(self.soccfg["gens"][flux_ch]["maxv"])

            if mode == "sweetspot":
                value = self.soccfg.get_maxv(flux_ch)
            elif mode == "zero":
                value = 0
            else:
                raise NotImplementedError(f"Mode {mode} not supported")

            i_wf = np.full(duration, value)
            q_wf = np.zeros(len(i_wf))
            self.add_pulse(flux_ch, f"const_{value}_{flux_ch}", i_wf, q_wf)
            self.set_pulse_registers(
                ch=flux_ch,
                waveform=f"const_{value}_{flux_ch}",
                style="arb",
                outsel="input",
                stdysel="last",
                freq=0,
                phase=0,
                gain=np.trunc(max_gain * qubit.bias).astype(int),
            )

            if flux_ch in self.bias_sweep_registers:
                swept_reg, non_swept_reg = self.bias_sweep_registers[flux_ch]
                if mode == "sweetspot":
                    non_swept_reg.set_to(swept_reg)
                elif mode == "zero":
                    non_swept_reg.set_to(0)

            self.pulse(ch=flux_ch)
        self.sync_all(50)  # wait all pulses are fired + 50 clks

    def find_qubit_sweetspot(self, pulse: Pulse) -> float:
        """Return bias of a qubit from flux pulse."""
        for qubit in self.qubits:
            if pulse.dac == qubit.dac:
                return qubit.bias if qubit.bias else 0
        return 0.0

    def execute_flux_pulse(self, pulse: Pulse):
        """Fire a fast flux pulse the starts and ends in sweetspot."""
        gen_ch = pulse.dac
        max_gain = int(self.soccfg["gens"][gen_ch]["maxv"])
        # the pulse plays at full gain, the amplitude is in the samples
        max_envelope = self.soccfg.get_maxv(gen_ch)
        bias = self.find_qubit_sweetspot(pulse)
        sweetspot = np.trunc(bias * max_envelope).astype(int)

        duration = self.soc.us2cycles(pulse.duration, gen_ch=gen_ch)
        try:
            # For the standard distributed QICK firmware the parameter is in cfg
            samples_per_clk = self._gen_mgrs[gen_ch].samps_per_clk
        except:
            # Otherwise consider full speed DAC, therefore 16 samples
            samples_per_clk = 16
        duration *= samples_per_clk  # the duration here is expressed in samples

        i_vals = flux_envelope(pulse, duration, max_envelope)

        # add a clock cycle of sweetspot values
        i_vals = np.append(i_vals + sweetspot, np.full(samples_per_clk, sweetspot))
        q_vals = np.zeros(len(i_vals))

        if (abs(i_vals) > max_envelope).any():
            raise ValueError("Flux pulse got amplitude > 1")

        # qick replaces an envelope added again under the same name, so the
        # name must change with the samples (a pulse id can be reused)
        name = f"{gen_ch}_flux_{samples_digest(i_vals)}"
        if name not in self.envelopes[gen_ch]["envs"]:
            self.add_pulse(gen_ch, name, i_vals, q_vals)
        self.set_pulse_registers(
            ch=gen_ch,
            waveform=name,
            style="arb",
            outsel="input",
            stdysel="last",
            freq=0,
            phase=0,
            gain=max_gain,
        )

        self.pulse(ch=gen_ch)

    def declare_nqz_flux(self):
        """Declare nqz = 1 for used flux channel."""
        for qubit in self.qubits:
            if qubit.dac is not None:
                flux_ch = qubit.dac
                if not self.firmware.gens[flux_ch].is_mux:
                    self.declare_gen(flux_ch, nqz=1)

    def body(self):
        """Execute sequence of pulses.

        For each pulses calls the add_pulse_to_register function (if not already registered)
        before firing it. If the pulse is a readout, it does a measurement and does
        not wait for the end of it. At the end of the sequence wait for meas and clock.
        """
        # in the form of {dac_number_0: last_pulse_of_dac_0, ...}
        last_pulse_registered = {}
        muxed_pulses_executed = []
        muxed_ro_executed_indexes = []

        self.set_bias("sweetspot")

        for elem in self.sequence:
            # wait the needed wait time so that the start is timed correctly
            if isinstance(elem.start_delay, QickRegister):
                self.sync(elem.start_delay.page, elem.start_delay.addr)
            else:  # assume is number
                delay_start = self.soc.us2cycles(elem.start_delay)
                if delay_start != 0:
                    self.synci(delay_start)

            if elem.type == "readout":
                self.execute_readout_pulse(
                    elem, muxed_pulses_executed, muxed_ro_executed_indexes
                )
            elif elem.type == "drive":
                assert isinstance(elem, Pulse)
                self.execute_drive_pulse(elem, last_pulse_registered)
            elif elem.type == "flux":
                assert isinstance(elem, Pulse)
                self.execute_flux_pulse(elem)

        self.wait_all()
        # the bias holds the sweetspot through relaxation, see end()
        self.sync_all(self.relax_delay)

    def end(self):
        """Remove the flux bias after the last shot, then end the program.

        Called once by make_program, after the repetition loops.
        """
        self.set_bias("zero")
        self.append_instruction("end")

    def declare_zones_and_ro(self, sequence: List[Pulse]):
        """Declare all nqz zones and readout frequencies.

        Declares drives, fluxes and readout (mux or not) and readout freq.
        """
        self.declare_nqz_zones([pulse for pulse in sequence if pulse.type == "drive"])
        self.declare_nqz_flux()
        if self.is_mux:
            self.declare_gen_mux_ro()
        else:
            self.declare_nqz_zones(
                [pulse for pulse in sequence if pulse.type == "readout"]
            )
        self.declare_readout_freq()


class FluxProgramV2(BaseProgramV2):
    """Abstract class for flux-tunable qubits programs."""

    def __init__(
        self,
        soc: QickSoc,
        qpcfg: Config,
        sequence: Sequence[SequenceItem],
        qubits: List[Qubit],
        *,
        weights: Optional[Dict[int, np.ndarray]] = None,
    ):
        """Call super().__init__."""
        # names of the flux pulses registered by _register_const_flux_pulse
        self.const_flux_pulses: Set[str] = set()
        super().__init__(soc, qpcfg, sequence, qubits, weights=weights)

    def _flux_qubits(self):
        """Yield ``(qi, qubit, flux_ch)`` for qubits that need a bias pulse.

        A qubit participates in flux biasing when it has a DAC and either a
        nonzero static bias or an active bias sweep. Including swept qubits
        here ensures a bias sweep around 0 is still registered and applied
        instead of being silently dropped.
        """
        for qi, qubit in enumerate(self.qubits):
            if qubit.dac is None:
                continue
            if qubit.bias in (None, 0) and qi not in self.bias_sweeps:
                continue
            yield qi, qubit, qubit.dac

    def register_bias_pulses(self):
        """Pre-register constant bias pulses for all flux qubits.

        Must be called from _initialize before the repetition loop.
        Registers both sweetspot and zero-amplitude pulses per qubit DAC.
        Swept qubits (in ``self.bias_sweeps``) get a swept sweetspot gain.
        """
        for qi, qubit, flux_ch in self._flux_qubits():
            sweetspot_gain = self.bias_sweeps.get(qi, float(qubit.bias))
            for name, gain in [
                (f"bias_sweetspot_{flux_ch}", sweetspot_gain),
                (f"bias_zero_{flux_ch}", 0.0),
            ]:
                self.add_pulse(
                    ch=flux_ch,
                    name=name,
                    style="const",
                    freq=0,
                    phase=0,
                    gain=gain,
                    length=0.1,  # 0.1 µs — short enough to not delay the experiment
                    stdysel="last",  # hold the bias after the pulse ends
                )

    def _cleanup(self, cfg):
        """Remove the flux bias after the last shot.

        The bias holds the sweetspot through relaxation, so that each shot
        starts from a settled flux.
        """
        self.set_bias("zero")

    def set_bias(self, mode: str = "sweetspot"):
        """Fire a pre-registered constant bias pulse on every flux DAC.

        register_bias_pulses() must have been called in _initialize first.
        Args:
            mode: 'sweetspot' applies qubit.bias amplitude; 'zero' outputs nothing.
        """
        if mode not in ("sweetspot", "zero"):
            raise NotImplementedError(f"Mode {mode} not supported")
        flux_qubits = list(self._flux_qubits())
        if not flux_qubits:
            return

        if mode == "zero":
            # remove the bias only after every pulse and readout has ended
            self.delay_auto(0)
        for _, _, flux_ch in flux_qubits:
            self.pulse(ch=flux_ch, name=f"bias_{mode}_{flux_ch}", t=0)
        # let the bias settle before continuing (v1 used sync_all(50))
        self.delay_auto(BIAS_SETTLE_TIME)

    def play_sequence(self):
        """Play the full sequence body once, in order.

        Applies the sweetspot bias, then fires each element (readout, drive or
        flux) relative to the advancing timeline. Shared by the tProc v2
        sequence and sweep programs.
        """
        self.set_bias("sweetspot")

        # the pulses of the conditional branches are played by their conditional
        for pulse in self.sequence[: self.played]:
            # swept delays are tagged, to read their rounded values back
            tag = None
            if not isinstance(pulse.start_delay, (int, float)):
                tag = delay_tag(self.element_index[id(pulse)])
            self.delay(pulse.start_delay, tag=tag)
            if id(pulse) in self.conditionals:
                self.execute_conditional(self.conditionals[id(pulse)])
            elif pulse.type == "readout":
                group_idx = self.mux_group_of.get(id(pulse))
                if group_idx is None:
                    self.execute_readout(pulse)
                elif self.multi_ro_pulses[group_idx][0] is pulse:
                    # the other readouts of the group are played with the first
                    self.execute_mux_readout_group(group_idx)
            elif pulse.type == "drive":
                self.pulse(ch=pulse.dac, name=self.pulse_name(pulse), t="auto")
            elif pulse.type == "flux":
                self.execute_flux_pulse(pulse)
            else:
                raise ValueError(f"Unsupported pulse type: {pulse.type!r}")

    def find_qubit_sweetspot(self, pulse: Pulse) -> float:
        """Return bias of a qubit from flux pulse."""
        for qubit in self.qubits:
            if pulse.dac == qubit.dac:
                return qubit.bias if qubit.bias else 0
        return 0.0

    def sweetspot_gain(self, gen_ch: int):
        """Return the bias of the qubit flux-controlled by ``gen_ch``.

        It is a QickSweep1D if the bias of the qubit is swept.
        """
        for qi, qubit in enumerate(self.qubits):
            if qubit.dac == gen_ch:
                return self.bias_sweeps.get(qi, float(qubit.bias or 0))
        return 0.0

    def _register_const_flux_pulse(self, pulse: Pulse, amplitude=None, duration=None):
        """Register a rectangular flux pulse as a constant pulse.

        Unlike an envelope, a constant pulse can take a swept amplitude,
        duration and sweetspot. The pulse holds its last value, so a short
        pulse brings the flux back to the sweetspot after it.
        """
        gen_ch = pulse.dac
        sweetspot = self.sweetspot_gain(gen_ch)
        gain = sweetspot + (pulse.amplitude if amplitude is None else amplitude)
        if max(abs(value) for value in param_extremes(gain)) > 1:
            raise ValueError("Flux pulse got amplitude > 1")

        name = self.pulse_name(pulse)
        common = dict(ch=gen_ch, style="const", freq=0, phase=0, stdysel="last")
        self.add_pulse(
            name=name,
            gain=gain,
            length=pulse.duration if duration is None else duration,
            **common,
        )
        self.add_pulse(
            name=f"flux_return_{name}",
            gain=sweetspot,
            length=self.soc.cycles2us(MIN_PULSE_CYCLES, gen_ch=gen_ch),
            **common,
        )
        self.const_flux_pulses.add(name)

    def _register_flux_pulse(self, pulse: Pulse):
        """Pre-register a flux pulse envelope and pulse definition.

        Must be called from _initialize for each flux pulse in the sequence.
        Uses add_envelope + add_pulse(style='arb'), the v2 equivalents of the
        v1 four-argument add_pulse + set_pulse_registers pair.
        """
        gen_ch = pulse.dac
        # the pulse plays at full gain, the amplitude is in the samples
        max_envelope = self.soccfg.get_maxv(gen_ch)
        bias = self.find_qubit_sweetspot(pulse)
        sweetspot = np.trunc(bias * max_envelope).astype(int)

        duration_cycles = self.soc.us2cycles(pulse.duration, gen_ch=gen_ch)
        samples_per_clk = self.soccfg["gens"][gen_ch]["samps_per_clk"]
        duration_samples = int(duration_cycles * samples_per_clk)

        i_vals = flux_envelope(pulse, duration_samples, max_envelope)

        # append one clock cycle of sweetspot to return to sweetspot after pulse
        i_vals = np.append(i_vals + sweetspot, np.full(samples_per_clk, sweetspot))
        q_vals = np.zeros(len(i_vals))

        if (abs(i_vals) > max_envelope).any():
            raise ValueError("Flux pulse got amplitude > 1")

        envelope_name, new_envelope = self.envelope_name(
            pulse.name, f"{gen_ch}_flux_{samples_digest(i_vals)}"
        )
        if new_envelope:
            self.add_envelope(ch=gen_ch, name=envelope_name, idata=i_vals, qdata=q_vals)
        self.add_pulse(
            ch=gen_ch,
            name=self.pulse_name(pulse),
            style="arb",
            envelope=envelope_name,
            freq=0,
            phase=0,
            gain=1.0,  # amplitude already encoded in i_vals
            outsel="input",
            stdysel="last",  # stay at the sweetspot after the pulse ends
        )

    def execute_flux_pulse(self, pulse: Pulse):
        """Fire a pre-registered flux pulse (_register_flux_pulse must be called first)."""
        name = self.pulse_name(pulse)
        self.pulse(ch=pulse.dac, name=name, t="auto")
        if name in self.const_flux_pulses:
            self.pulse(ch=pulse.dac, name=f"flux_return_{name}", t="auto")

    def declare_nqz_flux(self):
        """Declare nqz = 1 for used flux channel."""
        for qubit in self.qubits:
            if qubit.dac is not None:
                flux_ch = qubit.dac
                if not self.firmware.gens[flux_ch].is_mux:
                    self.declare_gen(flux_ch, nqz=1)

    def declare_gen_and_ro(self, sequence: List[Pulse]):
        """Declare all generators and readout frequencies.

        Declares drives, fluxes and readout (mux or not) and readout freq.
        """
        # declare generators first
        # for simplicity, we assume that there it is axis_signal_gen_v6 or axis_sg_int4_v2 (no mux)
        self.batch_declare_gen([pulse for pulse in sequence if pulse.type == "drive"])

        self.declare_nqz_flux()
        self.declare_gen_mux_ro()
        self.batch_declare_gen(
            [
                pulse
                for pulse in sequence
                if pulse.type == "readout" and not self.is_mux_gen(pulse.dac)
            ]
        )
        self.declare_readout_freq()
        self.register_conditionals()
