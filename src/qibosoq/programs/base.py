"""Base program used by qibosoq to execute sequences and sweeps."""

import logging
from abc import abstractmethod
from dataclasses import asdict
from typing import Dict, List, Optional, Sequence, Set, Tuple, Union

import numpy as np
from qick import QickProgram, QickSoc
from qick.asm_v2 import AveragerProgramV2, QickParam, QickSweep1D

import qibosoq.configuration as qibosoq_cfg
from qibosoq.components.base import Config, Qubit
from qibosoq.components.pulses import (
    Arbitrary,
    Conditional,
    Drag,
    Element,
    FlatTop,
    Gaussian,
    Hann,
    Measurement,
    Pulse,
    Rectangular,
    SequenceItem,
    flatten_sequence,
)
from qibosoq.firmware import Firmware

logger = logging.getLogger(qibosoq_cfg.MAIN_LOGGER_NAME)

READOUT_PHASE_SIGN = 1
"""Sign of the readout phase that rotates the acquired values by ``+phase``.

Measured on a ZCU216 (dynamic readout): a readout phase ``+angle`` rotates the
acquired values by ``+angle``.
"""

FEEDBACK_SLACK = 0.2
"""Time (us) for the tProc to read a result and branch, before playing a branch.

Measured on a ZCU216: with 0.05 us the next pulses are played late.
"""

THRESHOLD_REGISTER = "conditional_threshold"
"""tProc register holding the raw threshold of a conditional."""

MAX_WEIGHT = 2**15 - 2
"""Largest weight of a weighted buffer, which qick uses as weight 1."""

WEIGHTED_BUFFER_GAIN = -1j * MAX_WEIGHT / 2**16
"""Gain of the weighted buffer with weight 1, measured on hardware.

In ``axis_weighted_buffer`` (1.2, 1.3), the matched filter takes the upper 16
bits as I while qick puts I in the lower ones (-j), and keeps bits 31..16 of
the products with the weights (1/2).
"""


def check_not_mux(firmware: Firmware, pulse: Pulse):
    """Raise if a pulse that is not a multiplexed readout targets a mux generator.

    A mux generator only plays the readout tones declared with it.
    """
    if firmware.gens[pulse.dac].is_mux:
        raise ValueError(
            f"Generator {pulse.dac} is multiplexed and only plays readout pulses, "
            f"but got a {pulse.type} pulse ({pulse.name})."
        )


def mux_centre(freqs: List[float]) -> float:
    """Return the mixer frequency centring the tones of a mux generator (MHz)."""
    return (min(freqs) + max(freqs)) / 2


def mux_tone(readout: Pulse, has_phase: bool) -> Tuple[int, float, float, float]:
    """Return the settings of the mux tone playing ``readout``.

    The phase is ignored by generators without tone phases.
    """
    phase = readout.relative_phase if has_phase else 0
    return (readout.adc, readout.frequency, readout.amplitude, phase)


def param_extremes(param) -> Tuple[float, float]:
    """Return the smallest and largest values of a (possibly swept) parameter."""
    if not isinstance(param, QickParam):
        return float(param), float(param)
    spans = list(param.spans.values())
    return (
        param.start + sum(min(span, 0) for span in spans),
        param.start + sum(max(span, 0) for span in spans),
    )


def resample_envelope(values, n_samples: int) -> np.ndarray:
    """Linearly resample envelope samples to ``n_samples`` points.

    qibolab samples arbitrary envelopes at its own rate, while the DAC plays
    ``samps_per_clk`` samples per fabric cycle. Each sample is taken at the
    centre of its time bin, so both ends of the envelope are kept.
    """
    values = np.asarray(values, dtype=float)
    if len(values) == n_samples:
        return values
    old_times = (np.arange(len(values)) + 0.5) / len(values)
    new_times = (np.arange(n_samples) + 0.5) / n_samples
    return np.interp(new_times, old_times, values)


def join_rounds(rounds: List[Tuple[list, list]]) -> Tuple[list, list]:
    """Join the single shots (i, q) of several rounds, along the shots axis.

    The shots are the last axis of the values of each readout channel.
    """
    joined = tuple(
        [
            np.concatenate([values[part][ch] for values in rounds], axis=-1).tolist()
            for ch in range(len(rounds[0][part]))
        ]
        for part in range(2)
    )
    return joined[0], joined[1]


