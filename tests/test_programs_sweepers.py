import pathlib
from dataclasses import replace

import numpy as np
import pytest
import qick

qick.QickSoc = None

from qibosoq.components.base import Config, Parameter, Qubit, Sweeper
from qibosoq.components.pulses import (
    FluxExponential,
    Gaussian,
    Measurement,
    Rectangular,
)
from qibosoq.firmware import Firmware
from qibosoq.programs.sweepers import (
    SWEPT_ATTRIBUTES,
    ExecuteSweeps,
    execute_sweeps,
    is_software_sweeper,
)


def load_soc(file):
    return qick.QickConfig(str(pathlib.Path(__file__).parent / file))


@pytest.fixture
def soc_static():
    """Firmware with PYNQ-configured readouts (axis_readout_v2)."""
    return load_soc("qick_config_v2_standard.json")


@pytest.fixture
def soc_dynamic():
    """Firmware with tProc-configured readouts (axis_dyn_readout_v1)."""
    return load_soc("qick_config_v2_dynamic.json")


@pytest.fixture(params=["static", "dynamic"])
def soc(request):
    return request.getfixturevalue(f"soc_{request.param}")


@pytest.fixture
def soc_multiplexed():
    """Firmware with a mux generator (6) and PFB readouts (0-3)."""
    return load_soc("qick_config_v2_multiplexed.json")


def make_sequence():
    return [
        Rectangular(
            frequency=100,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0,
            duration=0.04,
            name="drive0",
            type="drive",
            dac=3,
            adc=None,
        ),
        Rectangular(
            frequency=100,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0.04,
            duration=0.04,
            name="readout0",
            type="readout",
            dac=6,
            adc=0,
        ),
    ]


@pytest.mark.parametrize(
    "parameter, starts, stops, index",
    [
        (Parameter.FREQUENCY, 90, 110, 0),
        (Parameter.AMPLITUDE, 0, 0.5, 0),
        (Parameter.AMPLITUDE, 0, 0.5, 1),
        (Parameter.RELATIVE_PHASE, 0, 90, 0),
        (Parameter.DELAY, 0, 1, 1),
    ],
)
def test_execute_sweeps(soc, parameter, starts, stops, index):
    sweeper = Sweeper(
        expts=5,
        parameters=[parameter],
        starts=[starts],
        stops=[stops],
        indexes=[index],
    )
    program = ExecuteSweeps(soc, Config(), make_sequence(), [Qubit()], sweeper)
    assert [loop[0] for loop in program.loops] == ["reps", "sweep_0"]


def test_execute_sweeps_readout_frequency(soc_dynamic):
    sweeper = Sweeper(
        expts=5, parameters=[Parameter.FREQUENCY], starts=[90], stops=[110], indexes=[1]
    )
    program = ExecuteSweeps(soc_dynamic, Config(), make_sequence(), [Qubit()], sweeper)
    # a readout frequency sweep must also move the down-conversion frequency
    config = program.pulses[program.readout_config_names[1]]
    assert config.params["freq"].is_sweep()


def test_execute_sweeps_readout_frequency_on_shared_adc(soc_dynamic):
    sequence = make_sequence()
    sequence.append(replace(sequence[1]))
    sweeper = Sweeper(
        expts=5, parameters=[Parameter.FREQUENCY], starts=[90], stops=[110], indexes=[2]
    )
    program = ExecuteSweeps(soc_dynamic, Config(), sequence, [Qubit()], sweeper)
    # only the swept readout moves its down-conversion frequency
    names = program.readout_config_names
    assert names[1] != names[2]
    assert not program.pulses[names[1]].params["freq"].is_sweep()
    assert program.pulses[names[2]].params["freq"].is_sweep()


def test_execute_sweeps_static_readout_frequency(soc_static):
    sweeper = Sweeper(
        expts=5, parameters=[Parameter.FREQUENCY], starts=[90], stops=[110], indexes=[1]
    )
    with pytest.raises(NotImplementedError):
        ExecuteSweeps(soc_static, Config(), make_sequence(), [Qubit()], sweeper)


