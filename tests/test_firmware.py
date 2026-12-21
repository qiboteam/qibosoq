import json
import pathlib

import pytest
import qick

from qibosoq.firmware import Firmware, GeneratorInfo, ReadoutInfo

CONFIGS = pathlib.Path(__file__).parent


def load_cfg(file):
    return json.loads((CONFIGS / file).read_text())


@pytest.mark.parametrize(
    "file",
    [
        "qick_config_v2_standard.json",
        "qick_config_v2_multiplexed.json",
        "qick_config_v2_dynamic.json",
    ],
)
def test_tproc_version(file):
    assert Firmware.from_soccfg(load_cfg(file)).tproc_version == 2


def test_tproc_v1_is_detected():
    """qibosoq refuses tProc v1 firmware, but still tells it apart."""
    cfg = load_cfg("qick_config_v2_standard.json")
    cfg["tprocs"] = [{"type": "axis_tproc64x32_x8"}]
    assert Firmware.from_soccfg(cfg).tproc_version == 1


def test_from_qickconfig():
    soccfg = qick.QickConfig(str(CONFIGS / "qick_config_v2_standard.json"))
    assert Firmware.from_soccfg(soccfg) == Firmware.from_soccfg(soccfg.get_cfg())


@pytest.mark.parametrize("tprocs", [[], [{"type": "unknown_tproc"}]])
def test_unknown_tproc(tprocs):
    cfg = load_cfg("qick_config_v2_standard.json")
    cfg["tprocs"] = tprocs
    with pytest.raises(RuntimeError, match="No tProcessor"):
        Firmware.from_soccfg(cfg)


def test_generators():
    firmware = Firmware.from_soccfg(load_cfg("qick_config_v2_multiplexed.json"))

    assert len(firmware.gens) == 7
    assert firmware.gens[0] == GeneratorInfo(
        type="axis_signal_gen_v6",
        is_mux=False,
        n_tones=1,
        has_mixer=False,
        f_dds=pytest.approx(6389.76),
    )
    assert firmware.gens[6] == GeneratorInfo(
        type="axis_sg_mux4_v2",
        is_mux=True,
        n_tones=4,
        has_mixer=True,
        f_dds=pytest.approx(1720.32),
    )


def test_dds_range_without_f_dds():
    """f_dds is fs / interpolation in qick, older configurations miss it."""
    cfg = load_cfg("qick_config_v2_multiplexed.json")
    for gen in cfg["gens"]:
        del gen["f_dds"]
    cfg["gens"][6]["interpolation"] = 4
    gens = Firmware.from_soccfg(cfg).gens
    assert gens[0].f_dds == pytest.approx(cfg["gens"][0]["fs"])
    assert gens[6].f_dds == pytest.approx(cfg["gens"][6]["fs"] / 4)

    del cfg["gens"][0]["fs"]
    assert Firmware.from_soccfg(cfg).gens[0].f_dds is None


def test_no_mux_generators():
    firmware = Firmware.from_soccfg(load_cfg("qick_config_v2_standard.json"))
    assert not any(gen.is_mux for gen in firmware.gens)


@pytest.mark.parametrize(
    "file, ro_type, tproc_controlled",
    [
        ("qick_config_v2_standard.json", "axis_readout_v2", False),
        ("qick_config_v2_multiplexed.json", "axis_pfb_readout_v2", False),
        ("qick_config_v2_dynamic.json", "axis_dyn_readout_v1", True),
    ],
)
def test_readouts(file, ro_type, tproc_controlled):
    firmware = Firmware.from_soccfg(load_cfg(file))
    for readout in firmware.readouts:
        assert readout == ReadoutInfo(
            ro_type=ro_type,
            avgbuf_type="axis_avg_buffer",
            tproc_controlled=tproc_controlled,
            has_weights=False,
            wgt_maxlen=0,
        )


def test_weighted_readout():
    cfg = load_cfg("qick_config_v2_dynamic.json")
    cfg["readouts"][1].update(has_weights=True, wgt_maxlen=1024)

    firmware = Firmware.from_soccfg(cfg)

    assert not firmware.readouts[0].has_weights
    assert firmware.readouts[1].has_weights
    assert firmware.readouts[1].wgt_maxlen == 1024


def test_describe():
    cfg = load_cfg("qick_config_v2_multiplexed.json")
    cfg["readouts"][1].update(has_weights=True, wgt_maxlen=1024)
    lines = Firmware.from_soccfg(cfg).describe()

    assert lines[0] == "tProc v2"
    assert "gen 6: axis_sg_mux4_v2 (multiplexed, 4 tones)" in lines
    assert "gen 0: axis_signal_gen_v6" in lines
    assert "readout 0: axis_pfb_readout_v2, axis_avg_buffer (static)" in lines
    assert (
        "readout 1: axis_pfb_readout_v2, axis_avg_buffer (static, weighted, 1024 weights)"
        in lines
    )
