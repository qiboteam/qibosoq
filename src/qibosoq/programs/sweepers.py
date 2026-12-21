"""Program used by qibosoq to execute sweeps."""

import itertools
import logging
from dataclasses import replace
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from qick import QickSoc
from qick.asm_v2 import AveragerProgramV2, QickSweep1D

import qibosoq.configuration as qibosoq_cfg
from qibosoq.components.base import Config, Parameter, Qubit, Sweeper
from qibosoq.components.pulses import (
    Conditional,
    Element,
    Pulse,
    Rectangular,
    SequenceItem,
    flatten_sequence,
)
from qibosoq.firmware import Firmware
from qibosoq.programs.flux import FluxProgram, delay_tag

logger = logging.getLogger(qibosoq_cfg.MAIN_LOGGER_NAME)

SWEPT_ATTRIBUTES = {
    Parameter.FREQUENCY: "frequency",
    Parameter.AMPLITUDE: "amplitude",
    Parameter.RELATIVE_PHASE: "relative_phase",
    Parameter.DELAY: "start_delay",
    Parameter.DURATION: "duration",
}
"""Element attribute set by each parameter of a software sweeper."""


class ExecuteSweeps(FluxProgram, AveragerProgramV2):
    """Class to execute PulseSequences with parameter sweeps.

    Each Sweeper maps to one loop level via add_loop.  Swept pulse parameters
    (freq, gain, phase, delay) are passed as QickSweep1D objects to add_pulse /
    pulse(), which qick resolves into hardware loop instructions.
    """

    def __init__(
        self,
        soc: QickSoc,
        qpcfg: Config,
        sequence: Sequence[SequenceItem],
        qubits: List[Qubit],
        *sweepers: Sweeper,
        weights: Optional[Dict[int, np.ndarray]] = None,
    ):
        """Init function, stores sweepers before calling super.__init__."""
        self.sweepers = list(sweepers)
        super().__init__(soc, qpcfg, sequence, qubits, weights=weights)
        self.check_rounding()

    def check_rounding(self):
        """Report the swept values that the tProc rounds away from the requested ones.

        Durations and delays step by whole clock cycles, so their points can
        drift from the requested ones by up to a cycle per step: they get a
        warning. Frequencies miss by a few Hz to hundreds of Hz, which is only
        logged. Must be called after compilation.
        """
        for sweeper in self.sweepers:
            for par, idx, start, stop in zip(
                sweeper.parameters, sweeper.indexes, sweeper.starts, sweeper.stops
            ):
                elem = self.sequence[idx]
                name = getattr(elem, "name", f"element {idx}")
                if par is Parameter.DURATION:
                    actual = self.get_pulse_param(
                        self.pulse_name(elem), "length", as_array=True
                    )
                    resolution = self.soccfg.cycles2us(1, gen_ch=elem.dac)
                elif par is Parameter.DELAY:
                    actual = self.get_time_param(delay_tag(idx), "t", as_array=True)
                    resolution = self.soccfg.cycles2us(1)
                elif par is Parameter.FREQUENCY:
                    pulse = (
                        self.pulse_name(elem)
                        if isinstance(elem, Pulse)
                        else self.readout_config_names[idx]
                    )
                    actual = self.get_pulse_param(pulse, "freq", as_array=True)
                    resolution = None
                else:
                    continue
                actual = np.ravel(actual)
                if len(actual) != sweeper.expts:
                    continue
                deviation = np.abs(
                    np.abs(actual) - np.linspace(start, stop, sweeper.expts)
                ).max()
                if resolution is None:
                    logger.info(
                        "Sweep of the frequency of %s: the points miss the requested "
                        "ones by up to %.0f Hz.",
                        name,
                        deviation * 1e6,
                    )
                elif deviation > resolution / 2:
                    logger.warning(
                        "Sweep of the %s of %s: the tProc plays %.4f to %.4f us instead "
                        "of %.4f to %.4f us. Its steps are whole cycles of %.3f ns, "
                        "use steps that are a multiple of it.",
                        "duration" if par is Parameter.DURATION else "delay",
                        name,
                        actual[0],
                        actual[-1],
                        start,
                        stop,
                        resolution * 1e3,
                    )

    def validate(self, sweeper: Sweeper):
        """Raise if the sweeper requests an unsupported combination.

        Sweepers that the tProc cannot run are rejected too: execute_sweeps
        unrolls them in software.
        """
        for idx, (par, jdx) in enumerate(zip(sweeper.parameters, sweeper.indexes)):
            if (
                par is Parameter.DELAY
                and min(sweeper.starts[idx], sweeper.stops[idx]) < 0
            ):
                raise ValueError(
                    "Negative start_delay in a sweep: the tProc cannot go back "
                    "in time."
                )
            if par is Parameter.BIAS:
                qubit = self.qubits[jdx]
                if qubit.dac is None or qubit.bias is None:
                    raise ValueError(f"Bias swept qubit had incomplete values: {qubit}")
                continue
            target = self.sequence[jdx]
            if id(target) in self.conditionals:
                raise NotImplementedError(
                    "Sweepers on conditional elements are not implemented."
                )
            if target.type == "flux":
                if par in (Parameter.FREQUENCY, Parameter.RELATIVE_PHASE):
                    raise NotImplementedError(
                        f"Sweepers on {par.value} of flux pulses are not supported."
                    )
            elif not isinstance(target, Pulse) and par in (
                Parameter.AMPLITUDE,
                Parameter.RELATIVE_PHASE,
            ):
                raise NotImplementedError(
                    f"Sweepers on {par.value} of an acquisition without "
                    "pulse are not implemented."
                )
        if is_software_sweeper(self.firmware, self.sequence, self.qubits, sweeper):
            raise NotImplementedError(
                f"The tProc cannot run {sweeper}, it must be unrolled in software "
                "(see execute_sweeps)."
            )

    def _initialize(self, cfg):
        """Declare channels, add sweep loops, and pre-register all pulses."""
        for sweeper in self.sweepers:
            self.validate(sweeper)

        # One named loop per sweeper; index 0 becomes the outermost loop.
        for i, sweeper in enumerate(self.sweepers):
            self.add_loop(f"sweep_{i}", count=sweeper.expts)

        # Build sweep lookup tables. self.bias_sweeps and self.ro_freq_sweeps are
        # created empty in BaseProgram.__init__ (and consumed by
        # register_bias_pulses/set_bias and declare_readout_freq); here we only
        # populate them, keeping a single source of truth for their defaults.
        # pulse_sweeps: {seq_idx: {Parameter: QickSweep1D}}
        pulse_sweeps = {}
        for i, sweeper in enumerate(self.sweepers):
            loop = f"sweep_{i}"
            for idx, (par, jdx) in enumerate(zip(sweeper.parameters, sweeper.indexes)):
                start = float(sweeper.starts[idx])
                stop = float(sweeper.stops[idx])
                swept = QickSweep1D(loop, start, stop)
                if par is Parameter.BIAS:
                    self.bias_sweeps[jdx] = swept
                elif par is Parameter.DELAY:
                    # Honored in _body via delay(pulse.start_delay).
                    self.sequence[jdx].start_delay = swept
                else:
                    pulse_sweeps.setdefault(jdx, {})[par] = swept
                    if par is Parameter.FREQUENCY:
                        self.swept_freqs[jdx] = (start, stop)
                    # A readout-frequency sweep must also move the ADC
                    # down-conversion frequency, not only the DAC pulse.
                    # (mux readout sweeps are rejected in validate.)
                    if (
                        par is Parameter.FREQUENCY
                        and self.sequence[jdx].type == "readout"
                    ):
                        self.ro_freq_sweeps[jdx] = swept

        # Declared after ro_freq_sweeps is known so the readout config picks up
        # the swept down-conversion frequency when requested.
        self.declare_gen_and_ro(self.pulse_sequence)

        # Register bias pulses (swept gain if bias is swept, static otherwise);
        # self.bias_sweeps ensures qubits swept around bias 0 are still registered.
        self.register_bias_pulses()

        # Register each pulse, substituting QickSweep1D for swept parameters
        bias_swept_dacs = {self.qubits[qi].dac for qi in self.bias_sweeps}
        for seq_idx, pulse in enumerate(self.sequence):
            if pulse.type == "flux":
                swept = pulse_sweeps.get(seq_idx, {})
                # a shaped flux pulse with any of these sweeps is unrolled
                if (
                    Parameter.AMPLITUDE in swept
                    or Parameter.DURATION in swept
                    or pulse.dac in bias_swept_dacs
                ):
                    self._register_const_flux_pulse(
                        pulse,
                        amplitude=swept.get(Parameter.AMPLITUDE),
                        duration=swept.get(Parameter.DURATION),
                    )
                else:
                    self._register_flux_pulse(pulse)
            elif pulse.type == "drive":
                swept = pulse_sweeps.get(seq_idx, {})
                self.add_pulse_to_register(
                    pulse,
                    freq=swept.get(Parameter.FREQUENCY),
                    gain=swept.get(Parameter.AMPLITUDE),
                    phase=swept.get(Parameter.RELATIVE_PHASE),
                    length=swept.get(Parameter.DURATION),
                )
            elif (
                pulse.type == "readout"
                and isinstance(pulse, Pulse)
                and pulse.adc is not None
                and not self.is_mux_gen(pulse.dac)
            ):
                swept = pulse_sweeps.get(seq_idx, {})
                self.add_pulse_to_register(
                    pulse,
                    freq=swept.get(Parameter.FREQUENCY),
                    gain=swept.get(Parameter.AMPLITUDE),
                    phase=swept.get(Parameter.RELATIVE_PHASE),
                )
        self.register_mux_readout_groups()

    def _body(self, cfg):
        """Execute inside all sweep loops. Identical to ExecutePulseSequence."""
        self.play_sequence()


