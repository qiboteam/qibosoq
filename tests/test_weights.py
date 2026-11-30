"""Weighted readout buffers (tProc v2)."""

import json
import pathlib

import numpy as np
import pytest
import qick

qick.QickSoc = None

import qibosoq
import qibosoq.server as server
from qibosoq.client import convert_commands
from qibosoq.components.base import (
    Config,
    OperationCode,
    Parameter,
    Qubit,
    Sweeper,
)
from qibosoq.components.pulses import Measurement, Rectangular
from qibosoq.firmware import Firmware
from qibosoq.log import define_loggers
from qibosoq.programs.base import MAX_WEIGHT
from qibosoq.programs.pulse_sequence import ExecutePulseSequenceV2
from qibosoq.programs.sweepers import ExecuteSweepsV2

qibosoq.configuration.MAIN_LOGGER_FILE = "/tmp/test_log_rfsoc.log"
qibosoq.configuration.PROGRAM_LOGGER_FILE = "/tmp/test_log2_rfsoc.log"
define_loggers()

CONFIGS = pathlib.Path(__file__).parent
WGT_MAXLEN = 64


def weighted_soc(file="qick_config_v2_dynamic.json", weighted=(0,), iq_offset=None):
    """Load a test config, giving a weighted buffer to the ``weighted`` readouts."""
    cfg = json.loads((CONFIGS / file).read_text())
    for ch in weighted:
        cfg["readouts"][ch].update(has_weights=True, wgt_maxlen=WGT_MAXLEN)
        if iq_offset is not None:
            cfg["readouts"][ch]["iq_offset"] = iq_offset
    soc = qick.QickConfig(cfg)
    soc.reset_gens = lambda: None
    return soc


def readout(adc, duration=0.1, dac=6):
    return Rectangular(
        frequency=100,
        amplitude=0.1,
        relative_phase=0,
        start_delay=0,
        duration=duration,
        name=f"readout{adc}",
        type="readout",
        dac=dac,
        adc=adc,
    )


def n_samples(soc, adc, duration=0.1):
    return soc.us2cycles(ro_ch=adc, us=duration)


def test_no_weights():
    soc = weighted_soc()
    program = ExecutePulseSequenceV2(soc, Config(), [readout(0)], [Qubit()])
    # qick loads its default weights (all ones)
    assert program.ro_chs[0]["weights"] is None


def test_weights_scaled_to_int16():
    soc = weighted_soc()
    length = n_samples(soc, 0)
    values = np.linspace(-1, 1, length) + 0.5j

    program = ExecutePulseSequenceV2(
        soc, Config(), [readout(0)], [Qubit()], weights={0: values}
    )

    weights = program.ro_chs[0]["weights"]
    assert weights.dtype == np.int16
    assert weights.shape == (length, 2)
    np.testing.assert_array_equal(weights[:, 0], np.round(values.real * MAX_WEIGHT))
    np.testing.assert_array_equal(weights[:, 1], np.round(values.imag * MAX_WEIGHT))


def test_weights_resampled_to_readout_length():
    soc = weighted_soc()
    program = ExecutePulseSequenceV2(
        soc, Config(), [readout(0)], [Qubit()], weights={0: np.array([0.5, 0.5])}
    )

    weights = program.ro_chs[0]["weights"]
    assert weights.shape == (n_samples(soc, 0), 2)
    assert set(weights[:, 0]) == {round(0.5 * MAX_WEIGHT)}
    assert set(weights[:, 1]) == {0}


def test_weights_on_static_readout():
    soc = weighted_soc("qick_config_v2_standard.json")
    program = ExecutePulseSequenceV2(
        soc, Config(), [readout(0)], [Qubit()], weights={0: np.ones(4)}
    )
    assert program.ro_chs[0]["weights"].shape == (n_samples(soc, 0), 2)


