import copy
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
    Gaussian,
    Hann,
    Measurement,
    Rectangular,
)
from qibosoq.programs.pulse_sequence import ExecutePulseSequence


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


@pytest.fixture
def execute_pulse_sequence(soc):
    config = Config()
    sequence = [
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
    qubits = [Qubit()]
    return ExecutePulseSequence(soc, config, sequence, qubits)


def test_execute_pulsesequence_init(execute_pulse_sequence):
    assert isinstance(execute_pulse_sequence, ExecutePulseSequence)


def test_execute_pulsesequence_readout_triggers(execute_pulse_sequence):
    asm = execute_pulse_sequence.asm()
    assert "TRIG" in asm


def test_execute_pulsesequence_handles_measurement(soc):
    config = Config()
    sequence = [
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
        Measurement(
            type="readout",
            frequency=100,
            start_delay=0.08,
            duration=0.04,
            dac=6,
            adc=0,
        ),
    ]
    program = ExecutePulseSequence(soc, config, sequence, [Qubit()])
    asm = program.asm()
    # each readout emits TRIG set+clr, so pulse+measurement gives at least 4 TRIG ops
    assert asm.count("TRIG") >= 4


def test_execute_pulsesequence_multiplexed_readout_group(soc_multiplexed):
    config = Config()
    sequence = [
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
        Rectangular(
            frequency=120,
            amplitude=0.1,
            relative_phase=0,
            start_delay=0,
            duration=0.04,
            name="readout1",
            type="readout",
            dac=6,
            adc=1,
        ),
    ]
    program = ExecutePulseSequence(soc_multiplexed, config, sequence, [Qubit()])
    asm = program.asm()
    assert "TRIG" in asm


def make_pulse(name, type, dac, adc, start_delay, duration=0.1, cls=Rectangular, **kw):
    return cls(
        frequency=100,
        amplitude=0.1,
        relative_phase=0,
        start_delay=start_delay,
        duration=duration,
        name=name,
        type=type,
        dac=dac,
        adc=adc,
        **kw,
    )


def test_bias_and_flux_pulses_hold_their_value(soc):
    sequence = [
        make_pulse("flux0", "flux", 2, None, 0),
        make_pulse("readout0", "readout", 6, 0, 0.1),
    ]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit(bias=0.3, dac=2)])
    for name in ["bias_sweetspot_2", "bias_zero_2", "flux0_0"]:
        assert program.pulses[name].params["stdysel"] == "last"


@pytest.mark.parametrize(
    "cls, kw", [(Gaussian, {"rel_sigma": 5}), (Hann, {}), (FlatTop, {"rel_sigma": 5})]
)
def test_shaped_flux_pulse(soc, cls, kw):
    """A shaped flux pulse starts and ends at the sweetspot."""
    sequence = [
        make_pulse("flux0", "flux", 2, None, 0, cls=cls, **kw),
        make_pulse("readout0", "readout", 6, 0, 0.1),
    ]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit(bias=0.3, dac=2)])
    envelope = program.pulses["flux0_0"].params["envelope"]
    samples = program.envelopes[2]["envs"][envelope]["data"][:, 0]
    maxv = soc.get_maxv(2)
    assert samples.max() == pytest.approx(0.4 * maxv, rel=1e-2)
    # the Gaussian tails are a few percent of the amplitude
    assert samples[0] == pytest.approx(0.3 * maxv, abs=0.01 * maxv)
    assert samples[-1] == pytest.approx(0.3 * maxv, abs=1)


def macros(program, name):
    return [macro for macro in program.macro_list if type(macro).__name__ == name]


def test_bias_held_through_relaxation(soc):
    """The bias goes back to zero only after the last shot."""
    sequence = [make_pulse("readout0", "readout", 6, 0, 0)]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit(bias=0.3, dac=2)])
    names = [
        (type(macro).__name__, getattr(macro, "name", None))
        for macro in program.macro_list
    ]
    close = names.index(("CloseLoop", None))
    assert names.index(("Pulse", "bias_sweetspot_2")) < close
    assert names.index(("Pulse", "bias_zero_2")) > close