def is_software_sweeper(
    firmware: Firmware, sequence: List[Element], qubits: List[Qubit], sweeper: Sweeper
) -> bool:
    """Return whether the tProc cannot run ``sweeper``, to unroll in software.

    These sweeps need a new program for each point:
        - durations of readouts, whose acquisition window is set per program
        - durations of shaped pulses, whose envelope depends on it
        - amplitudes of shaped flux pulses, which hold it in the envelope
        - biases of qubits with a shaped flux pulse, which holds the sweetspot
          in the envelope
        - frequencies of readouts configured by PYNQ (static)
        - frequencies, amplitudes and phases of multiplexed readouts, whose
          tones are set at declaration
        - delays of multiplexed readouts played right after another readout
          of the same generator, which they can join in a single pulse
        - frequencies of generators with a mixer (e.g. axis_sg_int4_v2) that
          leave the DDS range around it, together with the other frequencies
          of the generator: each point centres the mixer again
    """
    for par, idx, start, stop in zip(
        sweeper.parameters, sweeper.indexes, sweeper.starts, sweeper.stops
    ):
        if par is Parameter.BIAS:
            dac = qubits[idx].dac if idx < len(qubits) else None
            if dac is not None and any(
                elem.type == "flux"
                and elem.dac == dac
                and not isinstance(elem, Rectangular)
                for elem in sequence
            ):
                return True
            continue
        target = sequence[idx]
        if par is Parameter.DURATION and (
            target.type == "readout" or not isinstance(target, Rectangular)
        ):
            return True
        if (
            par is Parameter.AMPLITUDE
            and target.type == "flux"
            and not isinstance(target, Rectangular)
        ):
            return True
        if (
            par is Parameter.FREQUENCY
            and target.type == "readout"
            and not firmware.readouts[target.adc].tproc_controlled
        ):
            return True
        if (
            par is Parameter.FREQUENCY
            and isinstance(target, Pulse)
            and firmware.gens[target.dac].has_mixer
            and not firmware.gens[target.dac].is_mux
        ):
            freqs = [
                elem.frequency
                for elem in sequence
                if isinstance(elem, Pulse) and elem.dac == target.dac
            ]
            freqs += [float(start), float(stop)]
            f_dds = firmware.gens[target.dac].f_dds
            if f_dds is not None and max(freqs) - min(freqs) > f_dds:
                return True
        if is_mux_readout(firmware, target):
            if par in (
                Parameter.FREQUENCY,
                Parameter.AMPLITUDE,
                Parameter.RELATIVE_PHASE,
            ):
                return True
            previous = sequence[idx - 1] if idx > 0 else None
            if (
                par is Parameter.DELAY
                and previous is not None
                and is_mux_readout(firmware, previous)
                and previous.dac == target.dac
            ):
                return True
    return False