def test_execute_sweeps_bias(soc):
    sweeper = Sweeper(
        expts=5, parameters=[Parameter.BIAS], starts=[0], stops=[0.5], indexes=[0]
    )
    program = ExecuteSweeps(
        soc, Config(), make_sequence(), [Qubit(bias=0.1, dac=2)], sweeper
    )
    assert "bias_sweetspot_2" in program.pulses


def test_execute_sweeps_loop_order(soc):
    sweepers = [
        Sweeper(
            expts=3,
            parameters=[Parameter.AMPLITUDE],
            starts=[0],
            stops=[0.5],
            indexes=[0],
        ),
        Sweeper(
            expts=4,
            parameters=[Parameter.FREQUENCY],
            starts=[90],
            stops=[110],
            indexes=[0],
        ),
    ]
    program = ExecuteSweeps(soc, Config(), make_sequence(), [Qubit()], *sweepers)
    # first sweeper is the outermost loop
    assert [loop[:2] for loop in program.loops] == [
        ("reps", 1000),
        ("sweep_0", 3),
        ("sweep_1", 4),
    ]


def test_execute_sweeps_validation(soc):
    # the acquisition window cannot be swept by the tProc
    duration = Sweeper(
        expts=5, parameters=[Parameter.DURATION], starts=[0], stops=[1], indexes=[1]
    )
    with pytest.raises(NotImplementedError):
        ExecuteSweeps(soc, Config(), make_sequence(), [Qubit()], duration)

    bias = Sweeper(
        expts=5, parameters=[Parameter.BIAS], starts=[0], stops=[0.5], indexes=[0]
    )
    with pytest.raises(ValueError):
        ExecuteSweeps(soc, Config(), make_sequence(), [Qubit()], bias)


@pytest.mark.parametrize("rounds", [1, 2])
@pytest.mark.parametrize("reps_innermost", [False, True])
def test_execute_sweeps_single_shots(soc, reps_innermost, rounds):
    sweepers = [
        Sweeper(
            expts=3,
            parameters=[Parameter.AMPLITUDE],
            starts=[0],
            stops=[0.5],
            indexes=[0],
        ),
        Sweeper(
            expts=4,
            parameters=[Parameter.FREQUENCY],
            starts=[90],
            stops=[110],
            indexes=[0],
        ),
    ]
    reps = 2
    config = Config(reps=reps, reps_innermost=reps_innermost, rounds=rounds)
    program = ExecuteSweeps(soc, config, make_sequence(), [Qubit()], *sweepers)

    loop_dims = [loop[1] for loop in program.loops]
    raw = np.arange(np.prod(loop_dims) * 2, dtype=float).reshape(*loop_dims, 1, 2)
    calls = []

    def acquire(soc, rounds=1, progress=True):
        # qick overwrites the raw buffer at every round
        program.acc_buf = [raw + 1000 * len(calls)]
        calls.append(rounds)

    program.acquire = acquire

    toti, totq = program.perform_experiment(None, average=False)

    assert calls == [1] * rounds
    ro_ch, ro = next(iter(program.ro_chs.items()))
    offset = program._ro_offset(ro_ch, ro.get("ro_config"))
    # one adc, (readouts, sweep points, shots)
    assert np.array(toti).shape == (1, 1, 3 * 4, rounds * reps)
    for r in range(rounds):
        for p0 in range(3):
            for p1 in range(4):
                for shot in range(reps):
                    index = (p0, p1, shot) if reps_innermost else (shot, p0, p1)
                    expected = (raw[index][0] + 1000 * r) / ro["length"] - offset
                    point = toti[0][0][p0 * 4 + p1], totq[0][0][p0 * 4 + p1]
                    assert point[0][r * reps + shot] == pytest.approx(expected[0])
                    assert point[1][r * reps + shot] == pytest.approx(expected[1])


def mux_sequence():
    sequence = make_sequence()
    readout = replace(sequence[1], name="readout1", adc=1, frequency=400, start_delay=0)
    return sequence + [readout]