def test_back_to_back_readouts_do_not_overlap(soc, caplog):
    """qibolab counts start_delay from the start of the previous element."""
    sequence = [
        make_pulse("readout0", "readout", 6, 0, 0, duration=1.0),
        make_pulse("readout1", "readout", 6, 0, 1.0, duration=1.0),
    ]
    with caplog.at_level("WARNING"):
        program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    assert "conflict" not in caplog.text
    # the first acquisition is still running, its config is not resent
    assert len(macros(program, "ConfigReadout")) == (
        0 if program.is_static_readout(0) else 1
    )


def test_simultaneous_readouts_start_together(soc):
    sequence = [
        make_pulse("readout0", "readout", 5, 0, 0, duration=1.0),
        make_pulse("readout1", "readout", 6, 1, 0, duration=1.0),
    ]
    sequence[1].frequency = 200
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    body = program.macro_list
    triggers = [
        idx for idx, macro in enumerate(body) if macro in macros(program, "Trigger")
    ]
    between = body[triggers[0] : triggers[1]]
    delays = [macro for macro in between if type(macro).__name__ == "Delay"]
    assert all(macro.t == 0 and not macro.auto for macro in delays)


def test_gaussian_readout(soc):
    sequence = [
        make_pulse("readout0", "readout", 6, 0, 0, cls=Gaussian, rel_sigma=5),
    ]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    assert "readout0_0" in program.pulses


def envelope_std(samples):
    weights = samples / samples.sum()
    x = np.arange(len(samples))
    mean = (weights * x).sum()
    return np.sqrt((weights * (x - mean) ** 2).sum())


@pytest.mark.parametrize("cls,kw", [(Gaussian, {}), (Drag, {"beta": 0.0})])
def test_gaussian_sigma(soc, cls, kw):
    duration, rel_sigma = 0.1, 5
    sequence = [
        make_pulse(
            "drive0", "drive", 3, None, 0, duration, cls, rel_sigma=rel_sigma, **kw
        ),
        make_pulse("readout0", "readout", 6, 0, duration),
    ]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    data = program.envelopes[3]["envs"]["drive0_envelope"]["data"][:, 0]

    sigma = duration / rel_sigma * soc["gens"][3]["fs"]
    x = np.arange(len(data))
    expected = np.exp(-((x - (len(data) - 1) / 2) ** 2) / (2 * sigma**2))
    assert envelope_std(data.astype(float)) == pytest.approx(
        envelope_std(expected), rel=0.02
    )


def test_hann_amplitude_applied_once(soc):
    sequence = [
        make_pulse("hann", "drive", 3, None, 0, cls=Hann),
        make_pulse("gauss", "drive", 3, None, 0, cls=Gaussian, rel_sigma=5),
        make_pulse("readout0", "readout", 6, 0, 0),
    ]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    envs = program.envelopes[3]["envs"]
    hann_peak = envs["hann_envelope"]["data"][:, 0].max()
    gauss_peak = envs["gauss_envelope"]["data"][:, 0].max()
    assert hann_peak == pytest.approx(gauss_peak, rel=0.01)
    gains = [
        program.pulses[name].waveforms[0].gain.start for name in ("hann_0", "gauss_1")
    ]
    assert gains[0] == gains[1]


def test_arbitrary_envelopes_in_dac_units(soc):
    """qibolab sends envelopes normalized to 1."""
    samples = 64
    kw = dict(cls=Arbitrary, i_values=[1.0] * samples, q_values=[0.0] * samples)
    sequence = [
        make_pulse("drive0", "drive", 3, None, 0, **kw),
        make_pulse("flux0", "flux", 2, None, 0, **kw),
        make_pulse("readout0", "readout", 6, 0, 0),
    ]
    sequence[1].amplitude = 0.5
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit(dac=2)])

    drive = program.envelopes[3]["envs"]["drive0_envelope"]["data"][:, 0]
    assert drive.max() == pytest.approx(soc["gens"][3]["maxv"], abs=1)
    # flux pulses play at full gain, the amplitude is in the samples
    flux = program.envelopes[2]["envs"]["flux0"]["data"][:samples, 0]
    assert flux.max() == pytest.approx(0.5 * soc["gens"][2]["maxv"], abs=1)