class BaseProgram(QickProgram):
    """Abstract class for QickPrograms."""

    def __init__(
        self, soc: QickSoc, qpcfg: Config, sequence: List[Element], qubits: List[Qubit]
    ):
        """In this function we define the most important settings.

        In detail:
            * max_gain, ro_time_of_flight, max_sampling_rate, reps are imported from
              qpcfg (runcard settings)
            * relaxdelay (for each execution) is taken from qpcfg (runcard)
            * syncdelay (for each measurement) is defined explicitly
            * wait_initialize is defined explicitly
            * super.__init__ (this will init AveragerProgram or RAveragerProgram)
        """
        self.soc = soc
        self.soccfg = soc  # this is used by qick
        self.firmware = Firmware.from_soccfg(soc)

        self.sequence = sequence
        self.pulse_sequence = [elem for elem in sequence if isinstance(elem, Pulse)]
        self.qubits = qubits

        # general settings
        self.ro_time_of_flight = qpcfg.ro_time_of_flight

        # mux settings: tProc v1 programs multiplex all the readouts if the
        # board has a mux generator
        self.is_mux = self.firmware.has_mux_gens
        self.readouts_per_experiment = len(
            [elem for elem in self.sequence if elem.type == "readout"]
        )

        # Convert delays into generic clock cycles
        self.relax_delay = self.us2cycles(qpcfg.relaxation_time)
        self.rounds = qpcfg.rounds
        self.syncdelay = self.us2cycles(0)
        self.wait_initialize = self.us2cycles(2.0)

        self.pulses_registered = False
        self.registered_waveforms: Dict[int, List] = {}
        for pulse in self.pulse_sequence:
            if pulse.dac not in self.registered_waveforms:
                self.registered_waveforms[pulse.dac] = []

        if self.is_mux:
            self.multi_ro_pulses = self.group_mux_ro()
            self.readouts_per_experiment = len(self.multi_ro_pulses)

        # pylint: disable-next=too-many-function-args
        super().__init__(soc, asdict(qpcfg))

    def declare_nqz_zones(self, pulse_sequence: List[Pulse]):
        """Declare nqz zone (1-2) for a given PulseSequence.

        Args:
            pulse_sequence (PulseSequence): pulse_sequence of pulses to consider
        """
        ch_already_declared = []
        for pulse in pulse_sequence:
            freq = pulse.frequency
            gen_ch = pulse.dac

            if gen_ch not in ch_already_declared:
                ch_already_declared.append(gen_ch)
                check_not_mux(self.firmware, pulse)
                sampling_rate = self.soccfg["gens"][gen_ch]["fs"]
                zone = 1 if freq < sampling_rate / 2 else 2
                self.declare_gen(gen_ch, nqz=zone)

    def readouts_by_adc(self) -> List[Element]:
        """Return the readouts sorted by ADC, keeping the sequence order per ADC.

        Results come back in the order the readouts are declared, and qibolab
        expects them in ascending ADC number.
        """
        readouts = [elem for elem in self.sequence if elem.type == "readout"]
        return sorted(readouts, key=lambda readout: readout.adc)

    def declare_readout_freq(self):
        """Declare ADCs downconversion frequencies."""
        adc_ch_already_declared = []
        for readout in self.readouts_by_adc():
            adc_ch = readout.adc
            ro_ch = readout.dac
            if adc_ch not in adc_ch_already_declared:
                adc_ch_already_declared.append(adc_ch)
                # Convert acquisition length into ADC clock cycles
                length = self.soc.us2cycles(readout.duration, ro_ch=adc_ch)

                freq = readout.frequency
                # tProc v1 frequencies are relative to the generator mixer,
                # which qick adds back to the down-conversion frequency
                gen_cfg = self.gen_chs.get(ro_ch, {})
                if "mixer_freq" in gen_cfg:
                    freq -= gen_cfg["mixer_freq"]["rounded"]

                # in declare_readout frequency in MHz
                self.declare_readout(ch=adc_ch, length=length, freq=freq, gen_ch=ro_ch)

    def add_pulse_to_register(self, pulse: Pulse):
        """Call the set_pulse_registers function, needed before firing a pulse.

        Args:
            pulse (Pulse): pulse object to load in the register
        """
        gen_ch = pulse.dac
        max_gain = int(self.soccfg["gens"][gen_ch]["maxv"])
        max_envelope = self.soccfg.get_maxv(gen_ch)

        # assign gain parameter
        gain = int(pulse.amplitude * max_gain)
        phase = self.deg2reg(pulse.relative_phase, gen_ch=gen_ch)

        # pulse freq converted with frequency matching
        freq = self.soc.freq2reg(pulse.frequency, gen_ch=gen_ch, ro_ch=pulse.adc)

        # pulse length converted with DAC CLK
        us_length = pulse.duration
        # Convert pulse length into DAC clock cycles
        soc_length = self.soc.us2cycles(us_length, gen_ch=gen_ch)
        n_samples = soc_length * self.soccfg["gens"][gen_ch]["samps_per_clk"]

        name = pulse.waveform_name

        if name is not None and name not in self.registered_waveforms[gen_ch]:
            if isinstance(pulse, Gaussian):
                sigma = (soc_length / pulse.rel_sigma) * np.sqrt(2)
                self.add_gauss(ch=gen_ch, name=name, sigma=sigma, length=soc_length)
            elif isinstance(pulse, FlatTop):
                soc_length /= 2  # required for unknown reasons
                sigma = (soc_length / pulse.rel_sigma) * np.sqrt(2)
                self.add_gauss(ch=gen_ch, name=name, sigma=sigma, length=soc_length)
            elif isinstance(pulse, Drag):
                try:
                    # For the standard distributed QICK firmware the parameter is in cfg
                    samps_per_clk = self.soccfg["gens"][gen_ch]["samps_per_clk"]
                except:
                    # Otherwise consider full speed DAC, therefore 16 samples
                    samps_per_clk = 16
                delta = -samps_per_clk * self.soccfg["gens"][gen_ch]["f_fabric"] / 2
                sigma = (soc_length / pulse.rel_sigma) * np.sqrt(2)
                self.add_DRAG(
                    ch=gen_ch,
                    name=name,
                    sigma=sigma,
                    delta=delta,
                    alpha=pulse.beta,
                    length=soc_length,
                )

            elif isinstance(pulse, Hann):
                self.add_pulse(gen_ch, name, pulse.i_values(n_samples, max_envelope))
            elif isinstance(pulse, Arbitrary):
                # qibolab sends envelopes normalized to 1, qick wants DAC units
                self.add_pulse(
                    gen_ch,
                    name,
                    resample_envelope(pulse.i_values, n_samples) * max_envelope,
                    resample_envelope(pulse.q_values, n_samples) * max_envelope,
                )
            self.registered_waveforms[gen_ch].append(name)

        args = {"waveform": name} if name is not None else {}
        if isinstance(pulse, (Rectangular, FlatTop)):
            args["length"] = soc_length

        self.set_pulse_registers(
            ch=gen_ch,
            style=pulse.style,
            freq=freq,
            phase=phase,
            gain=gain,
            **args,
        )

    def execute_drive_pulse(self, pulse: Pulse, last_pulse_registered: Dict):
        """Register a drive pulse if needed, then trigger the respective DAC.

        A pulse gets register if:
        - it didn't happen in `initialize` (`self.pulses_registered` is False)
        - it is not identical to the last pulse registered

        """
        if not self.pulses_registered and (
            pulse.dac not in last_pulse_registered
            or pulse != last_pulse_registered[pulse.dac]
        ):
            self.add_pulse_to_register(pulse)
            last_pulse_registered[pulse.dac] = pulse

        self.pulse(ch=pulse.dac, t="auto")

    def execute_readout_pulse(
        self,
        elem: Element,
        muxed_pulses_executed: List[Element],
        muxed_ro_executed_indexes: List[int],
    ):
        """Register a readout pulse and perform a measurement."""
        adcs = []
        if self.is_mux:
            if elem in muxed_pulses_executed:
                return

            idx_mux = next(
                idx
                for idx, mux_time in enumerate(self.multi_ro_pulses)
                if elem in mux_time
            )
            self.add_muxed_readout_to_register(self.multi_ro_pulses[idx_mux])
            muxed_ro_executed_indexes.append(idx_mux)
            for ro_pulse in self.multi_ro_pulses[idx_mux]:
                adcs.append(ro_pulse.adc)
                muxed_pulses_executed.append(ro_pulse)
        else:
            if not self.pulses_registered and isinstance(elem, Pulse):
                self.add_pulse_to_register(elem)
            adcs = [elem.adc]

        if isinstance(elem, Pulse):  #
            self.measure(
                pulse_ch=elem.dac,
                adcs=adcs,
                adc_trig_offset=self.ro_time_of_flight,
                wait=False,
                syncdelay=self.syncdelay,
            )
        elif isinstance(elem, Measurement):
            self.trigger(adcs, adc_trig_offset=self.ro_time_of_flight)
            if self.syncdelay is not None:
                if self.syncdelay == 0:
                    return
                self.sync_all(self.syncdelay)

    def perform_experiment(
        self,
        soc: QickSoc,
        average: bool = False,
    ) -> List[List]:
        """Call the acquire function, executing the experiment.

        The acquire function is coded in `qick.AveragerProgram` or `qick.NDAveragerProgram`

        Args:
            average (bool): if true return averaged res, otherwise single shots
        """
        if self.readouts_per_experiment == 0:
            raise RuntimeError("At least an acquisition is required.")

        reads = self.readouts_per_experiment if self.is_mux else None

        if not average:
            # qick keeps the shots of the last round only: one round per acquire
            rounds = self.rounds
            self.rounds = 1
            shots = []
            try:
                for _ in range(rounds):
                    self.acquire(  # pylint: disable=E1123,E1120
                        soc, progress=False, readouts_per_experiment=reads
                    )
                    shots.append(self.collect_shots())
            finally:
                self.rounds = rounds
            return list(join_rounds(shots))

        _ = self.acquire(  # pylint: disable=E1123,E1120
            soc,
            progress=False,
            readouts_per_experiment=reads,
        )
        rounds_buf = self.rounds_buf
        avg = [
            np.moveaxis(
                np.mean([round_d[i] for round_d in rounds_buf], axis=0), -1, 0
            ).tolist()
            for i in range(len(self.ro_chs))
        ]
        return [list(x) for x in zip(*avg)]

    def collect_shots(self) -> Tuple[List, List]:
        """Read the internal buffers and returns single shots (i,q)."""
        adcs = []  # list of adcs per readouts (not unique values)
        lengths = []  # length of readouts (only one per adcs)
        for elem in self.readouts_by_adc():
            adc_ch = elem.adc
            if adc_ch not in adcs:
                # Convert acquisition length into ADC clock cycles
                lengths.append(self.soc.us2cycles(elem.duration, ro_ch=adc_ch))
            adcs.append(adc_ch)

        _, adc_count = np.unique(adcs, return_counts=True)
        tot = []

        for idx, count in enumerate(adc_count.astype(int)):
            # (shots, *sweeps, readouts, 2) -> (2, readouts, *sweeps, shots)
            stacked = np.moveaxis(self.acc_buf[idx], [-1, -2, 0], [0, 1, -1])
            stacked = stacked / lengths[idx]
            if hasattr(self, "sweep_axes"):
                # (adc_channels, number_of_readouts, number_of_points, number_of_shots)
                shape = (
                    2,
                    count,
                    int(np.prod(self.sweep_axes)),
                    self.reps,
                )  # type: Union[Tuple[int, int, int], Tuple[int, int, int, int]]
            else:
                # if we are not doing sweepers
                # (adc_channels, number_of_readouts, number_of_shots)
                shape = (2, count, self.reps)
            tot.append(stacked.reshape(shape).tolist())

        return tuple(list(x) for x in zip(*tot))  # type: ignore

    def declare_gen_mux_ro(self):
        """Declare nqz zone for multiplexed readout."""
        adc_ch_added = []

        mux_freqs = []
        mux_gains = []

        ro_ch = None
        for pulse in (pulse for pulse in self.sequence if pulse.type == "readout"):
            if not isinstance(pulse, Pulse):
                continue
            adc_ch = pulse.adc
            ro_ch = pulse.dac

            if adc_ch not in adc_ch_added:
                adc_ch_added.append(adc_ch)
                mux_freqs.append(pulse.frequency)
                mux_gains.append(pulse.amplitude)

        if ro_ch is None:
            return

        gen = self.soccfg["gens"][ro_ch]
        # the tones are DDS offsets from the mixer (relative in tProc v1)
        centre = mux_centre(mux_freqs) if gen["has_mixer"] else mux_freqs[0]
        zone = 1 if centre < gen["fs"] / 2 else 2
        mixer_freq = 0
        if gen["has_mixer"]:
            # the tones are offsets from the mixer as qick will round it
            mixer_freq = self.soccfg.calc_mixer_freq(
                ro_ch, centre, zone, adc_ch_added[0]
            )["rounded"]
        self.declare_gen(
            ch=ro_ch,
            nqz=zone,
            mixer_freq=mixer_freq,
            mux_freqs=[freq - mixer_freq for freq in mux_freqs],
            mux_gains=mux_gains,
            ro_ch=adc_ch_added[0],
        )

    def add_muxed_readout_to_register(self, ro_pulses: List[Rectangular]):
        """Register multiplexed pulse before firing it."""
        # readout amplitude gets divided by len(mask), we are here fixing the values
        mask = [0, 1, 2]

        pulse = ro_pulses[0]
        gen_ch = pulse.dac
        # Convert pulse length into DAC clock cycles
        length = self.soc.us2cycles(pulse.duration, gen_ch=gen_ch)

        if pulse.shape != "rectangular":
            raise TypeError("Only rectangular pulses can be multiplexed")

        self.set_pulse_registers(ch=gen_ch, style="const", length=length, mask=mask)

    def group_mux_ro(self) -> list:
        """Create a list containing readout pulses grouped by start time.

        Example of list:
        [[pulse1, pulse2], [pulse3]]

        Readout pulses are considered to be correctly organized.
        """
        mux_list: List[List[Element]] = []
        group: List[Element] = []

        for pulse in self.sequence:
            readout = pulse.type == "readout"
            if (not readout) or pulse.start_delay != 0:
                if len(group) > 0:
                    mux_list.append(group)
                    group = []

            if readout:
                group.append(pulse)

        if len(group) > 0:
            mux_list.append(group)

        # check that all the readout pulses share the same duration
        for group in mux_list:
            durations = {pulse.duration for pulse in group}
            if len(durations) > 1:
                raise RuntimeError(
                    f"Muxed readout pulses must share same duration.: {mux_list}"
                )
        return mux_list

    @abstractmethod
    def initialize(self):
        """Abstract initialization."""
        raise NotImplementedError