@pytest.mark.parametrize(
    "parameter, starts, stops",
    [
        (Parameter.FREQUENCY, 90, 110),
        (Parameter.AMPLITUDE, 0, 0.5),
        (Parameter.RELATIVE_PHASE, 0, 90),
    ],
)
def test_execute_sweeps_mux_readout(mocker, soc_multiplexed, parameter, starts, stops):
    """Mux tones are set at declaration, so their sweeps are unrolled."""
    sweeper = Sweeper(
        expts=3, parameters=[parameter], starts=[starts], stops=[stops], indexes=[2]
    )
    with pytest.raises(NotImplementedError, match="software"):
        ExecuteSweeps(soc_multiplexed, Config(), mux_sequence(), [Qubit()], sweeper)

    calls, _ = fake_experiment(mocker)
    execute_sweeps(soc_multiplexed, Config(), mux_sequence(), [Qubit()], sweeper)
    attribute = SWEPT_ATTRIBUTES[parameter]
    played = [getattr(program.sequence[2], attribute) for program in calls]
    assert played == pytest.approx(np.linspace(starts, stops, 3))
    assert all(program.mux_group_pulses == ["mux_ro_6_0_1"] for program in calls)
    if parameter is Parameter.AMPLITUDE:
        gains = [
            program.gen_chs[6]["mux_tones"][1]["gain_rounded"] for program in calls
        ]
        assert gains == pytest.approx(played, abs=1e-3)


def test_execute_sweeps_mux_readout_delay(mocker, soc_multiplexed):
    def delay(index):
        return Sweeper(
            expts=3,
            parameters=[Parameter.DELAY],
            starts=[0],
            stops=[1],
            indexes=[index],
        )

    # the group starts with the swept delay
    program = ExecuteSweeps(
        soc_multiplexed, Config(), mux_sequence(), [Qubit()], delay(1)
    )
    assert program.mux_group_pulses == ["mux_ro_6_0_1"]

    # the second readout leaves the group of the first one when delayed
    calls, _ = fake_experiment(mocker)
    execute_sweeps(soc_multiplexed, Config(), mux_sequence(), [Qubit()], delay(2))
    assert [program.mux_group_pulses for program in calls] == [
        ["mux_ro_6_0_1"],
        ["mux_ro_6_0", "mux_ro_6_1"],
        ["mux_ro_6_0", "mux_ro_6_1"],
    ]


def test_execute_sweeps_with_mux_readouts(soc_multiplexed):
    sweeper = Sweeper(
        expts=5, parameters=[Parameter.AMPLITUDE], starts=[0], stops=[0.5], indexes=[0]
    )
    program = ExecuteSweeps(
        soc_multiplexed, Config(), mux_sequence(), [Qubit()], sweeper
    )
    assert program.mux_group_pulses == ["mux_ro_6_0_1"]
    assert [program.ro_chs[adc]["trigs"] for adc in (0, 1)] == [1, 1]


def measurement_sequence():
    sequence = make_sequence()
    measurement = Measurement(
        type="readout",
        frequency=100,
        start_delay=0.04,
        duration=0.04,
        dac=6,
        adc=0,
    )
    return [sequence[0], measurement]


@pytest.mark.parametrize("parameter", [Parameter.AMPLITUDE, Parameter.RELATIVE_PHASE])
def test_execute_sweeps_measurement_parameters(soc, parameter):
    """An acquisition without pulse has no gain or phase to sweep."""
    sweeper = Sweeper(
        expts=5, parameters=[parameter], starts=[0], stops=[0.5], indexes=[1]
    )
    with pytest.raises(NotImplementedError, match="acquisition"):
        ExecuteSweeps(soc, Config(), measurement_sequence(), [Qubit()], sweeper)


def test_drive_pulse_on_mux_generator(soc_multiplexed):
    """A probe played as a separate pulse cannot use the mux generator."""
    sequence = measurement_sequence()
    sequence[0] = replace(sequence[0], dac=6)
    with pytest.raises(ValueError, match="multiplexed"):
        ExecuteSweeps(soc_multiplexed, Config(), sequence, [Qubit()])


def swept_loops(param):
    """Loops a QickParam is swept on."""
    return set(param.spans)


