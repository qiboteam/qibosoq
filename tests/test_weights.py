"""Weighted readout buffers (tProc v2)."""

import json
import logging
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
from qibosoq.programs.base import MAX_WEIGHT, WEIGHTED_BUFFER_GAIN
from qibosoq.programs.pulse_sequence import ExecutePulseSequenceV2
from qibosoq.programs.sweepers import ExecuteSweepsV2

qibosoq.configuration.MAIN_LOGGER_FILE = "/tmp/test_log_rfsoc.log"
qibosoq.configuration.PROGRAM_LOGGER_FILE = "/tmp/test_log2_rfsoc.log"
# a second handler on the same file (test_server.py adds one too) would keep it
# open during the rollover in execute_program, which fails on Windows
if not logging.getLogger(qibosoq.configuration.PROGRAM_LOGGER_NAME).handlers:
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


def weighted_buffer(program, ch, samples):
    """Output of a weighted buffer, per sample, as measured on hardware.

    The buffer reads I and Q swapped (a factor -j) and drops 16 bits of the
    products of the samples with the int16 weights. qick's default weights
    are 2**15-2. The samples carry the IQ offset of the readout.
    """
    weights = program.ro_chs[ch]["weights"]
    if weights is None:
        weights = np.tile([MAX_WEIGHT, 0], (samples.shape[-1], 1))
    offset = program._ro_offset(ch, program.ro_chs[ch].get("ro_config"))
    gain = -1j * (weights[:, 0] + 1j * weights[:, 1]) / 2**16
    return gain * (samples + offset * (1 + 1j))


def to_iq(values):
    return np.stack([values.real, values.imag], axis=-1)


def run_weighted(program, samples, average):
    """Acquire (reps, length) samples on readout 0 of a weighted buffer."""
    ro = program.ro_chs[0]
    offset = program._ro_offset(0, ro.get("ro_config"))
    # accumulated values, (reps, reads, 2)
    acc = to_iq(weighted_buffer(program, 0, samples).sum(axis=-1))[:, None, :]

    def acquire(soc, rounds=1, progress=True):
        program.acc_buf = [acc]
        return [acc.mean(axis=program.avg_level) / ro["length"] - offset]

    program.acquire = acquire
    return program.perform_experiment(None, average=average)


WEIGHTS = {
    "default": None,
    "constant": np.full(4, 0.5),
    "complex": np.exp(1j * np.linspace(0, np.pi, 4)) * 0.8,
}


@pytest.mark.parametrize("iq_offset", [0, -0.5])
@pytest.mark.parametrize("average", [True, False])
@pytest.mark.parametrize("weights", WEIGHTS.values(), ids=WEIGHTS.keys())
def test_weighted_buffer_result(average, weights, iq_offset):
    """The result is mean(w*x), undoing the gain and the offset of the buffer."""
    soc = weighted_soc(iq_offset=iq_offset)
    reps = 3
    program = ExecutePulseSequenceV2(
        soc,
        Config(reps=reps),
        [readout(0)],
        [Qubit()],
        weights=None if weights is None else {0: weights},
    )
    length = program.ro_chs[0]["length"]
    rng = np.random.default_rng(0)
    samples = rng.normal(size=(reps, length)) + 1j * rng.normal(size=(reps, length))
    loaded = program.ro_chs[0]["weights"]
    w = 1 if loaded is None else (loaded[:, 0] + 1j * loaded[:, 1]) / MAX_WEIGHT
    expected = (w * samples).mean(axis=-1)

    toti, totq = run_weighted(program, samples, average)

    if average:
        np.testing.assert_allclose(toti[0], [expected.mean().real])
        np.testing.assert_allclose(totq[0], [expected.mean().imag])
    else:
        np.testing.assert_allclose(toti[0][0], expected.real)
        np.testing.assert_allclose(totq[0][0], expected.imag)


@pytest.mark.parametrize("iq_offset", [0, -0.5])
@pytest.mark.parametrize("weights", WEIGHTS.values(), ids=WEIGHTS.keys())
def test_weighted_buffer_decimated(weights, iq_offset):
    """The decimated trace is w*x, sample by sample."""
    soc = weighted_soc(iq_offset=iq_offset)
    program = ExecutePulseSequenceV2(
        soc,
        Config(),
        [readout(0)],
        [Qubit()],
        weights=None if weights is None else {0: weights},
    )
    length = program.ro_chs[0]["length"]
    samples = np.exp(1j * np.arange(length)) * np.arange(length)
    offset = program._ro_offset(0, program.ro_chs[0].get("ro_config"))
    # qick removes the offset from the decimated trace
    trace = to_iq(weighted_buffer(program, 0, samples)) - offset
    loaded = program.ro_chs[0]["weights"]
    w = 1 if loaded is None else (loaded[:, 0] + 1j * loaded[:, 1]) / MAX_WEIGHT

    (corrected,) = program.correct_decimated([trace])

    np.testing.assert_allclose(corrected, to_iq(w * samples), atol=1e-9)


def test_plain_buffer_unchanged():
    soc = weighted_soc(weighted=(), iq_offset=-0.5)
    program = ExecutePulseSequenceV2(soc, Config(), [readout(0)], [Qubit()])
    trace = np.arange(8.0).reshape(4, 2)

    (corrected,) = program.correct_decimated([trace])

    np.testing.assert_array_equal(corrected, trace)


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
        (OperationCode.EXECUTE_PULSE_SEQUENCE, "qibosoq.server.ExecutePulseSequenceV2"),
        # sweeps are run by execute_sweeps_v2
        (OperationCode.EXECUTE_SWEEPS, "qibosoq.programs.sweepers.ExecuteSweepsV2"),
    ],
)
def test_execute_program_passes_weights(mocker, opcode, program):
    soc = weighted_soc()
    programcls = mocker.patch(program)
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


def test_execute_program_raw_corrected(mocker):
    """The RAW traces of a weighted buffer come back as w*x."""
    soc = weighted_soc()
    trace = np.array([[1.0, 2.0], [3.0, 4.0]])
    mocker.patch(
        "qick.asm_v2.AveragerProgramV2.acquire_decimated", return_value=[trace]
    )
    data = commands(OperationCode.EXECUTE_PULSE_SEQUENCE_RAW)
    del data["weights"]

    result = server.execute_program(data, soc, Firmware.from_soccfg(soc))

    expected = (trace @ np.array([1, 1j])) / WEIGHTED_BUFFER_GAIN
    np.testing.assert_allclose(result["i"], [[expected.real]])
    np.testing.assert_allclose(result["q"], [[expected.imag]])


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