def test_envelopes_respect_maxv_scale(soc):
    """int4 generators limit the envelopes to 0.9 maxv, as qick's own shapes."""
    for gen in (2, 3):
        soc["gens"][gen]["maxv_scale"] = 0.9
    samples = 64
    kw = dict(cls=Arbitrary, i_values=[1.0] * samples, q_values=[0.0] * samples)
    sequence = [
        make_pulse("arb", "drive", 3, None, 0, **kw),
        make_pulse("hann", "drive", 3, None, 0, cls=Hann),
        make_pulse("gauss", "drive", 3, None, 0, cls=Gaussian, rel_sigma=5),
        make_pulse("flux0", "flux", 2, None, 0, **kw),
        make_pulse("readout0", "readout", 6, 0, 0),
    ]
    sequence[3].amplitude = 1.0
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit(dac=2)])

    envs = program.envelopes[3]["envs"]
    gauss_peak = envs["gauss_envelope"]["data"][:, 0].max()
    assert gauss_peak == pytest.approx(soc.get_maxv(3), abs=1)
    assert envs["arb_envelope"]["data"][:, 0].max() == pytest.approx(gauss_peak, abs=1)
    assert envs["hann_envelope"]["data"][:, 0].max() == pytest.approx(
        gauss_peak, rel=0.01
    )
    flux = program.envelopes[2]["envs"]["flux0"]["data"][:, 0]
    assert flux.max() == pytest.approx(soc.get_maxv(2), abs=1)


@pytest.mark.parametrize("samples", [40, 400, 500])
def test_arbitrary_envelopes_resampled_to_duration(soc, samples):
    """qibolab samples envelopes at its own rate, not at the DAC one."""
    duration = 0.04
    ramp = list(np.linspace(0, 1, samples))
    kw = dict(cls=Arbitrary, i_values=ramp, q_values=[0.0] * samples)
    sequence = [
        make_pulse("drive0", "drive", 3, None, 0, duration, **kw),
        make_pulse("flux0", "flux", 2, None, 0, duration, **kw),
        make_pulse("readout0", "readout", 6, 0, 0),
    ]
    sequence[1].amplitude = 1.0
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit(dac=2)])

    for dac, name in [(3, "drive0_envelope"), (2, "flux0")]:
        expected = soc.us2cycles(duration, gen_ch=dac) * (
            soc["gens"][dac]["samps_per_clk"]
        )
        data = program.envelopes[dac]["envs"][name]["data"][:expected, 0]
        assert len(data) == expected
        # the ramp keeps its shape: increasing, from about 0 to full scale
        assert np.all(np.diff(data) >= 0)
        assert data[0] < 0.05 * soc.get_maxv(dac)
        assert data[-1] > 0.95 * soc.get_maxv(dac)


def test_readouts_on_dacs_in_different_zones(soc):
    sequence = [
        make_pulse("readout0", "readout", 5, 0, 0),
        make_pulse("readout1", "readout", 6, 1, 0),
    ]
    sequence[0].frequency = 3000
    sequence[1].frequency = 5000
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    assert program.gen_chs[5]["nqz"] == 1
    assert program.gen_chs[6]["nqz"] == 2


def test_repeated_pulse_names(soc):
    """qibolab can reuse a pulse id within a sequence, e.g. a duplicated rx90."""
    sequence = [
        make_pulse("flux0", "flux", 2, None, 0),
        make_pulse("flux0", "flux", 2, None, 0),
        make_pulse("rx90", "drive", 3, None, 0, cls=Gaussian, rel_sigma=5),
        make_pulse("rx90", "drive", 3, None, 0, cls=Gaussian, rel_sigma=5),
        make_pulse("readout0", "readout", 6, 0, 0),
    ]
    sequence[3].relative_phase = 90
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit(dac=2)])

    assert {"flux0_0", "flux0_1", "rx90_2", "rx90_3"} <= set(program.pulses)
    # envelopes are shared, the pulse parameters are not
    assert list(program.envelopes[3]["envs"]) == ["rx90_envelope"]
    assert list(program.envelopes[2]["envs"]) == ["flux0"]
    phases = [program.pulses[f"rx90_{i}"].waveforms[0].phase for i in (2, 3)]
    assert phases[0] != phases[1]


