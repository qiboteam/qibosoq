import pathlib

import numpy as np
import pytest
import qick

qick.QickSoc = None

from qibosoq.components.base import Config, Qubit
from qibosoq.components.pulses import (
    Arbitrary,
    Drag,
    FlatTop,
    FluxExponential,
    Gaussian,
    Hann,
    Rectangular,
)
from qibosoq.programs.flux import flux_envelope
from qibosoq.programs.pulse_sequence import ExecutePulseSequence


@pytest.fixture(params=["standard", "dynamic", "multiplexed"])
def soc(request):
    file = f"qick_config_v2_{request.param}.json"
    return qick.QickConfig(str(pathlib.Path(__file__).parent / file))


def test_set_bias(soc):
    config = Config()
    sequence = [
        Rectangular(
            frequency=100,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0,
            duration=0.04,
            name="pulse4",
            type="readout",
            dac=6,
            adc=0,
        ),
    ]
    qubits = [Qubit(10, 0), Qubit(0, None), Qubit(0, 2)]

    program = ExecutePulseSequence(soc, config, sequence, qubits)
    program.set_bias("sweetspot")
    program.set_bias("zero")

    with pytest.raises(NotImplementedError):
        program.set_bias("test")


def test_declare_nqz_flux(soc):
    config = Config()
    sequence = [
        Rectangular(
            frequency=100,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0,
            duration=0.04,
            name="pulse4",
            type="readout",
            dac=6,
            adc=0,
        ),
    ]
    qubits = [Qubit(10, 0), Qubit(0, None), Qubit(0, 2)]

    program = ExecutePulseSequence(soc, config, sequence, qubits)
    program.declare_nqz_flux()


def test_find_qubit_sweetspot(soc):
    config = Config()
    sequence = [
        Rectangular(
            frequency=0,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0,
            duration=0.04,
            name="pulse1",
            type="flux",
            dac=1,
            adc=0,
        ),
    ]
    qubits = [Qubit()]
    program = ExecutePulseSequence(soc, config, sequence, qubits)
    assert program.find_qubit_sweetspot(sequence[0]) == 0

    qubits = [Qubit(bias=None)]
    program = ExecutePulseSequence(soc, config, sequence, qubits)
    assert program.find_qubit_sweetspot(sequence[0]) == 0

    qubits = [Qubit(dac=None)]
    program = ExecutePulseSequence(soc, config, sequence, qubits)
    assert program.find_qubit_sweetspot(sequence[0]) == 0

    qubits = [Qubit(dac=1, bias=0.5)]
    program = ExecutePulseSequence(soc, config, sequence, qubits)
    assert program.find_qubit_sweetspot(sequence[0]) == 0.5


def test_flux_body(soc):
    config = Config()
    sequence = [
        Rectangular(
            frequency=100,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0,
            duration=0.04,
            name="pulse4",
            type="readout",
            dac=6,
            adc=0,
        ),
        FluxExponential(
            frequency=0,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0,
            duration=0.04,
            name="pulse_flux",
            type="flux",
            dac=1,
            adc=None,
            tau=10,
            upsilon=1000,
            weight=0.1,
        ),
        Arbitrary(
            frequency=100,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0.1,
            duration=0.04,
            name="arbitrary",
            type="flux",
            dac=3,
            adc=None,
            i_values=[0.2] * 64,
            q_values=[0.2] * 64,
        ),
    ]
    qubits = [Qubit(10, 0), Qubit(0, None), Qubit(0, 1)]

    ExecutePulseSequence(soc, config, sequence, qubits)

    qubits_2 = [Qubit(dac=1, bias=0.95)]
    with pytest.raises(ValueError):
        program = ExecutePulseSequence(soc, config, sequence, qubits_2)

    sequence.append(
        Gaussian(
            frequency=100,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0,
            duration=0.04,
            name="gaussian",
            type="flux",
            dac=1,
            adc=None,
            rel_sigma=5,
        )
    )
    ExecutePulseSequence(soc, config, sequence, qubits)


def test_flux_repeated_name_with_different_amplitude(soc):
    """qibolab keeps the pulse id when replacing the amplitude."""
    config = Config()
    sequence = [
        Rectangular(
            frequency=0,
            amplitude=amplitude,
            relative_phase=0,
            start_delay=0,
            duration=0.04,
            name="pulse_flux",
            type="flux",
            dac=1,
            adc=None,
        )
        for amplitude in (0.1, 0.4)
    ]
    program = ExecutePulseSequence(soc, config, sequence, [Qubit(dac=1)])

    peaks = sorted(
        env["data"][:, 0].max() for env in program.envelopes[1]["envs"].values()
    )
    maxv = soc.get_maxv(1)
    assert peaks == pytest.approx([0.1 * maxv, 0.4 * maxv], abs=1)


def test_drive_envelopes_differ_by_duration(soc):
    config = Config()
    sequence = [
        Gaussian(
            frequency=100,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0,
            duration=duration,
            name="rx",
            type="drive",
            dac=3,
            adc=None,
            rel_sigma=5,
        )
        for duration in (0.041, 0.044)
    ]
    program = ExecutePulseSequence(soc, config, sequence, [Qubit()])
    assert len(program.envelopes[3]["envs"]) == 2


def flux_pulse(cls, **kw):
    return cls(
        frequency=0,
        amplitude=0.5,
        relative_phase=0,
        start_delay=0,
        duration=0.1,
        name="flux",
        type="flux",
        dac=1,
        adc=None,
        **kw,
    )


@pytest.mark.parametrize(
    "pulse",
    [
        flux_pulse(Gaussian, rel_sigma=5),
        flux_pulse(Drag, rel_sigma=5, beta=0.5),
        flux_pulse(Hann),
        flux_pulse(FlatTop, rel_sigma=5),
    ],
    ids=lambda pulse: pulse.shape,
)
def test_flux_envelope_shapes(pulse):
    """The shaped flux pulses rise from zero to the amplitude and back."""
    samples = flux_envelope(pulse, 160, 1000)
    assert len(samples) == 160
    assert samples.max() == pytest.approx(500, rel=1e-2)
    assert samples[0] < 50 and samples[-1] < 50
    assert samples[80] == pytest.approx(samples.max(), rel=1e-3)


def test_flux_envelope_flat_top():
    samples = flux_envelope(flux_pulse(FlatTop, rel_sigma=5), 160, 1000)
    # the ramps take half of the duration
    np.testing.assert_array_equal(samples[40:120], 500)
    assert (samples[:40] < 500).all()