def flux_sequence(pulse_cls=Rectangular, **kwargs):
    """Drive, flux pulse on DAC 2 and readout."""
    sequence = make_sequence()
    params = dict(
        frequency=0,
        amplitude=0.3,
        relative_phase=0,
        start_delay=0.04,
        duration=0.1,
        name="flux0",
        type="flux",
        dac=2,
        adc=None,
    )
    params.update(kwargs)
    return [sequence[0], pulse_cls(**params), replace(sequence[1], start_delay=0.1)]


def flux_exponential(**kwargs):
    return flux_sequence(FluxExponential, tau=0.01, upsilon=0.1, weight=0.1, **kwargs)


def sweep(parameter, starts, stops, index, expts=5):
    return Sweeper(
        expts=expts,
        parameters=[parameter],
        starts=[starts],
        stops=[stops],
        indexes=[index],
    )


# duration


def test_execute_sweeps_duration(soc):
    sequence = make_sequence()
    program = ExecuteSweeps(
        soc, Config(), sequence, [Qubit()], sweep(Parameter.DURATION, 0.02, 0.1, 0)
    )
    pulse = program.pulses[program.pulse_name(sequence[0])]
    assert swept_loops(pulse.params["length"]) == {"sweep_0"}


@pytest.mark.parametrize(
    "sequence, index",
    [
        # the envelope of a shaped pulse depends on its duration
        (
            [
                Gaussian(
                    frequency=100,
                    amplitude=0.1,
                    relative_phase=0,
                    start_delay=0,
                    duration=0.04,
                    name="drive0",
                    type="drive",
                    dac=3,
                    adc=None,
                    rel_sigma=4,
                ),
                make_sequence()[1],
            ],
            0,
        ),
        # the acquisition window is fixed for the whole program
        (make_sequence(), 1),
        (measurement_sequence(), 1),
    ],
)
def test_duration_software(soc, sequence, index):
    sweeper = sweep(Parameter.DURATION, 0.02, 0.1, index)
    firmware = Firmware.from_soccfg(soc)
    assert is_software_sweeper(firmware, sequence, [Qubit()], sweeper)
    with pytest.raises(NotImplementedError, match="software"):
        ExecuteSweeps(soc, Config(), sequence, [Qubit()], sweeper)


# flux pulses


def test_execute_sweeps_flux_amplitude(soc):
    sequence = flux_sequence()
    program = ExecuteSweeps(
        soc,
        Config(),
        sequence,
        [Qubit(bias=0.1, dac=2)],
        sweep(Parameter.AMPLITUDE, 0.0, 0.5, 1),
    )
    pulse = program.pulses[program.pulse_name(sequence[1])]
    assert pulse.params["style"] == "const"
    gain = pulse.params["gain"]
    assert swept_loops(gain) == {"sweep_0"}
    # the amplitude is added to the sweetspot
    assert gain.start == pytest.approx(0.1)
    assert gain.spans["sweep_0"] == pytest.approx(0.5)
    # the flux returns to the sweetspot after the pulse
    back = program.pulses[f"flux_return_{program.pulse_name(sequence[1])}"]
    assert not back.params["gain"].is_sweep()
    assert back.params["gain"].start == pytest.approx(0.1)


def test_execute_sweeps_flux_duration(soc):
    sequence = flux_sequence()
    program = ExecuteSweeps(
        soc,
        Config(),
        sequence,
        [Qubit(bias=0.1, dac=2)],
        sweep(Parameter.DURATION, 0.02, 0.2, 1),
    )
    pulse = program.pulses[program.pulse_name(sequence[1])]
    assert swept_loops(pulse.params["length"]) == {"sweep_0"}
    assert not pulse.params["gain"].is_sweep()
    assert pulse.params["gain"].start == pytest.approx(0.4)


def test_execute_sweeps_flux_delay(soc):
    ExecuteSweeps(
        soc,
        Config(),
        flux_sequence(),
        [Qubit(bias=0.1, dac=2)],
        sweep(Parameter.DELAY, 0.0, 0.2, 1),
    )


@pytest.mark.parametrize("parameter", [Parameter.FREQUENCY, Parameter.RELATIVE_PHASE])
def test_execute_sweeps_flux_unsupported(soc, parameter):
    with pytest.raises(NotImplementedError, match="flux"):
        ExecuteSweeps(
            soc,
            Config(),
            flux_sequence(),
            [Qubit(bias=0.1, dac=2)],
            sweep(parameter, 0.0, 0.2, 1),
        )