def test_repeated_pulse_names_with_different_envelopes(soc):
    """qibolab keeps the pulse id when replacing amplitude or duration."""
    sequence = [
        make_pulse("flux0", "flux", 2, None, 0),
        make_pulse("flux0", "flux", 2, None, 0),
        make_pulse("rx", "drive", 3, None, 0, 0.04, cls=Gaussian, rel_sigma=5),
        make_pulse("rx", "drive", 3, None, 0, 0.08, cls=Gaussian, rel_sigma=5),
        make_pulse("readout0", "readout", 6, 0, 0),
    ]
    sequence[1].amplitude = 0.4
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit(dac=2)])

    def played(name):
        dac = name_dac[name]
        # the waveform address is in clock cycles
        addr = program.pulses[name].waveforms[0].env * soc["gens"][dac]["samps_per_clk"]
        envs = program.envelopes[dac]["envs"].values()
        return next(env["data"][:, 0] for env in envs if env["addr"] == addr)

    name_dac = {"flux0_0": 2, "flux0_1": 2, "rx_2": 3, "rx_3": 3}
    maxv = soc.get_maxv(2)
    assert played("flux0_0").max() == pytest.approx(0.1 * maxv, abs=1)
    assert played("flux0_1").max() == pytest.approx(0.4 * maxv, abs=1)
    assert len(played("rx_3")) == 2 * len(played("rx_2"))


def test_results_in_ascending_adc_order(soc):
    """qibolab maps the results to the ADCs in ascending order."""
    sequence = [
        make_pulse("readout1", "readout", 6, 1, 0),
        make_pulse("readout0", "readout", 5, 0, 0),
    ]
    sequence[0].frequency = 200
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    assert list(program.ro_chs) == [0, 1]
    if not program.is_static_readout(0):
        configs = program.readout_config_names
        assert configs[0].startswith("readout_1") and configs[1].startswith("readout_0")


def test_time_of_flight_in_ticks(soc):
    sequence = [make_pulse("readout0", "readout", 6, 0, 0)]
    program = ExecutePulseSequence(
        soc, Config(ro_time_of_flight=200), sequence, [Qubit()]
    )
    assert program.ro_time_of_flight == pytest.approx(soc.cycles2us(200))


def fake_acquire(program, raw):
    """Replace acquire() with one that fills the raw buffer and records rounds.

    Each call adds 1000 times the call index to ``raw``, as qick overwrites the
    raw buffer at every round.
    """
    program.acquired_rounds = []

    def acquire(soc, rounds=1, progress=True):
        call = len(program.acquired_rounds)
        program.acquired_rounds.append(rounds)
        program.acc_buf = [raw + 1000 * call]
        return [program.acc_buf[0].mean(axis=program.avg_level)]

    program.acquire = acquire


def normalized(program, raw):
    ro_ch, ro = next(iter(program.ro_chs.items()))
    return raw / ro["length"] - program._ro_offset(ro_ch, ro.get("ro_config"))


@pytest.mark.parametrize("rounds", [1, 3])
def test_single_shots(soc, rounds):
    sequence = [
        make_pulse("readout0", "readout", 6, 0, 0),
        make_pulse("readout1", "readout", 6, 0, 0.1),
    ]
    reps = 5
    program = ExecutePulseSequence(
        soc, Config(reps=reps, rounds=rounds), sequence, [Qubit()]
    )
    raw = np.arange(reps * 2 * 2, dtype=float).reshape(reps, 2, 2)
    fake_acquire(program, raw)

    toti, totq = program.perform_experiment(None, average=False)

    # qick keeps the shots of the last round only: one round per acquire
    assert program.acquired_rounds == [1] * rounds
    # one adc, (readouts, shots), the rounds one after the other
    assert np.array(toti).shape == (1, 2, rounds * reps)
    for r in range(rounds):
        expected = normalized(program, raw + 1000 * r)
        for read in range(2):
            for shot in range(reps):
                index = r * reps + shot
                assert toti[0][read][index] == pytest.approx(expected[shot, read, 0])
                assert totq[0][read][index] == pytest.approx(expected[shot, read, 1])


def test_averages_use_qick_rounds(soc):
    sequence = [make_pulse("readout0", "readout", 6, 0, 0)]
    program = ExecutePulseSequence(soc, Config(reps=5, rounds=3), sequence, [Qubit()])
    fake_acquire(program, np.ones((5, 1, 2)))

    program.perform_experiment(None, average=True)

    assert program.acquired_rounds == [3]