def test_weights_on_measurement():
    soc = weighted_soc()
    measurement = Measurement(
        type="readout", frequency=100, start_delay=0, duration=0.1, adc=0, dac=6
    )
    program = ExecutePulseSequenceV2(
        soc, Config(), [measurement], [Qubit()], weights={0: np.ones(4)}
    )
    assert program.ro_chs[0]["weights"] is not None


def test_weights_with_sweeps():
    soc = weighted_soc()
    sweeper = Sweeper(
        expts=3, parameters=[Parameter.AMPLITUDE], starts=[0], stops=[0.5], indexes=[0]
    )
    program = ExecuteSweepsV2(
        soc, Config(), [readout(0)], [Qubit()], sweeper, weights={0: np.ones(4)}
    )
    assert program.ro_chs[0]["weights"] is not None


def test_weights_without_weighted_buffer():
    soc = weighted_soc(weighted=())
    with pytest.raises(ValueError, match="no weighted buffer"):
        ExecutePulseSequenceV2(
            soc, Config(), [readout(0)], [Qubit()], weights={0: np.ones(4)}
        )


def test_weights_without_readout():
    soc = weighted_soc(weighted=(0, 1))
    with pytest.raises(ValueError, match="no readout on ADC 1"):
        ExecutePulseSequenceV2(
            soc, Config(), [readout(0)], [Qubit()], weights={1: np.ones(4)}
        )


@pytest.mark.parametrize("value", [1.5, -1.5, 1.5j, -1.5j])
def test_weights_out_of_range(value):
    soc = weighted_soc()
    with pytest.raises(ValueError, match="between -1 and 1"):
        ExecutePulseSequenceV2(
            soc, Config(), [readout(0)], [Qubit()], weights={0: np.array([value])}
        )


@pytest.mark.parametrize("weights", [None, {0: np.ones(4)}])
def test_readout_longer_than_weights(weights):
    """The samples after wgt_maxlen would use stale weights."""
    soc = weighted_soc()
    duration = 1.0
    assert n_samples(soc, 0, duration) > WGT_MAXLEN
    with pytest.raises(ValueError, match=f"at most {WGT_MAXLEN} weights"):
        ExecutePulseSequenceV2(
            soc, Config(), [readout(0, duration)], [Qubit()], weights=weights
        )


def test_unweighted_buffer_keeps_long_readouts():
    soc = weighted_soc(weighted=())
    program = ExecutePulseSequenceV2(soc, Config(), [readout(0, 1.0)], [Qubit()])
    assert 0 in program.ro_chs


def fake_acquire(program, raw):
    """Replace acquire() with one returning qick's normalized averages."""

    def acquire(soc, rounds=1, progress=True):
        program.acc_buf = [raw]
        ro = program.ro_chs[0]
        avg = raw.mean(axis=program.avg_level) / ro["length"]
        return [avg - program._ro_offset(0, ro.get("ro_config"))]

    program.acquire = acquire


@pytest.mark.parametrize("average", [True, False])
@pytest.mark.parametrize("value, correction", [(0.5, -0.25), (1.0, 0.0)])
def test_offset_with_weights(average, value, correction):
    """qick removes the offset as if all weights were 1."""
    soc = weighted_soc(iq_offset=-0.5)
    reps = 3
    program = ExecutePulseSequenceV2(
        soc,
        Config(reps=reps),
        [readout(0)],
        [Qubit()],
        weights={0: np.full(4, value)},
    )
    raw = np.arange(reps * 2, dtype=float).reshape(reps, 1, 2)
    fake_acquire(program, raw)

    toti, totq = program.perform_experiment(None, average=average)

    ro = program.ro_chs[0]
    plain = raw / ro["length"] - program._ro_offset(0, ro.get("ro_config"))
    if average:
        plain = plain.mean(axis=0)
        np.testing.assert_allclose(toti[0], plain[..., 0] + correction)
        np.testing.assert_allclose(totq[0], plain[..., 1] + correction)
    else:
        np.testing.assert_allclose(toti[0][0], plain[:, 0, 0] + correction)
        np.testing.assert_allclose(totq[0][0], plain[:, 0, 1] + correction)