class BaseProgramV2(AveragerProgramV2):
    """Abstract class for tProc v2 QickPrograms."""

    def __init__(
        self,
        soc: QickSoc,
        qpcfg: Config,
        sequence: Sequence[SequenceItem],
        qubits: List[Qubit],
        *,
        weights: Optional[Dict[int, np.ndarray]] = None,
        **kwargs,
    ):
        """Set up qibosoq for tProc v2.

        Extracts channel mappings and configurations.
        ``weights`` maps an ADC to the complex weights of its weighted buffer.
        """
        self.soc = soc
        self.soccfg = soc  # this is used by qick
        self.firmware = Firmware.from_soccfg(soc)
        # the pulses of the conditional branches come after the played elements
        self.sequence, self.conditionals = flatten_sequence(sequence)
        self.played = len(sequence)
        for elem in self.sequence:
            if elem.start_delay < 0:
                raise ValueError(
                    f"Negative start_delay ({elem.start_delay} us) of {elem.type} "
                    "element: tProc v2 programs cannot go back in time."
                )
        for conditional in self.conditionals.values():
            self.validate_conditional(conditional)
        self.feedback_latency = qpcfg.feedback_latency
        self.pulse_sequence = [
            elem for elem in self.sequence if isinstance(elem, Pulse)
        ]
        self.element_index = {id(elem): idx for idx, elem in enumerate(self.sequence)}
        self.qubits = qubits
        self.weights = weights or {}
        # ro_time_of_flight is given in tProc ticks, v2 schedules in us
        self.ro_time_of_flight = soc.cycles2us(qpcfg.ro_time_of_flight)
        self.rounds = qpcfg.rounds

        self.readouts_per_experiment = len(
            [elem for elem in self.sequence if elem.type == "readout"]
        ) + sum(c.repeat - 1 for c in self.conditionals.values())
        # {adc: rotation of each of its reads}, for the conditional measurements
        self.read_rotations = self.conditional_rotations()

        self.pulses_registered = False
        # {envelope definition: envelope name}, see envelope_name
        self.envelope_names: Dict[str, str] = {}

        # {seq_idx: QickSweep1D} swept readout down-conversion frequencies.
        # Populated by sweep programs before declare_readout_freq so a
        # readout-frequency sweep also moves the demodulation frequency, not
        # just the DAC pulse.
        self.ro_freq_sweeps: Dict[int, QickSweep1D] = {}
        # {seq_idx: name} readout config sent before each dynamic readout
        self.readout_config_names: Dict[int, str] = {}
        # seq idx of the readouts whose config differs from the previous
        # readout on the same ADC, the only ones that send it
        self.readout_config_changes: Set[int] = set()

        # {qubit_idx: QickSweep1D} swept flux bias gains. Populated by sweep
        # programs so a bias sweep is registered/applied even when the qubit's
        # static bias is 0 (see FluxProgramV2._flux_qubits).
        self.bias_sweeps: Dict[int, QickSweep1D] = {}

        # mux settings: a readout is multiplexed if its generator is.
        # {dac: [first readout pulse of each tone]}, a tone index is its position
        self.mux_tones: Dict[int, List[Pulse]] = {}
        # {id(readout): group index} for the readouts in multi_ro_pulses
        self.mux_group_of: Dict[int, int] = {}
        # {id(readout): index of its tone in mux_tones}
        self.mux_tone_of: Dict[int, int] = {}
        self.multi_ro_pulses = self.group_mux_ro()
        # pulse name of each group in multi_ro_pulses
        self.mux_group_pulses: List[str] = []

        # Pass remaining arguments to AveragerProgramV2
        super().__init__(
            soc,
            reps=qpcfg.reps,
            final_delay=qpcfg.relaxation_time,
            final_wait=qpcfg.final_wait,
            initial_delay=qpcfg.initial_delay,
            reps_innermost=qpcfg.reps_innermost,
        )

    def pulse_name(self, pulse: Pulse) -> str:
        """Return a program-unique name for the pulse definition.

        qibolab can reuse a pulse id within a sequence (e.g. a duplicated rx90),
        while qick v2 needs unique pulse names. Envelopes are shared through
        ``envelope_name`` instead.
        """
        return f"{pulse.name}_{self.element_index[id(pulse)]}"

    def validate_conditional(self, conditional: Conditional):
        """Raise if a conditional cannot be played."""
        measurement = conditional.measurement
        if conditional.repeat < 1:
            raise ValueError("A conditional must repeat at least once.")
        if measurement.type != "readout" or measurement.adc is None:
            raise ValueError("The measurement of a conditional must be a readout.")
        if any(p.type != "drive" for p in conditional.if_one + conditional.if_zero):
            raise ValueError("Conditionals can only play drive pulses.")
        if self.is_mux_gen(measurement.dac):
            raise NotImplementedError("Conditionals on multiplexed readouts.")
        if self.is_static_readout(measurement.adc):
            raise NotImplementedError(
                "Conditionals need a readout configured by the tProc, "
                f"readout {measurement.adc} is configured by PYNQ."
            )
        if self.soccfg["readouts"][measurement.adc].get("tproc_ch") is None:
            raise NotImplementedError(
                f"Readout {measurement.adc} is not connected to the tProc."
            )

    def conditional_rotations(self) -> Dict[int, np.ndarray]:
        """Return the rotation back of each read of the ADCs with a conditional.

        The measurement of a conditional is acquired rotated by its angle.
        """
        angles: Dict[int, List[float]] = {}
        for elem in self.sequence[: self.played]:
            if elem.type != "readout" or elem.adc is None:
                continue
            conditional = self.conditionals.get(id(elem))
            if conditional is None:
                angles.setdefault(elem.adc, []).append(0.0)
            else:
                angles.setdefault(elem.adc, []).extend(
                    [conditional.angle] * conditional.repeat
                )
        return {
            adc: np.exp(-1j * np.array(values))
            for adc, values in angles.items()
            if any(values)
        }

    def rotate_back(self, ch: int, data: np.ndarray, reads_axis: int) -> np.ndarray:
        """Undo the rotation of the conditional measurements in (..., 2) I/Q values."""
        if ch not in self.read_rotations:
            return data
        # the I/Q axis is the last one, the others are those of the values
        shape = [1] * (data.ndim - 1)
        shape[reads_axis % data.ndim] = -1
        values = np.asarray(data, dtype=float) @ np.array([1, 1j])
        values = values * self.read_rotations[ch].reshape(shape)
        return np.stack([values.real, values.imag], axis=-1)

    def raw_value(self, ch: int, value: complex) -> Tuple[float, float]:
        """Return the raw (I, Q) sums that are returned as ``value``.

        It inverts the normalization of the results (offset, readout length and
        weighted buffer), before any rotation back. The tProc reads these sums.
        """
        length = self.ro_chs[ch]["length"]
        offset = self._ro_offset(ch, self.ro_chs[ch].get("ro_config"))
        if not self.firmware.readouts[ch].has_weights:
            raw = length * (value + offset * (1 + 1j))
        else:
            weights = self.ro_chs[ch].get("weights")
            weight = 1.0 + 0j
            if weights is not None:
                weight = complex(
                    ((weights[:, 0] + 1j * weights[:, 1]) / MAX_WEIGHT).mean()
                )
            raw = length * WEIGHTED_BUFFER_GAIN * (value + weight * offset * (1 + 1j))
        return raw.real, raw.imag

    def feedback_test(self, ch: int, threshold: float) -> Tuple[str, int, str]:
        """Return the component, raw threshold and test of read_and_jump.

        The test is true, and the program jumps to the zero branch, when the
        returned value would not be above ``threshold`` along I. The raw sums
        depend linearly on the returned value: only one component depends on
        its real part (the weighted buffer swaps I and Q).
        """
        origin = complex(*self.raw_value(ch, 0j))
        slope = complex(*self.raw_value(ch, 1 + 0j)) - origin
        if abs(slope.imag) < abs(slope.real):
            component, coefficient, intercept = "I", slope.real, origin.real
        else:
            component, coefficient, intercept = "Q", slope.imag, origin.imag
        raw = coefficient * threshold + intercept
        if coefficient > 0:
            # one when the sum is > raw
            return component, int(np.floor(raw)) + 1, "<"
        # one when the sum is < raw
        return component, int(np.ceil(raw)), ">="

    def envelope_name(self, base: str, definition: str) -> Tuple[str, bool]:
        """Return the envelope name for a definition, and whether it is new.

        Pulses with the same definition share one envelope in waveform memory.
        A pulse id can come with different envelopes (qibolab keeps the id when
        replacing amplitude or duration), so the first envelope is named
        ``base`` and the following ones get a numbered suffix.
        """
        if definition in self.envelope_names:
            return self.envelope_names[definition], False
        taken = set(self.envelope_names.values())
        name, count = base, 0
        while name in taken:
            count += 1
            name = f"{base}_{count}"
        self.envelope_names[definition] = name
        return name, True

    def send_readout_config(self, readout: Element):
        """Send the readout config of ``readout``, if its ADC needs a new one.

        An unchanged config is not sent.
        """
        idx = self.element_index[id(readout)]
        if idx in self.readout_config_changes:
            self.send_readoutconfig(
                ch=readout.adc,
                name=self.readout_config_names[idx],
                t=self.readout_config_time(idx),
            )

    def readout_config_time(self, idx: int) -> float:
        """Return when to send the config of a readout (us, from its start).

        The readout applies a new config a few hundred ns after it is sent
        (about 340 ns on the ZCU216): sent with the trigger, the start of the
        acquisition would be down-converted with the previous config. So it is
        sent with the readout pulse, a time of flight before the trigger, as in
        the qick examples, unless the previous acquisition on the same ADC is
        still running: then it is sent when that ends, at most with the trigger.
        With a swept delay in between, it is sent with the trigger.
        """
        adc = self.sequence[idx].adc
        gap = 0.0
        for prev in range(idx, 0, -1):
            delay = self.sequence[prev].start_delay
            if not isinstance(delay, (int, float)):
                return self.ro_time_of_flight
            gap += delay
            elem = self.sequence[prev - 1]
            if id(elem) in self.conditionals:
                # a conditional waits for the end of every acquisition
                return 0.0
            if elem.type == "readout" and elem.adc == adc:
                end = self.ro_time_of_flight + elem.duration - gap
                return min(max(end, 0.0), self.ro_time_of_flight)
        return 0.0

    def is_mux_gen(self, gen_ch: int) -> bool:
        """Return whether a generator is multiplexed (plays several tones)."""
        return self.firmware.gens[gen_ch].is_mux

    def is_static_readout(self, adc_ch: int) -> bool:
        """Return whether a readout is configured by PYNQ, not by the tProc.

        Static readouts (e.g. PFB readouts) take their frequency in
        declare_readout, fixed per program.
        """
        return not self.firmware.readouts[adc_ch].tproc_controlled

    def declare_nqz_zones(self, pulse_sequence: List[Pulse]):
        """Declare nqz zone (1-2) for a given PulseSequence.

        Args:
            pulse_sequence (PulseSequence): grouped pulse_sequence of gen_ch to consider
        """
        if not pulse_sequence:
            return
        zone = 0
        gen_ch = None
        freq = None
        for pulse in pulse_sequence:
            freq = pulse.frequency
            gen_ch = pulse.dac

            # calculate zone for the current pulse
            sampling_rate = self.soccfg["gens"][gen_ch]["fs"]
            cur_zone = 1 if freq < sampling_rate / 2 else 2
            if zone == 0:
                zone = cur_zone
            elif zone != cur_zone:
                raise ValueError(
                    f"All pulses in the sequence must belong to the same nqz zone. Found zones 1 and 2 for gen_ch {gen_ch} with frequencies {freq} and sampling rate {sampling_rate}."
                )
        if self.soccfg["gens"][gen_ch]["has_mixer"]:
            self.declare_gen(gen_ch, nqz=zone, mixer_freq=freq)
        else:
            self.declare_gen(gen_ch, nqz=zone)

    def batch_declare_gen(self, pulse_sequence: List[Pulse]):
        """Declare generators for all PulseSequence, one nqz zone per generator."""
        # collate pulses by gen_ch
        ch_to_pulses: Dict[int, List[Pulse]] = {}
        for pulse in pulse_sequence:
            ch_to_pulses.setdefault(pulse.dac, []).append(pulse)

        for pulses in ch_to_pulses.values():
            check_not_mux(self.firmware, pulses[0])
            self.declare_nqz_zones(pulses)

    def declare_readout_freq(self):
        """Declare the readouts and their down-conversion frequencies.

        Each ADC has a single acquisition window per program. Dynamic readouts
        get one readout config per distinct frequency, sent before each
        acquisition. Static readouts take the frequency at declaration.
        """
        configs: Dict[tuple, str] = {}
        last_config: Dict[int, str] = {}
        # results come back in declaration order, qibolab expects ascending ADCs
        readouts = [
            (idx, elem)
            for idx, elem in enumerate(self.sequence)
            if elem.type == "readout"
        ]
        # a Measurement has no pulse, a static ADC is matched to the DAC of
        # its readout pulse
        pulse_dacs: Dict[int, int] = {}
        for _, readout in readouts:
            if isinstance(readout, Pulse):
                pulse_dacs.setdefault(readout.adc, readout.dac)
        for idx, readout in sorted(readouts, key=lambda item: item[1].adc):
            adc_ch = readout.adc
            static = self.is_static_readout(adc_ch)
            ro_gen_ch = readout.dac
            if static and not isinstance(readout, Pulse):
                ro_gen_ch = pulse_dacs.get(adc_ch, readout.dac)

            if adc_ch in self.ro_chs:
                declared = self.ro_chs[adc_ch]
                length = self.us2cycles(ro_ch=adc_ch, us=readout.duration)
                if declared["length"] != length:
                    raise ValueError(
                        f"Readouts on ADC {adc_ch} must share the same duration."
                    )
                if static and (declared["freq"], declared["gen_ch"]) != (
                    readout.frequency,
                    ro_gen_ch,
                ):
                    raise ValueError(
                        f"Readout {adc_ch} is configured at declaration (static), "
                        "all its readouts must share the same frequency and DAC."
                    )
            elif static:
                self.declare_readout(
                    ch=adc_ch,
                    length=readout.duration,
                    freq=readout.frequency,
                    gen_ch=ro_gen_ch,
                    weights=self.readout_weights(adc_ch, readout.duration),
                )
            else:
                # frequency and generator are set by the readout config
                self.declare_readout(
                    ch=adc_ch,
                    length=readout.duration,
                    weights=self.readout_weights(adc_ch, readout.duration),
                )

            if static:
                continue

            # Measurement-only readouts may not have a pulse on this DAC,
            # but add_readoutconfig still requires a valid generator mapping.
            if ro_gen_ch not in self.gen_chs:
                sampling_rate = self.soccfg["gens"][ro_gen_ch]["fs"]
                zone = 1 if readout.frequency < sampling_rate / 2 else 2
                if self.soccfg["gens"][ro_gen_ch]["has_mixer"]:
                    self.declare_gen(ro_gen_ch, nqz=zone, mixer_freq=readout.frequency)
                else:
                    self.declare_gen(ro_gen_ch, nqz=zone)

            # a conditional rotates its measurement to threshold along I
            phase: Dict[str, float] = {}
            conditional = self.conditionals.get(id(readout))
            if conditional is not None and conditional.angle != 0:
                phase["phase"] = READOUT_PHASE_SIGN * float(
                    np.degrees(conditional.angle)
                )
            key: tuple = (adc_ch, ro_gen_ch, readout.frequency, phase.get("phase"))
            if idx in self.ro_freq_sweeps:
                key = ("sweep", idx)
            if key not in configs:
                configs[key] = f"readout_{adc_ch}_ro_{len(configs)}"
                self.add_readoutconfig(
                    ch=adc_ch,
                    name=configs[key],
                    freq=self.ro_freq_sweeps.get(idx, readout.frequency),
                    gen_ch=ro_gen_ch,
                    **phase,
                )
            self.readout_config_names[idx] = configs[key]
            # sorting by ADC keeps the sequence order of each ADC's readouts
            if last_config.get(adc_ch) != configs[key]:
                self.readout_config_changes.add(idx)
            last_config[adc_ch] = configs[key]

        for adc_ch in self.weights:
            if adc_ch not in self.ro_chs:
                raise ValueError(
                    f"Weights were sent, but there is no readout on ADC {adc_ch}."
                )

    def readout_weights(self, adc_ch: int, duration: float) -> Optional[np.ndarray]:
        """Return the int16 (I, Q) weights to declare with a readout.

        The weights are resampled to the readout length. A weighted buffer
        holds at most ``wgt_maxlen`` weights: the samples after them would
        use stale weights, so longer readouts are rejected. Without weights,
        qick loads weights equal to 1.
        """
        weights = self.weights.get(adc_ch)
        readout = self.firmware.readouts[adc_ch]
        if not readout.has_weights:
            if weights is not None:
                raise ValueError(
                    f"Readout {adc_ch} has no weighted buffer, it cannot take weights."
                )
            return None

        length = self.us2cycles(ro_ch=adc_ch, us=duration)
        if length > readout.wgt_maxlen:
            raise ValueError(
                f"Readout {adc_ch} lasts {length} samples, but its weighted buffer "
                f"holds at most {readout.wgt_maxlen} weights."
            )
        if weights is None:
            return None
        if max(np.abs(weights.real).max(), np.abs(weights.imag).max()) > 1:
            raise ValueError(
                f"The I and Q weights of readout {adc_ch} must be between -1 and 1."
            )
        i_vals = resample_envelope(weights.real, length)
        q_vals = resample_envelope(weights.imag, length)
        return np.round(np.stack([i_vals, q_vals], axis=-1) * MAX_WEIGHT).astype(
            np.int16
        )

    def correct_weighted(self, ch: int, data: np.ndarray, per_sample: bool = False):
        """Turn the (..., 2) I/Q values of a weighted buffer into ``w * x``.

        The weighted buffer reads I and Q swapped and drops 16 bits of the
        product of the samples with the weights, so it returns
        ``WEIGHTED_BUFFER_GAIN * w * x`` (measured on hardware, qick does not
        correct it). This holds also without weights, with qick's defaults.
        qick also removes the IQ offset of the readout as if the gain and
        the weights were 1.

        ``per_sample`` is for decimated traces, where sample ``k`` has weight
        ``w[k]``. Otherwise the values are averages over the readout, with
        weight ``mean(w)``. Values of unweighted buffers are returned as they are.
        """
        if not self.firmware.readouts[ch].has_weights:
            return data
        weights = self.ro_chs[ch].get("weights")
        weight: Union[complex, np.ndarray] = 1
        if weights is not None:
            per_weight = (weights[:, 0] + 1j * weights[:, 1]) / MAX_WEIGHT
            weight = per_weight if per_sample else complex(per_weight.mean())
        offset = self._ro_offset(ch, self.ro_chs[ch].get("ro_config")) * (1 + 1j)
        values = np.asarray(data, dtype=float) @ np.array([1, 1j])
        values = (values + offset) / WEIGHTED_BUFFER_GAIN - weight * offset
        return np.stack([values.real, values.imag], axis=-1)

    def correct_decimated(self, traces: List[np.ndarray]) -> List[np.ndarray]:
        """Correct the decimated traces of ``acquire_decimated``, one per readout."""
        return [
            self.correct_weighted(ch, trace, per_sample=True)
            for trace, ch in zip(traces, self.ro_chs)
        ]

    def execute_readout(self, readout: Element):
        """Schedule a v2 readout, with or without a DAC pulse.

        ``Measurement`` elements only trigger the ADC. Pulse readouts both
        trigger the ADC and play the corresponding DAC pulse.

        The reference time is already advanced by ``delay(start_delay)`` in
        the body loop, so events are scheduled relative to it (``t=0``). As
        in qibolab, start_delay counts from the start of the previous element,
        so the readout does not move the reference to its end.
        """
        self.send_readout_config(readout)
        self.trigger(ros=[readout.adc], t=self.ro_time_of_flight)
        if isinstance(readout, Pulse):
            self.pulse(ch=readout.dac, name=self.pulse_name(readout), t=0)

    def execute_conditional(self, conditional: Conditional):
        """Measure, then play the branch of the result, ``repeat`` times.

        The tProc waits for the result (``feedback_latency`` after the end of
        the acquisition), reads it and jumps. The branches start after it, at
        the same time, and the reference time moves past the longest one.
        Only the measurement sets these times: other readouts or pulses
        playing at the same time do not delay the decision.
        """
        measurement = conditional.measurement
        idx = self.element_index[id(measurement)]
        component, threshold, test = self.feedback_test(
            measurement.adc, conditional.threshold
        )
        one, zero, length = conditional.schedule()
        result = self.ro_time_of_flight + measurement.duration + self.feedback_latency
        for rep in range(conditional.repeat):
            if rep == 0:
                self.send_readout_config(measurement)
            self.trigger(ros=[measurement.adc], t=self.ro_time_of_flight)
            if isinstance(measurement, Pulse):
                self.pulse(ch=measurement.dac, name=self.pulse_name(measurement), t=0)
            self.wait(result)
            self.delay(result + FEEDBACK_SLACK)
            self.write_reg(THRESHOLD_REGISTER, threshold)
            zero_label = f"conditional_{idx}_{rep}_zero"
            end_label = f"conditional_{idx}_{rep}_end"
            self.read_and_jump(
                ro_ch=measurement.adc,
                component=component,
                threshold=THRESHOLD_REGISTER,
                test=test,
                label=zero_label,
            )
            for start, pulse in zip(one, conditional.if_one):
                self.pulse(ch=pulse.dac, name=self.pulse_name(pulse), t=start)
            self.jump(end_label)
            self.label(zero_label)
            for start, pulse in zip(zero, conditional.if_zero):
                self.pulse(ch=pulse.dac, name=self.pulse_name(pulse), t=start)
            self.label(end_label)
            self.delay(length)

    def register_conditionals(self):
        """Declare the register of the thresholds, if there is a conditional."""
        if self.conditionals:
            self.add_reg(THRESHOLD_REGISTER)

    def register_mux_readout_groups(self):
        """Register one mux pulse per readout group, enabling the group tones."""
        self.mux_group_pulses = []
        for group in self.multi_ro_pulses:
            dac = group[0].dac
            mask = sorted(self.mux_tone_of[id(readout)] for readout in group)
            name = f"mux_ro_{dac}_{'_'.join(str(idx) for idx in mask)}"
            if name not in self.pulses:
                self.add_pulse(
                    ch=dac,
                    name=name,
                    style="const",
                    length=group[0].duration,
                    mask=mask,
                )
            self.mux_group_pulses.append(name)

    def execute_mux_readout_group(self, group_idx: int):
        """Execute a grouped mux readout event.

        The reference time is already advanced by ``delay(start_delay)`` in
        the body loop, so events are scheduled relative to it (``t=0``).
        """
        group = self.multi_ro_pulses[group_idx]
        adcs = [readout.adc for readout in group]
        for readout in group:
            self.send_readout_config(readout)
        self.trigger(ros=adcs, t=self.ro_time_of_flight)
        self.pulse(ch=group[0].dac, name=self.mux_group_pulses[group_idx], t=0)

    def add_pulse_to_register(
        self, pulse: Pulse, freq=None, gain=None, phase=None, length=None
    ):
        """Register a drive pulse definition in the v2 pulse library.

        In v2 all durations/sigmas are in µs; phase is in degrees; gain is 0–1.
        Must be called from _initialize (before the repetition loop).

        Optional freq/gain/phase override the pulse's own values; pass
        QickSweep1D objects here to register a pulse with a swept parameter.
        A ``length`` override is only taken by rectangular pulses, the
        envelope of the others depends on their duration.
        """
        gen_ch = pulse.dac
        # envelope samples are limited to maxv * maxv_scale (0.9 on int4 gens)
        max_envelope = self.soccfg.get_maxv(gen_ch)
        envelope_name, new_envelope = None, False
        if pulse.waveform_name is not None:
            envelope_name, new_envelope = self.envelope_name(
                pulse.name + "_envelope", pulse.waveform_name
            )

        # add_envelope takes raw samples, the DAC plays samps_per_clk per cycle
        n_cycles = self.soc.us2cycles(pulse.duration, gen_ch=gen_ch)
        n_samples = n_cycles * self.soccfg["gens"][gen_ch]["samps_per_clk"]

        # Register the envelope shape (only once per definition)
        if new_envelope:
            if isinstance(pulse, Gaussian):
                # unlike asm_v1 (GAUSS_BUG), v2 takes the true standard deviation
                sigma = pulse.duration / pulse.rel_sigma
                self.add_gauss(
                    ch=gen_ch, name=envelope_name, sigma=sigma, length=pulse.duration
                )
            elif isinstance(pulse, FlatTop):
                # ramp = half the total duration; flat part = other half
                ramp_length = pulse.duration / 2
                sigma = ramp_length / pulse.rel_sigma
                self.add_gauss(
                    ch=gen_ch,
                    name=envelope_name,
                    sigma=sigma,
                    length=ramp_length,
                    even_length=True,
                )
            elif isinstance(pulse, Drag):
                delta = (
                    -self.soccfg["gens"][gen_ch]["samps_per_clk"]
                    * self.soccfg["gens"][gen_ch]["f_fabric"]
                    / 2
                )
                sigma = pulse.duration / pulse.rel_sigma
                self.add_DRAG(
                    ch=gen_ch,
                    name=envelope_name,
                    sigma=sigma,
                    delta=delta,
                    alpha=pulse.beta,
                    length=pulse.duration,
                )
            elif isinstance(pulse, Hann):
                self.add_envelope(
                    ch=gen_ch,
                    name=envelope_name,
                    idata=pulse.i_values(n_samples, max_envelope),
                )
            elif isinstance(pulse, Arbitrary):
                # qibolab sends envelopes normalized to 1, qick wants DAC units
                self.add_envelope(
                    ch=gen_ch,
                    name=envelope_name,
                    idata=resample_envelope(pulse.i_values, n_samples) * max_envelope,
                    qdata=resample_envelope(pulse.q_values, n_samples) * max_envelope,
                )

        # Register the pulse definition (freq/phase/gain in v2 native units;
        # caller may pass QickSweep1D objects via the optional override args)
        common = dict(
            freq=freq if freq is not None else pulse.frequency,
            phase=phase if phase is not None else pulse.relative_phase,
            gain=gain if gain is not None else pulse.amplitude,
        )
        if pulse.adc is not None:
            # match the generator frequency to the readout frequency grid
            common["ro_ch"] = pulse.adc
        pulse_name = self.pulse_name(pulse)
        if isinstance(pulse, Rectangular):
            self.add_pulse(
                ch=gen_ch,
                name=pulse_name,
                style="const",
                length=pulse.duration if length is None else length,
                **common,
            )
        elif isinstance(pulse, FlatTop):
            # 'flat_top' style: envelope is the Gaussian ramp, length is the flat part
            self.add_pulse(
                ch=gen_ch,
                name=pulse_name,
                style="flat_top",
                envelope=envelope_name,
                length=pulse.duration / 2,
                **common,
            )
        elif isinstance(pulse, (Gaussian, Drag, Hann, Arbitrary)):
            self.add_pulse(
                ch=gen_ch,
                name=pulse_name,
                style="arb",
                envelope=envelope_name,
                **common,
            )

    def group_mux_ro(self) -> List[List[Pulse]]:
        """Group the readout pulses played by multiplexed generators.

        A mux generator plays all its tones at once: consecutive readout pulses
        of the same mux generator, on different ADCs and with no delay in
        between, form one group played as a single pulse, e.g.
        [[pulse1, pulse2], [pulse3]]. The tones are fixed for the program, so
        each distinct (ADC, frequency, amplitude, phase) of a mux generator
        takes one of its tones.
        """
        mux_list: List[List[Pulse]] = []
        group: List[Pulse] = []
        for elem in self.sequence:
            if not (
                isinstance(elem, Pulse)
                and elem.type == "readout"
                and self.is_mux_gen(elem.dac)
            ):
                group = []
                continue
            if not isinstance(elem, Rectangular):
                raise TypeError("Only rectangular pulses can be multiplexed")
            has_phase = self.soccfg["gens"][elem.dac]["has_phase"]
            if elem.relative_phase != 0 and not has_phase:
                logger.warning(
                    "Multiplexed generator %d has no tone phases, the phase of %s "
                    "is ignored.",
                    elem.dac,
                    elem.name,
                )

            tones = self.mux_tones.setdefault(elem.dac, [])
            index = next(
                (
                    idx
                    for idx, tone in enumerate(tones)
                    if mux_tone(tone, has_phase) == mux_tone(elem, has_phase)
                ),
                None,
            )
            if index is None:
                n_tones = self.firmware.gens[elem.dac].n_tones
                if len(tones) == n_tones:
                    raise ValueError(
                        f"Multiplexed generator {elem.dac} supports {n_tones} tones, "
                        "one per distinct ADC, frequency, amplitude and phase "
                        "of its readouts."
                    )
                index = len(tones)
                tones.append(elem)
            self.mux_tone_of[id(elem)] = index

            if (
                group
                and group[0].dac == elem.dac
                and elem.start_delay == 0
                and all(readout.adc != elem.adc for readout in group)
            ):
                if elem.duration != group[0].duration:
                    raise RuntimeError(
                        f"Muxed readout pulses must share same duration.: {group}"
                    )
                group.append(elem)
            else:
                group = [elem]
                mux_list.append(group)
            self.mux_group_of[id(elem)] = len(mux_list) - 1
        return mux_list

    def declare_gen_mux_ro(self):
        """Declare the multiplexed generators with their readout tones."""
        for dac, tones in self.mux_tones.items():
            gen = self.soccfg["gens"][dac]
            freqs = [tone.frequency for tone in tones]
            # the tones are DDS offsets from the mixer, which can only reach
            # f_dds / 2 around it
            centre = mux_centre(freqs)
            zone = 1 if centre < gen["fs"] / 2 else 2
            extra = {"mixer_freq": centre} if gen["has_mixer"] else {}
            if gen["has_phase"]:
                extra["mux_phases"] = [tone.relative_phase for tone in tones]
            self.declare_gen(
                ch=dac,
                nqz=zone,
                mux_freqs=freqs,
                mux_gains=[tone.amplitude for tone in tones],
                ro_ch=tones[0].adc,
                **extra,
            )

    def perform_experiment(
        self,
        soc: QickSoc,
        average: bool = True,
    ) -> Tuple[list, list]:
        """Call acquire, executing the experiment (tProc v2 version).

        Args:
            average (bool): if true return averaged res, otherwise single shots

        Returns:
            (toti, totq): nested lists of I and Q values, one entry per
            readout channel, in the same layout as the tProc v1 programs.
            Averaged: (readouts, *sweeps) per channel.
            Single shots: (readouts, shots) per channel, or
            (readouts, sweep_points, shots) when sweeping.
        """
        # as in v1: qick's streamer needs at least one readout channel
        if self.readouts_per_experiment == 0:
            raise RuntimeError("At least an acquisition is required.")

        if not average:
            # qick keeps the shots of the last round only: one round per acquire
            shots = []
            for _ in range(self.rounds):
                self.acquire(soc, rounds=1, progress=False)
                shots.append(self.collect_shots())
            return join_rounds(shots)

        buf = self.acquire(soc, rounds=self.rounds, progress=False)

        # buf: list of arrays (one per readout channel).
        # Each array has shape (...sweep_dims..., 2) where [..., 0]=I, [..., 1]=Q.
        toti, totq = [], []
        for data, ch in zip(buf, self.ro_chs):
            data = self.correct_weighted(ch, np.array(data))
            # (reads, *sweeps, 2)
            data = self.rotate_back(ch, data, reads_axis=0)
            toti.append(data[..., 0].tolist())
            totq.append(data[..., 1].tolist())
        return toti, totq

    def collect_shots(self) -> Tuple[list, list]:
        """Return the single shots (i, q) of the last round, for each readout channel.

        Raw values are normalized as acquire() does for the averages.
        """
        toti, totq = [], []
        for raw, (ch, ro) in zip(self.get_raw(), self.ro_chs.items()):
            # (*loops, reads, 2), the reps loop is at avg_level
            shots = np.moveaxis(raw.astype(float), self.avg_level, -3)
            if not ro["edge_counting"]:
                shots = shots / ro["length"] - self._ro_offset(ch, ro.get("ro_config"))
                shots = self.correct_weighted(ch, shots)
                shots = self.rotate_back(ch, shots, reads_axis=-2)
            # -> (2, reads, *sweeps, reps)
            shots = np.moveaxis(shots, [-1, -2], [0, 1])
            if shots.ndim > 4:
                shots = shots.reshape(*shots.shape[:2], -1, shots.shape[-1])
            toti.append(shots[0].tolist())
            totq.append(shots[1].tolist())
        return toti, totq