@pytest.mark.parametrize("measurement_first", [False, True])
@pytest.mark.parametrize("measurement_dac", [6, 0])
def test_static_readout(soc_static, mocker, measurement_dac, measurement_first):
    """qibolab sends acquisitions without pulse on DAC 0."""
    sequence = [
        make_pulse("readout0", "readout", 6, 0, 0),
        Measurement(
            type="readout",
            frequency=100,
            start_delay=0,
            duration=0.1,
            dac=measurement_dac,
            adc=0,
        ),
    ]
    if measurement_first:
        sequence.reverse()
    program = ExecutePulseSequence(soc_static, Config(), sequence, [Qubit()])
    readout = program.ro_chs[0]
    assert (readout["freq"], readout["gen_ch"], readout["trigs"]) == (100, 6, 2)
    # the frequency is set by PYNQ, there is no tProc readout config
    assert list(program.pulses) == [f"readout0_{int(measurement_first)}"]

    soc = mocker.Mock()
    program.config_readouts(soc)
    ch, regs = soc.configure_readout.call_args.args
    assert ch == 0
    assert regs["f_rounded"] == pytest.approx(100, abs=0.01)


def test_readout_config_only_for_dynamic_readouts(soc):
    sequence = [make_pulse("readout0", "readout", 6, 0, 0)]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    dynamic = "tproc_ctrl" in soc["readouts"][0]
    assert bool(program.readout_config_names) is dynamic
    assert ("freq" in program.ro_chs[0]) is not dynamic
    # readout pulse, plus the readout config for dynamic readouts
    assert program.asm().count("WPORT_WR") == 1 + dynamic


@pytest.mark.parametrize(
    "field, value", [("frequency", 200), ("duration", 0.2), ("dac", 5)]
)
def test_static_readouts_on_one_adc_must_match(soc_static, field, value):
    sequence = [
        make_pulse("readout0", "readout", 6, 0, 0),
        make_pulse("readout1", "readout", 6, 0, 0.1),
    ]
    setattr(sequence[1], field, value)
    with pytest.raises(ValueError):
        ExecutePulseSequence(soc_static, Config(), sequence, [Qubit()])


def test_readouts_on_one_adc_must_share_duration(soc):
    sequence = [
        make_pulse("readout0", "readout", 6, 0, 0),
        make_pulse("readout1", "readout", 6, 0, 0, duration=0.2),
    ]
    with pytest.raises(ValueError):
        ExecutePulseSequence(soc, Config(), sequence, [Qubit()])


def test_dynamic_readout_config_per_frequency(soc_dynamic):
    sequence = [
        make_pulse("readout0", "readout", 6, 0, 0),
        make_pulse("readout1", "readout", 6, 0, 0.1),
        make_pulse("readout2", "readout", 6, 0, 0.1),
    ]
    sequence[1].frequency = 200
    program = ExecutePulseSequence(soc_dynamic, Config(), sequence, [Qubit()])
    names = program.readout_config_names
    assert names[0] == names[2] != names[1]
    freqs = [program.pulses[names[i]].params["freq"].start for i in range(3)]
    assert freqs == [100, 200, 100]


def test_multiplexed_static_readouts(soc_multiplexed, mocker):
    sequence = [
        make_pulse("readout0", "readout", 6, 0, 0),
        make_pulse("readout1", "readout", 6, 1, 0),
    ]
    sequence[1].frequency = 400
    program = ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])
    assert [program.ro_chs[adc]["freq"] for adc in (0, 1)] == [100, 400]
    assert not program.readout_config_names

    soc = mocker.Mock()
    program.config_readouts(soc)
    _, regs, _ = soc.config_mux_readout.call_args.args
    assert [reg["pfb_port"] for reg in regs] == [0, 1]
    freqs = [reg["f_rounded"] for reg in regs]
    assert freqs == pytest.approx([100, 400], abs=0.01)


def mux_readout(adc, frequency, start_delay=0, dac=6, **kw):
    pulse = make_pulse(f"readout{adc}", "readout", dac, adc, start_delay, **kw)
    pulse.frequency = frequency
    return pulse


def test_mux_detected_per_generator(soc_multiplexed, soc_static):
    sequence = [mux_readout(0, 100), mux_readout(1, 400)]
    mux = ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])
    assert mux.mux_group_pulses == ["mux_ro_6_0_1"]

    sequence = [make_pulse("readout0", "readout", 6, 0, 0)]
    plain = ExecutePulseSequence(soc_static, Config(), sequence, [Qubit()])
    assert plain.multi_ro_pulses == []
    assert "readout0_0" in plain.pulses