def test_offset_without_weights():
    soc = weighted_soc(iq_offset=-0.5)
    program = ExecutePulseSequenceV2(soc, Config(), [readout(0)], [Qubit()])
    assert program.weights_offset(0) == 0


# server


def test_load_weights():
    data = {"weights": {"0": {"i": [0.1, 0.2], "q": [0.3, 0.4]}}}
    weights = server.load_weights(data)
    assert list(weights) == [0]
    np.testing.assert_allclose(weights[0], [0.1 + 0.3j, 0.2 + 0.4j])


def test_load_weights_missing():
    assert server.load_weights({}) == {}


@pytest.mark.parametrize(
    "values",
    [
        [0.1, 0.2],
        {"i": [0.1]},
        {"i": [0.1, 0.2], "q": [0.3]},
        {"i": [], "q": []},
        {"i": [[0.1]], "q": [[0.3]]},
    ],
)
def test_load_weights_malformed(values):
    with pytest.raises(ValueError, match="weights of ADC 0"):
        server.load_weights({"weights": {"0": values}})


def commands(opcode=OperationCode.EXECUTE_PULSE_SEQUENCE, **extra):
    return {
        "operation_code": opcode,
        "cfg": {"reps": 10, "average": True},
        "sequence": [
            {
                "shape": "rectangular",
                "frequency": 100,
                "amplitude": 0.1,
                "relative_phase": 0,
                "start_delay": 0,
                "duration": 0.1,
                "name": "readout0",
                "type": "readout",
                "dac": 6,
                "adc": 0,
            }
        ],
        "qubits": [{"bias": 0.0, "dac": None}],
        "weights": {"0": {"i": [0.5, 0.5], "q": [0.0, 0.0]}},
        **extra,
    }


@pytest.mark.parametrize(
    "opcode, program",
    [
        (OperationCode.EXECUTE_PULSE_SEQUENCE, "ExecutePulseSequenceV2"),
        (OperationCode.EXECUTE_SWEEPS, "ExecuteSweepsV2"),
    ],
)
def test_execute_program_passes_weights(mocker, opcode, program):
    soc = weighted_soc()
    programcls = mocker.patch.object(server, program)
    programcls.return_value.asm.return_value = ""
    programcls.return_value.perform_experiment.return_value = ([], [])
    extra = {}
    if opcode is OperationCode.EXECUTE_SWEEPS:
        extra["sweepers"] = [
            {
                "expts": 3,
                "parameters": [Parameter.AMPLITUDE.value],
                "starts": [0],
                "stops": [0.5],
                "indexes": [0],
            }
        ]

    server.execute_program(commands(opcode, **extra), soc, Firmware.from_soccfg(soc))

    weights = programcls.call_args.kwargs["weights"]
    np.testing.assert_allclose(weights[0], [0.5, 0.5])


def test_execute_program_weights_v1():
    soc = qick.QickConfig(str(CONFIGS / "qick_config_standard.json"))
    with pytest.raises(NotImplementedError, match="tProc v2"):
        server.execute_program(commands(), soc, Firmware.from_soccfg(soc))


# client


def test_convert_commands_weights():
    obj = {
        "operation_code": OperationCode.EXECUTE_PULSE_SEQUENCE,
        "cfg": Config(),
        "sequence": [readout(0)],
        "qubits": [Qubit()],
        "weights": {0: np.array([0.1 + 0.3j, 0.2 + 0.4j])},
    }
    converted = convert_commands(obj)

    assert converted["weights"] == {0: {"i": [0.1, 0.2], "q": [0.3, 0.4]}}
    # the server receives the ADCs as strings
    sent = json.loads(json.dumps(converted))
    np.testing.assert_allclose(server.load_weights(sent)[0], obj["weights"][0])
