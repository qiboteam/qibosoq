"""Conditional elements: measure, then play pulses depending on the result."""

import json
import pathlib
from dataclasses import asdict

import numpy as np
import pytest
import qick

qick.QickSoc = None

import qibosoq.server as server
from qibosoq.client import convert_commands
from qibosoq.components.base import Config, OperationCode, Parameter, Qubit, Sweeper
from qibosoq.components.pulses import (
    Conditional,
    Drag,
    Measurement,
    Rectangular,
    flatten_sequence,
)
from qibosoq.firmware import Firmware
from qibosoq.programs.base import READOUT_PHASE_SIGN
from qibosoq.programs.pulse_sequence import ExecutePulseSequenceV2
from qibosoq.programs.sweepers import ExecuteSweepsV2, execute_sweeps_v2

CONFIGS = pathlib.Path(__file__).parent


def load_soc(file="qick_config_v2_dynamic.json", weighted=()):
    cfg = json.loads((CONFIGS / file).read_text())
    for ch in weighted:
        cfg["readouts"][ch].update(has_weights=True, wgt_maxlen=64)
    return qick.QickConfig(cfg)


def pulse(name, type="drive", dac=1, adc=None, start_delay=0, duration=0.04, **kw):
    return Rectangular(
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


def readout(name="readout", adc=0, start_delay=0):
    return pulse(name, "readout", dac=6, adc=adc, start_delay=start_delay, duration=0.1)


def reset(threshold=0.5, angle=0.3, repeat=1, if_one=None, if_zero=None, adc=0):
    return Conditional(
        measurement=readout("reset_readout", adc=adc),
        threshold=threshold,
        angle=angle,
        if_one=[pulse("rx")] if if_one is None else if_one,
        if_zero=[] if if_zero is None else if_zero,
        repeat=repeat,
    )


def program(sequence, soc=None, config=None):
    return ExecutePulseSequenceV2(
        soc or load_soc(), config or Config(), sequence, [Qubit()]
    )


# --- components and serialization ---


def test_flatten_keeps_the_indexes_of_the_sequence():
    conditional = reset(if_one=[pulse("rx")], if_zero=[pulse("ry")])
    final = readout("final")
    flat, conditionals = flatten_sequence([conditional, final])
    # the measurement takes the place of the conditional, branches go last
    assert flat == [
        conditional.measurement,
        final,
        *conditional.if_one,
        *conditional.if_zero,
    ]
    assert conditionals == {id(conditional.measurement): conditional}
    assert conditional.start_delay == conditional.measurement.start_delay


def test_load_elements_round_trip():
    conditional = Conditional(
        measurement=Measurement(
            type="readout", frequency=100, start_delay=0.1, duration=0.1, adc=0, dac=6
        ),
        threshold=1.5,
        angle=0.2,
        if_one=[
            Drag(
                frequency=100,
                amplitude=0.1,
                relative_phase=0,
                start_delay=0,
                duration=0.04,
                name="rx",
                type="drive",
                dac=1,
                adc=None,
                rel_sigma=0.2,
                beta=0.1,
            )
        ],
        repeat=2,
    )
    sequence = [conditional, readout("final")]
    sent = json.loads(json.dumps([asdict(elem) for elem in sequence]))
    assert server.load_elements(sent) == sequence


def test_convert_commands_with_a_conditional():
    sweeper = Sweeper(
        expts=3, parameters=[Parameter.AMPLITUDE], starts=[0], stops=[1], indexes=[1]
    )
    commands = {
        "operation_code": OperationCode.EXECUTE_SWEEPS,
        "cfg": Config(),
        "sequence": [reset(), readout("final")],
        "qubits": [Qubit()],
        "sweepers": [sweeper],
    }
    converted = convert_commands(commands)
    assert converted["sequence"][0]["type"] == "conditional"


def test_tproc_v1_rejects_conditionals():
    soc = load_soc("qick_config_standard.json")
    commands = {
        "operation_code": OperationCode.EXECUTE_PULSE_SEQUENCE,
        "cfg": asdict(Config()),
        "sequence": [asdict(reset(adc=0)), asdict(readout("final"))],
        "qubits": [asdict(Qubit())],
    }
    with pytest.raises(NotImplementedError, match="tProc v2"):
        server.execute_program(commands, soc, Firmware.from_soccfg(soc))


# --- validation ---


@pytest.mark.parametrize(
    "conditional, message",
    [
        (reset(repeat=0), "repeat"),
        (reset(if_one=[readout("inner")]), "drive pulses"),
        (reset(if_zero=[pulse("flux", type="flux", dac=2)]), "drive pulses"),
        (
            Conditional(measurement=pulse("rx"), threshold=0, if_one=[]),
            "readout",
        ),
    ],
)
def test_invalid_conditionals(conditional, message):
    with pytest.raises(ValueError, match=message):
        program([conditional])


def test_static_readouts_are_rejected():
    with pytest.raises(NotImplementedError, match="configured by the tProc"):
        program([reset()], soc=load_soc("qick_config_v2_standard.json"))


def test_multiplexed_readouts_are_rejected():
    soc = load_soc("qick_config_v2_multiplexed.json")
    with pytest.raises(NotImplementedError):
        program([reset()], soc=soc)


# --- compilation ---


def test_branching_program():
    prog = program([reset(), readout("final")])
    asm = prog.asm()
    tproc_ch = prog.soccfg["readouts"][0]["tproc_ch"]
    assert f"DPORT_RD p{tproc_ch}" in asm
    assert "conditional_0_0_zero" in asm
    # the conditioning readout is read once per shot, with the final one
    assert prog.ro_chs[0]["trigs"] == 2
    # the reset pulse is registered once
    assert "rx_2" in prog.pulses


def test_repeat_measures_every_time():
    prog = program([reset(repeat=3), readout("final")])
    asm = prog.asm()
    assert prog.ro_chs[0]["trigs"] == 4
    assert asm.count("DPORT_RD") == 3
    for rep in range(3):
        assert f"conditional_0_{rep}_zero" in asm


def test_readout_phase_rotates_the_conditioning_readout_only():
    angle = 0.3
    prog = program([reset(angle=angle), readout("final")])
    configs = prog.readout_config_names
    assert configs[0] != configs[1]
    phase = prog.pulses[configs[0]].params["phase"]
    assert phase.start == pytest.approx(READOUT_PHASE_SIGN * np.degrees(angle))
    assert "phase" not in prog.pulses[configs[1]].params
    # sent again with the final readout, which follows the conditional
    assert {0, 1} <= prog.readout_config_changes


def test_readout_after_a_conditional_sends_its_config_at_its_start():
    prog = program([reset(), readout("final")])
    assert prog.readout_config_time(1) == 0.0


def test_branch_schedule():
    if_one = [pulse("a", duration=0.05), pulse("b", start_delay=0.02, duration=0.1)]
    if_zero = [pulse("c", start_delay=0.01, duration=0.03)]
    one, zero, length = Conditional(
        measurement=readout(), threshold=0, if_one=if_one, if_zero=if_zero
    ).schedule()
    assert one == pytest.approx([0.0, 0.02])
    assert zero == pytest.approx([0.01])
    assert length == pytest.approx(0.12)


def test_empty_branches_take_no_time():
    assert Conditional(measurement=readout(), threshold=0).schedule() == ([], [], 0.0)


@pytest.mark.parametrize("weighted", [(), (0,)])
@pytest.mark.parametrize("angle", [0.0, 0.7, -2.5])
@pytest.mark.parametrize("threshold", [-3.0, 0.4, 12.0])
def test_tproc_decision_matches_qibolab_classification(weighted, angle, threshold):
    """The tProc tests a raw sum: it must agree with the returned single shots.

    qibolab classifies a shot as 1 when cos(angle) I - sin(angle) Q > threshold.
    The raw values are those of the readout rotated by its phase, the returned
    ones are rotated back.
    """
    soc = load_soc(weighted=weighted)
    prog = program([reset(threshold=threshold, angle=angle)], soc=soc)
    component, raw_threshold, test = prog.feedback_test(0, threshold)

    rng = np.random.default_rng(0)
    length = prog.ro_chs[0]["length"]
    reps = 400
    # raw sums around the threshold, (reps, reads, 2)
    centre = np.array(prog.raw_value(0, threshold + 0j))
    raw = np.round(centre + rng.normal(scale=3 * length, size=(reps, 1, 2)))
    prog.acc_buf = [raw]
    toti, totq = prog.collect_shots()
    i, q = np.array(toti[0][0]), np.array(totq[0][0])
    rotated = np.cos(angle) * i - np.sin(angle) * q
    qibolab = rotated > threshold

    value = raw[:, 0, {"I": 0, "Q": 1}[component]]
    jump_to_zero = value < raw_threshold if test == "<" else value >= raw_threshold
    assert 0 < qibolab.sum() < reps
    # a sum exactly at the threshold is a 0, qibolab's rounding may say 1
    ties = np.isclose(rotated, threshold, rtol=0, atol=1e-9)
    np.testing.assert_array_equal(~jump_to_zero[~ties], qibolab[~ties])
    assert np.all(jump_to_zero[ties])


def test_returned_values_are_rotated_back():
    angle = 0.7
    prog = program([reset(angle=angle), readout("final")])
    length = prog.ro_chs[0]["length"]
    offset = prog._ro_offset(0, prog.ro_chs[0].get("ro_config"))
    # the conditioning readout sees the signal rotated by its phase
    signal = 2.0 + 1.0j
    rotated = signal * np.exp(1j * angle)
    sums = np.array([[rotated.real, rotated.imag], [signal.real, signal.imag]])
    raw = (sums + offset) * length

    prog.acc_buf = [raw[None]]
    toti, totq = prog.collect_shots()
    for read in range(2):
        assert toti[0][read][0] == pytest.approx(signal.real)
        assert totq[0][read][0] == pytest.approx(signal.imag)

    prog.acquire = lambda soc, rounds=1, progress=True: [
        np.moveaxis(raw / length - offset, -2, 0)
    ]
    toti, totq = prog.perform_experiment(None, average=True)
    assert np.array(toti[0]) == pytest.approx([signal.real] * 2)
    assert np.array(totq[0]) == pytest.approx([signal.imag] * 2)


def test_feedback_latency_moves_the_branches():
    early = program([reset()], config=Config(feedback_latency=0.1)).asm()
    late = program([reset()], config=Config(feedback_latency=0.5)).asm()
    assert early != late


def wait_line(asm):
    return next(line.strip() for line in asm.splitlines() if "WAIT" in line)


def test_other_readouts_do_not_delay_the_decision():
    """A longer readout playing at the same time must not move the decision."""
    long_readout = pulse("long", "readout", dac=6, adc=1, duration=2.0)
    alone = program([reset()]).asm()
    together = program([long_readout, reset()]).asm()
    assert wait_line(together) == wait_line(alone)


# --- sweeps ---


def test_sweeps_of_conditionals_are_rejected():
    sweeper = Sweeper(
        expts=3, parameters=[Parameter.AMPLITUDE], starts=[0], stops=[1], indexes=[0]
    )
    soc = load_soc()
    with pytest.raises(NotImplementedError, match="conditional"):
        ExecuteSweepsV2(soc, Config(), [reset(), readout("final")], [Qubit()], sweeper)
    with pytest.raises(NotImplementedError, match="conditional"):
        execute_sweeps_v2(
            soc, Config(), [reset(), readout("final")], [Qubit()], sweeper
        )


def test_sweep_after_a_conditional():
    sweeper = Sweeper(
        expts=3,
        parameters=[Parameter.AMPLITUDE],
        starts=[0.1],
        stops=[0.3],
        indexes=[1],
    )
    sequence = [reset(), readout("final")]
    prog = ExecuteSweepsV2(load_soc(), Config(), sequence, [Qubit()], sweeper)
    gain = prog.pulses[prog.pulse_name(sequence[1])].params["gain"]
    assert gain.start == pytest.approx(0.1)
    assert prog.ro_chs[0]["trigs"] == 2


@pytest.mark.parametrize("branch", ["if_one", "if_zero"])
def test_negative_start_delay_in_a_branch_is_rejected(branch):
    conditional = reset(**{branch: [pulse("rx", start_delay=-0.01)]})
    with pytest.raises(ValueError, match="Negative start_delay"):
        program([conditional])