def test_mux_tones_and_masks(soc_multiplexed, mocker):
    sequence = [
        mux_readout(1, 400),
        mux_readout(0, 100),
        make_pulse("drive0", "drive", 3, None, 0),
        # equal to the second readout, but a separate acquisition
        mux_readout(0, 100, start_delay=0.1),
        mux_readout(0, 100, start_delay=0.1),
    ]
    program = ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])

    # one tone per ADC, in order of appearance
    tones = program.gen_chs[6]["mux_tones"]
    assert [tone["freq_rounded"] for tone in tones] == pytest.approx([400, 100])
    names = program.mux_group_pulses
    assert names == ["mux_ro_6_0_1", "mux_ro_6_1", "mux_ro_6_1"]
    masks = [program.pulses[name].waveforms[0].conf for name in names]
    assert masks == [0b11, 0b10, 0b10]
    assert [program.ro_chs[adc]["trigs"] for adc in (0, 1)] == [3, 1]

    # each tone is demodulated by the PFB output of its ADC
    soc = mocker.Mock()
    program.config_readouts(soc)
    _, regs, _ = soc.config_mux_readout.call_args.args
    ro_freqs = {reg["pfb_port"]: reg["f_rounded"] for reg in regs}
    for tone, adc in zip(tones, (1, 0)):
        port = soc_multiplexed["readouts"][adc]["pfb_port"]
        assert tone["freq_rounded"] == pytest.approx(ro_freqs[port])


@pytest.mark.parametrize("freqs", [(400, 450), (7226, 7300)])
def test_mux_mixer_centred_on_tones(soc_multiplexed, freqs):
    """qick's mux4 v2 generator has a digital mixer, the tones are offsets."""
    sequence = [mux_readout(0, freqs[0]), mux_readout(1, freqs[1])]
    program = ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])
    gen = program.gen_chs[6]
    assert gen["mixer_freq"]["rounded"] == pytest.approx(np.mean(freqs), abs=1)
    fs = soc_multiplexed["gens"][6]["fs"]
    assert gen["nqz"] == (1 if np.mean(freqs) < fs / 2 else 2)
    played = [tone["freq_rounded"] for tone in gen["mux_tones"]]
    assert played == pytest.approx(freqs, abs=0.1)


def test_mux_phase_is_reported(soc_multiplexed, caplog):
    """axis_sg_mux4_v2 has no tone phases."""
    sequence = [mux_readout(0, 100)]
    sequence[0].relative_phase = 90
    with caplog.at_level("WARNING"):
        ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])
    assert "phase" in caplog.text


def test_sequence_without_readouts(soc):
    """qick's streamer needs a readout channel."""
    sequence = [make_pulse("drive0", "drive", 3, None, 0)]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    program.acquire = None  # must not be reached
    with pytest.raises(RuntimeError, match="acquisition"):
        program.perform_experiment(soc)


def test_normal_and_mux_generators(soc_multiplexed):
    second_mux = copy.deepcopy(soc_multiplexed["gens"][6])
    second_mux.update(fullpath="axis_sg_mux4_v2_7", tproc_ch=7, dac="10")
    soc_multiplexed["gens"].append(second_mux)
    sequence = [
        make_pulse("drive0", "drive", 3, None, 0),
        mux_readout(0, 100),
        mux_readout(1, 400),
        mux_readout(2, 700, dac=7),
        mux_readout(3, 1000, dac=5),
    ]
    program = ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])
    assert [len(program.gen_chs[gen]["mux_tones"]) for gen in (6, 7)] == [2, 1]
    assert "mux_tones" not in program.gen_chs[5]
    assert program.mux_group_pulses == ["mux_ro_6_0_1", "mux_ro_7_0"]
    assert "readout3_4" in program.pulses
    assert [program.ro_chs[adc]["trigs"] for adc in range(4)] == [1, 1, 1, 1]


def test_mux_tone_limit(soc_multiplexed):
    soc_multiplexed["gens"][6]["n_tones"] = 2
    sequence = [mux_readout(adc, 100 + 300 * adc) for adc in range(3)]
    with pytest.raises(ValueError, match="2 tones"):
        ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])