def test_execute_sweeps_flux_amplitude_too_high(soc):
    with pytest.raises(ValueError, match="amplitude > 1"):
        ExecuteSweeps(
            soc,
            Config(),
            flux_sequence(),
            [Qubit(bias=0.6, dac=2)],
            sweep(Parameter.AMPLITUDE, 0.0, 0.5, 1),
        )


@pytest.mark.parametrize("parameter", [Parameter.AMPLITUDE, Parameter.DURATION])
def test_flux_shaped_software(soc, parameter):
    sequence = flux_exponential()
    sweeper = sweep(parameter, 0.1, 0.2, 1)
    qubits = [Qubit(bias=0.1, dac=2)]
    assert is_software_sweeper(Firmware.from_soccfg(soc), sequence, qubits, sweeper)


# bias


def test_execute_sweeps_bias_with_other_parameters(soc):
    sequence = make_sequence()
    sweeper = Sweeper(
        expts=5,
        parameters=[Parameter.BIAS, Parameter.AMPLITUDE],
        starts=[0, 0],
        stops=[0.5, 0.5],
        indexes=[0, 0],
    )
    program = ExecuteSweeps(soc, Config(), sequence, [Qubit(bias=0.1, dac=2)], sweeper)
    bias = program.pulses["bias_sweetspot_2"].params["gain"]
    drive = program.pulses[program.pulse_name(sequence[0])].params["gain"]
    assert swept_loops(bias) == swept_loops(drive) == {"sweep_0"}


def test_execute_sweeps_bias_with_flux_on_other_dac(soc):
    sequence = flux_exponential()
    qubits = [Qubit(bias=0.1, dac=2), Qubit(bias=0.2, dac=4)]
    sweeper = sweep(Parameter.BIAS, 0.0, 0.5, 1)
    assert not is_software_sweeper(Firmware.from_soccfg(soc), sequence, qubits, sweeper)
    program = ExecuteSweeps(soc, Config(), sequence, qubits, sweeper)
    assert swept_loops(program.pulses["bias_sweetspot_4"].params["gain"]) == {"sweep_0"}


def test_execute_sweeps_bias_with_flux_pulse(soc):
    sequence = flux_sequence()
    sweepers = [
        sweep(Parameter.BIAS, 0.0, 0.2, 0),
        sweep(Parameter.AMPLITUDE, 0.0, 0.5, 1),
    ]
    program = ExecuteSweeps(
        soc, Config(), sequence, [Qubit(bias=0.1, dac=2)], *sweepers
    )
    name = program.pulse_name(sequence[1])
    # the flux pulse moves with the swept sweetspot
    gain = program.pulses[name].params["gain"]
    assert swept_loops(gain) == {"sweep_0", "sweep_1"}
    assert gain.start == pytest.approx(0.0)
    back = program.pulses[f"flux_return_{name}"].params["gain"]
    assert swept_loops(back) == {"sweep_0"}


def test_bias_with_shaped_flux_software(soc):
    """A shaped flux pulse holds its sweetspot in the envelope samples."""
    sweeper = sweep(Parameter.BIAS, 0.0, 0.2, 0)
    qubits = [Qubit(bias=0.1, dac=2)]
    firmware = Firmware.from_soccfg(soc)
    assert is_software_sweeper(firmware, flux_exponential(), qubits, sweeper)
    assert not is_software_sweeper(firmware, flux_sequence(), qubits, sweeper)


# software sweeps


def test_static_readout_frequency_software(soc_static, soc_dynamic):
    sweeper = sweep(Parameter.FREQUENCY, 90, 110, 1)
    for soc, software in [(soc_static, True), (soc_dynamic, False)]:
        firmware = Firmware.from_soccfg(soc)
        assert (
            is_software_sweeper(firmware, make_sequence(), [Qubit()], sweeper)
            is software
        )