def is_mux_readout(firmware: Firmware, elem: Element) -> bool:
    """Return whether ``elem`` is a readout pulse of a multiplexed generator."""
    return (
        isinstance(elem, Pulse)
        and elem.type == "readout"
        and firmware.gens[elem.dac].is_mux
    )


def set_sweeper_point(
    sweeper: Sweeper, point: int, sequence: List[SequenceItem], qubits: List[Qubit]
):
    """Set the values of the ``point``-th step of ``sweeper`` in place.

    The steps match QickSweep1D, which reaches the stop value.
    """
    for par, idx, start, stop in zip(
        sweeper.parameters, sweeper.indexes, sweeper.starts, sweeper.stops
    ):
        value = float(np.linspace(start, stop, sweeper.expts)[point])
        if par is Parameter.BIAS:
            qubits[idx].bias = value
        else:
            setattr(sequence[idx], SWEPT_ATTRIBUTES[par], value)


def execute_sweeps(
    soc: QickSoc,
    qpcfg: Config,
    sequence: List[SequenceItem],
    qubits: List[Qubit],
    *sweepers: Sweeper,
    weights: Optional[Dict[int, np.ndarray]] = None,
    average: bool = True,
    prepare: Optional[Callable[["ExecuteSweeps"], None]] = None,
) -> Tuple[list, list]:
    """Execute a sweep, unrolling in software what the tProc cannot run.

    The sweepers that the tProc cannot run (see is_software_sweeper) are
    unrolled: one ExecuteSweeps program per point, with the other sweepers
    in hardware. The results have the layout of a single program, as if
    every sweeper ran in hardware. ``prepare`` is called with each program
    before its execution.

    Returns:
        (toti, totq), as ExecuteSweeps.perform_experiment.
    """
    firmware = Firmware.from_soccfg(soc)
    for sweeper in sweepers:
        for par, jdx in zip(sweeper.parameters, sweeper.indexes):
            if par is not Parameter.BIAS and isinstance(sequence[jdx], Conditional):
                raise NotImplementedError(
                    "Sweepers on conditional elements are not implemented."
                )
    elements, _ = flatten_sequence(sequence)
    software = [
        idx
        for idx, sweeper in enumerate(sweepers)
        if is_software_sweeper(firmware, elements, qubits, sweeper)
    ]
    hardware = [idx for idx in range(len(sweepers)) if idx not in software]
    for idx in software:
        for par, jdx in zip(sweepers[idx].parameters, sweepers[idx].indexes):
            if par is Parameter.BIAS and (
                qubits[jdx].dac is None or qubits[jdx].bias is None
            ):
                raise ValueError(
                    f"Bias swept qubit had incomplete values: {qubits[jdx]}"
                )
    if software:
        logger.info(
            "Unrolling %d sweepers in software (%d programs).",
            len(software),
            np.prod([sweepers[idx].expts for idx in software]),
        )

    results: List[Tuple[list, list]] = []
    for point in itertools.product(*(range(sweepers[idx].expts) for idx in software)):
        # programs change the elements of swept delays, so each gets a copy
        point_sequence = [replace(elem) for elem in sequence]
        point_qubits = [replace(qubit) for qubit in qubits]
        for idx, step in zip(software, point):
            set_sweeper_point(sweepers[idx], step, point_sequence, point_qubits)
        program = ExecuteSweeps(
            soc,
            qpcfg,
            point_sequence,
            point_qubits,
            *(sweepers[idx] for idx in hardware),
            weights=weights,
        )
        if prepare is not None:
            prepare(program)
        results.append(program.perform_experiment(soc, average=average))

    if not software:
        return results[0]

    return merge_software_results(
        results,
        [sweepers[idx].expts for idx in software],
        [sweepers[idx].expts for idx in hardware],
        np.argsort(software + hardware).tolist(),
        average,
    )