def test_mux_tone_per_setting(soc_multiplexed):
    """A readout with a new amplitude takes another tone of the generator."""
    sequence = [
        mux_readout(0, 100),
        mux_readout(1, 400),
        make_pulse("drive0", "drive", 3, None, 0),
        mux_readout(0, 100),
        mux_readout(1, 400),
    ]
    sequence[3].amplitude = 0.3
    program = ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])
    tones = program.gen_chs[6]["mux_tones"]
    assert [tone["gain_rounded"] for tone in tones] == pytest.approx(
        [0.1, 0.1, 0.3], abs=1e-3
    )
    assert program.mux_group_pulses == ["mux_ro_6_0_1", "mux_ro_6_1_2"]
    masks = [
        program.pulses[name].waveforms[0].conf for name in program.mux_group_pulses
    ]
    assert masks == [0b011, 0b110]
    assert [program.ro_chs[adc]["trigs"] for adc in (0, 1)] == [2, 2]


def test_mux_static_readout_keeps_its_frequency(soc_multiplexed):
    """The PFB readouts are configured at declaration."""
    sequence = [mux_readout(0, 100), mux_readout(0, 200, start_delay=0.1)]
    with pytest.raises(ValueError, match="static"):
        ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])


def test_mux_tone_phases(soc_multiplexed):
    """Generators with tone phases play the phase of each readout."""
    soc_multiplexed["gens"][6].update(has_phase=True, b_phase=32)
    sequence = [mux_readout(0, 100), mux_readout(0, 100, start_delay=0.1)]
    sequence[1].relative_phase = 90
    program = ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])
    tones = program.gen_chs[6]["mux_tones"]
    assert [tone["phase_rounded"] for tone in tones] == pytest.approx([0, 90])
    assert program.mux_group_pulses == ["mux_ro_6_0", "mux_ro_6_1"]


def test_mux_phase_without_tone_phases(soc_multiplexed):
    """Without tone phases, readouts differing in phase share a tone."""
    sequence = [mux_readout(0, 100), mux_readout(0, 100, start_delay=0.1)]
    sequence[1].relative_phase = 90
    program = ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])
    assert len(program.gen_chs[6]["mux_tones"]) == 1


def test_mux_readout_must_be_rectangular(soc_multiplexed):
    sequence = [mux_readout(0, 100, cls=Gaussian, rel_sigma=5)]
    with pytest.raises(TypeError):
        ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])


def test_measurement_with_mux_readouts(soc_multiplexed):
    sequence = [
        mux_readout(0, 100),
        Measurement(
            type="readout", frequency=400, start_delay=0, duration=0.1, dac=6, adc=1
        ),
    ]
    program = ExecutePulseSequence(soc_multiplexed, Config(), sequence, [Qubit()])
    assert program.mux_group_pulses == ["mux_ro_6_0"]
    assert [program.ro_chs[adc]["trigs"] for adc in (0, 1)] == [1, 1]


def test_readout_config_waits_for_the_previous_acquisition(soc):
    """A new config must not retune an acquisition still running on the ADC."""
    sequence = [
        make_pulse("readout0", "readout", 6, 0, 0, duration=1.0),
        make_pulse("readout1", "readout", 6, 0, 1.0, duration=1.0),
    ]
    sequence[1].frequency = 200
    if "tproc_ctrl" not in soc["readouts"][0]:
        pytest.skip("static readouts have a single frequency")
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])

    now, configs, windows = 0.0, [], []
    for macro in program.macro_list:
        kind = type(macro).__name__
        if kind == "Delay":
            now += macro.t
        elif kind == "ConfigReadout":
            configs.append(now + macro.t)
        elif kind == "Trigger":
            windows.append((now + macro.t, now + macro.t + sequence[0].duration))
    assert len(configs) == 2
    assert configs[1] >= windows[0][1]


def test_readout_config_sent_before_the_trigger(soc):
    """The readout applies a config after a latency, it is sent with the pulse."""
    sequence = [make_pulse("readout0", "readout", 6, 0, 0.5, duration=1.0)]
    if "tproc_ctrl" not in soc["readouts"][0]:
        pytest.skip("static readouts are configured at declaration")
    program = ExecutePulseSequence(
        soc, Config(ro_time_of_flight=200), sequence, [Qubit()]
    )

    times = {
        type(macro).__name__: macro.t
        for macro in program.macro_list
        if type(macro).__name__ in ("ConfigReadout", "Trigger")
    }
    assert times["ConfigReadout"] == pytest.approx(0)
    assert times["Trigger"] == pytest.approx(program.ro_time_of_flight)