def fake_experiment(mocker):
    """Mock perform_experiment, encoding the readout frequency and loop indexes."""
    calls = []
    reps = 2

    def perform(self, soc, average=True):
        calls.append(self)
        freq = self.sequence[1].frequency
        dims = [s.expts for s in self.sweepers]
        points = np.arange(int(np.prod(dims)))
        if average:
            data = (freq * 1000 + points).reshape(1, *dims)
        else:
            shots = np.arange(reps)
            data = (freq * 1000 + 10 * points[:, None] + shots).reshape(1, -1, reps)
            if not dims:
                data = data.reshape(1, reps)
        return [data.tolist()], [(-data).tolist()]

    mocker.patch.object(ExecuteSweeps, "perform_experiment", perform)
    return calls, reps


@pytest.mark.parametrize("software_first", [True, False])
def test_execute_sweeps_software_averaged(mocker, soc_static, software_first):
    calls, _ = fake_experiment(mocker)
    software = sweep(Parameter.FREQUENCY, 100, 102, 1, expts=3)
    hardware = sweep(Parameter.AMPLITUDE, 0, 0.5, 0, expts=4)
    sweepers = [software, hardware] if software_first else [hardware, software]

    toti, totq = execute_sweeps(
        soc_static, Config(), make_sequence(), [Qubit()], *sweepers
    )

    # one program per software point, with only the hardware sweepers
    assert [c.sequence[1].frequency for c in calls] == [100, 101, 102]
    assert all(c.sweepers == [hardware] for c in calls)
    toti = np.array(toti)
    expected_shape = (1, 1, 3, 4) if software_first else (1, 1, 4, 3)
    assert toti.shape == expected_shape
    for f in range(3):
        for a in range(4):
            index = (0, 0, f, a) if software_first else (0, 0, a, f)
            assert toti[index] == (100 + f) * 1000 + a
    assert np.array_equal(np.array(totq), -toti)


@pytest.mark.parametrize("software_first", [True, False])
def test_execute_sweeps_software_single_shots(mocker, soc_static, software_first):
    calls, reps = fake_experiment(mocker)
    software = sweep(Parameter.FREQUENCY, 100, 102, 1, expts=3)
    hardware = sweep(Parameter.AMPLITUDE, 0, 0.5, 0, expts=4)
    sweepers = [software, hardware] if software_first else [hardware, software]

    toti, _ = execute_sweeps(
        soc_static,
        Config(reps=reps),
        make_sequence(),
        [Qubit()],
        *sweepers,
        average=False,
    )

    toti = np.array(toti)
    # (adcs, readouts, sweep points, shots), first sweeper outermost
    assert toti.shape == (1, 1, 12, reps)
    for f in range(3):
        for a in range(4):
            point = f * 4 + a if software_first else a * 3 + f
            for shot in range(reps):
                expected = (100 + f) * 1000 + 10 * a + shot
                assert toti[0, 0, point, shot] == expected


def test_execute_sweeps_only_software(mocker, soc_static):
    calls, reps = fake_experiment(mocker)
    software = sweep(Parameter.FREQUENCY, 100, 101, 1, expts=2)

    toti, _ = execute_sweeps(soc_static, Config(), make_sequence(), [Qubit()], software)
    assert np.array(toti).tolist() == [[[100000, 101000]]]

    toti, _ = execute_sweeps(
        soc_static,
        Config(reps=reps),
        make_sequence(),
        [Qubit()],
        software,
        average=False,
    )
    assert np.array(toti).tolist() == [[[[100000, 100001], [101000, 101001]]]]


def test_execute_sweeps_software_parameters(mocker, soc_static):
    """Every parameter of a software sweeper is set at each point."""
    calls, _ = fake_experiment(mocker)
    sweeper = Sweeper(
        expts=2,
        parameters=[Parameter.FREQUENCY, Parameter.DURATION, Parameter.BIAS],
        starts=[100, 1, 0.1],
        stops=[101, 2, 0.2],
        indexes=[1, 1, 0],
    )
    execute_sweeps(
        soc_static, Config(), make_sequence(), [Qubit(bias=0, dac=2)], sweeper
    )
    assert [c.sequence[1].frequency for c in calls] == [100, 101]
    assert [c.sequence[1].duration for c in calls] == [1, 2]
    assert [c.qubits[0].bias for c in calls] == pytest.approx([0.1, 0.2])