def merge_software_results(
    results: List[Tuple[list, list]],
    software_dims: List[int],
    hardware_dims: List[int],
    order: List[int],
    average: bool,
) -> Tuple[list, list]:
    """Merge the results of the programs of a software sweep.

    ``results`` holds the (toti, totq) of each software point, the last
    software sweeper being the innermost. ``order[k]`` is the position of the
    k-th sweeper among the software ones followed by the hardware ones.
    """
    # the readouts axis stays first
    axes = [0] + [1 + pos for pos in order]
    output: Tuple[list, list] = ([], [])
    for quadrature, values in enumerate(zip(*results)):
        for channel in zip(*values):
            data = [np.asarray(point_values) for point_values in channel]
            if not average:
                # (readouts, points, shots) -> (readouts, *sweeps, shots)
                data = [
                    point.reshape(point.shape[0], *hardware_dims, point.shape[-1])
                    for point in data
                ]
            # (*software, readouts, *hardware[, shots])
            stacked = np.reshape(data, (*software_dims, *data[0].shape))
            stacked = np.moveaxis(stacked, len(software_dims), 0)
            if average:
                stacked = stacked.transpose(*axes)
            else:
                stacked = stacked.transpose(*axes, stacked.ndim - 1)
                stacked = stacked.reshape(stacked.shape[0], -1, stacked.shape[-1])
            output[quadrature].append(stacked.tolist())
    return output
