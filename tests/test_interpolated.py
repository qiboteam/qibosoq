"""Interpolated generators (axis_sg_int4_v2): a mixer and a DDS of f_dds = fs / 4."""

import json
import pathlib

import pytest
import qick

qick.QickSoc = None

from qibosoq.components.base import Config, Parameter, Qubit, Sweeper
from qibosoq.components.pulses import Gaussian, Rectangular
from qibosoq.firmware import Firmware
from qibosoq.programs.pulse_sequence import ExecutePulseSequence
from qibosoq.programs.sweepers import ExecuteSweeps, execute_sweeps, is_software_sweeper

INT4 = 3
"""Interpolated generator of the test firmware."""
F_DDS = 6881.28 / 4


@pytest.fixture
def soc():
    """ZCU216 test firmware with generators 3 and 4 interpolated.

    The configuration of an axis_sg_int4_v2 is the one qick builds for it.
    """
    path = pathlib.Path(__file__).parent / "qick_config_v2_dynamic.json"
    cfg = json.loads(path.read_text())
    for ch in (3, 4):
        gen = cfg["gens"][ch]
        gen.update(
            type="axis_sg_int4_v2",
            fs=6881.28,
            f_fabric=430.08,
            interpolation=4,
            f_dds=F_DDS,
            fdds_div=gen["fs_div"] * 4,
            samps_per_clk=1,
            maxv_scale=0.9,
            has_mixer=True,
            b_dds=32,
            b_phase=32,
            maxlen=16384,
            complex_env=True,
        )
    return qick.QickConfig(cfg)


def pulse(name, frequency, start_delay=0.0, cls=Rectangular, type="drive", **kw):
    return cls(
        frequency=frequency,
        amplitude=0.5,
        relative_phase=0,
        start_delay=start_delay,
        duration=0.1,
        name=name,
        type=type,
        dac=INT4,
        adc=None,
        **kw,
    )


def readout():
    return Rectangular(
        frequency=100,
        amplitude=0.5,
        relative_phase=0,
        start_delay=0.1,
        duration=0.1,
        name="ro",
        type="readout",
        dac=6,
        adc=0,
    )


def mixer(program, ch=INT4):
    return program.gen_chs[ch]["mixer_freq"]["rounded"]


def frequency_sweep(start, stop, expts=3):
    return Sweeper(
        expts=expts,
        parameters=[Parameter.FREQUENCY],
        starts=[start],
        stops=[stop],
        indexes=[0],
    )


def test_firmware_dds_range(soc):
    assert Firmware.from_soccfg(soc).gens[INT4].f_dds == pytest.approx(F_DDS)


def test_mixer_centred_on_the_pulses(soc):
    sequence = [pulse("a", 5000), pulse("b", 5800, 0.1), readout()]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    assert mixer(program) == pytest.approx(5400)


def test_pulses_beyond_the_dds_range(soc):
    sequence = [pulse("a", 5000), pulse("b", 7000, 0.1), readout()]
    with pytest.raises(ValueError, match="DDS"):
        ExecutePulseSequence(soc, Config(), sequence, [Qubit()])


def test_shaped_pulses(soc):
    sequence = [pulse("g", 5000, cls=Gaussian, rel_sigma=5), readout()]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit()])
    assert mixer(program) == pytest.approx(5000)


def test_sweep_in_the_tproc_centres_the_mixer(soc):
    sequence = [pulse("a", 5000), readout()]
    sweeper = frequency_sweep(5000, 5800)
    firmware = Firmware.from_soccfg(soc)
    assert not is_software_sweeper(firmware, sequence, [Qubit()], sweeper)
    program = ExecuteSweeps(soc, Config(), sequence, [Qubit()], sweeper)
    assert mixer(program) == pytest.approx(5400)
    freq = program.pulses[program.pulse_name(sequence[0])].params["freq"]
    assert (freq.minval(), freq.maxval()) == pytest.approx((5000, 5800))


def test_sweep_beyond_the_dds_range_is_unrolled(soc, mocker):
    """The DDS would wrap: each point centres the mixer again."""
    sequence = [pulse("a", 5000), readout()]
    sweeper = frequency_sweep(4000, 6000)
    firmware = Firmware.from_soccfg(soc)
    assert is_software_sweeper(firmware, sequence, [Qubit()], sweeper)

    mixers = []

    def perform(self, soc, average=True):
        mixers.append(mixer(self))
        return [[0.0]], [[0.0]]

    mocker.patch.object(ExecuteSweeps, "perform_experiment", perform)
    execute_sweeps(soc, Config(), sequence, [Qubit()], sweeper)
    assert mixers == pytest.approx([4000, 5000, 6000])


def test_sweep_with_other_pulses_on_the_generator(soc):
    """The other frequencies of the generator count for the DDS range."""
    sequence = [pulse("a", 5000), pulse("b", 6500, 0.1), readout()]
    firmware = Firmware.from_soccfg(soc)
    sweeper = frequency_sweep(5000, 5500)
    assert not is_software_sweeper(firmware, sequence, [Qubit()], sweeper)
    sweeper = frequency_sweep(4500, 5000)
    assert is_software_sweeper(firmware, sequence, [Qubit()], sweeper)


@pytest.mark.parametrize("cls, kw", [(Rectangular, {}), (Gaussian, {"rel_sigma": 5})])
def test_flux_pulses(soc, cls, kw):
    """Flux pulses play at 0 Hz, the mixer too."""
    sequence = [pulse("flux", 0, cls=cls, type="flux", **kw), readout()]
    program = ExecutePulseSequence(soc, Config(), sequence, [Qubit(bias=0.1, dac=INT4)])
    assert mixer(program) == 0