def test_execute_sweeps_software_bias_validation(soc_static):
    sweeper = Sweeper(
        expts=2,
        parameters=[Parameter.FREQUENCY, Parameter.BIAS],
        starts=[100, 0.1],
        stops=[101, 0.2],
        indexes=[1, 0],
    )
    with pytest.raises(ValueError, match="incomplete"):
        execute_sweeps(soc_static, Config(), make_sequence(), [Qubit()], sweeper)


# rounding of the swept values


def rounding_warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]


def test_duration_rounding_warning(soc, caplog):
    # 0.05 us steps are not a whole number of fabric cycles
    with caplog.at_level("INFO"):
        ExecuteSweeps(
            soc,
            Config(),
            make_sequence(),
            [Qubit()],
            sweep(Parameter.DURATION, 0.05, 0.6, 0, expts=12),
        )
    (message,) = rounding_warnings(caplog)
    assert "duration" in message and "drive0" in message
    assert "0.588" in message


def test_duration_on_cycle_grid(soc, caplog):
    cycle = soc.cycles2us(1, gen_ch=3)
    with caplog.at_level("INFO"):
        ExecuteSweeps(
            soc,
            Config(),
            make_sequence(),
            [Qubit()],
            sweep(Parameter.DURATION, 22 * cycle, (22 + 21 * 11) * cycle, 0, 12),
        )
    assert rounding_warnings(caplog) == []


def test_flux_duration_rounding_warning(soc, caplog):
    with caplog.at_level("INFO"):
        ExecuteSweeps(
            soc,
            Config(),
            flux_sequence(),
            [Qubit(bias=0.1, dac=2)],
            sweep(Parameter.DURATION, 0.05, 0.6, 1, expts=12),
        )
    (message,) = rounding_warnings(caplog)
    assert "duration" in message and "flux0" in message


def test_delay_rounding_warning(soc, caplog):
    with caplog.at_level("INFO"):
        ExecuteSweeps(
            soc,
            Config(),
            make_sequence(),
            [Qubit()],
            sweep(Parameter.DELAY, 0.05, 0.6, 1, expts=12),
        )
    (message,) = rounding_warnings(caplog)
    assert "delay" in message and "readout0" in message


def test_delay_on_cycle_grid(soc, caplog):
    cycle = soc.cycles2us(1)
    with caplog.at_level("INFO"):
        ExecuteSweeps(
            soc,
            Config(),
            make_sequence(),
            [Qubit()],
            sweep(Parameter.DELAY, 10 * cycle, (10 + 20 * 11) * cycle, 1, 12),
        )
    assert rounding_warnings(caplog) == []


def test_frequency_rounding_info(soc_dynamic, caplog):
    """Frequencies miss by ~100 Hz: logged, without a warning."""
    with caplog.at_level("INFO"):
        ExecuteSweeps(
            soc_dynamic,
            Config(),
            make_sequence(),
            [Qubit()],
            sweep(Parameter.FREQUENCY, 497, 503, 1, expts=25),
        )
    assert rounding_warnings(caplog) == []
    assert any(
        "frequency" in r.getMessage() and r.levelname == "INFO" for r in caplog.records
    )


def test_negative_start_delay_is_rejected(soc):
    """A v2 program going back in time does not run on the board."""
    sequence = make_sequence()
    sequence[1] = replace(sequence[1], start_delay=-0.02)
    with pytest.raises(ValueError, match="Negative start_delay"):
        ExecuteSweeps(
            soc, Config(), sequence, [Qubit()], sweep(Parameter.AMPLITUDE, 0, 0.5, 0)
        )


@pytest.mark.parametrize("starts, stops", [(-0.1, 0.2), (0.2, -0.1)])
def test_negative_delay_sweep_is_rejected(soc, starts, stops):
    with pytest.raises(ValueError, match="Negative start_delay"):
        ExecuteSweeps(
            soc,
            Config(),
            make_sequence(),
            [Qubit()],
            sweep(Parameter.DELAY, starts, stops, 1),
        )
