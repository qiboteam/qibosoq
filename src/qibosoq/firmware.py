"""Description of the firmware loaded on the board.

The generator and readout IPs are read, channel by channel, from the qick
configuration of the board.
"""

from dataclasses import dataclass
from typing import List, Mapping, Optional, Tuple

TPROC_VERSIONS = {"axis_tproc64x32_x8": 1, "qick_processor": 2}
"""tProcessor IP type to tProc version."""


def dds_range(gen: Mapping) -> Optional[float]:
    """Return the frequency range of the DDS of a generator (MHz).

    qick defines it as fs / interpolation, which gives it for configurations
    without it.
    """
    if "f_dds" in gen:
        return gen["f_dds"]
    if "fs" in gen:
        return gen["fs"] / gen.get("interpolation", 1)
    return None


@dataclass(frozen=True)
class GeneratorInfo:
    """Generator (DAC) IP of a channel."""

    type: str
    is_mux: bool
    """Whether the generator plays several tones at once."""
    n_tones: int
    """Number of tones played at once, 1 if the generator is not multiplexed."""
    has_mixer: bool
    f_dds: Optional[float]
    """Frequency range of the DDS (MHz), None if the configuration misses it.

    A generator with a mixer plays only within mixer +- f_dds / 2.
    """

    @classmethod
    def from_cfg(cls, gen: Mapping) -> "GeneratorInfo":
        """Read the generator from its qick configuration."""
        return cls(
            type=gen["type"],
            is_mux="n_tones" in gen,
            n_tones=gen.get("n_tones", 1),
            has_mixer=gen["has_mixer"],
            f_dds=dds_range(gen),
        )

    def describe(self) -> str:
        """Return a short description of the generator."""
        if self.is_mux:
            return f"{self.type} (multiplexed, {self.n_tones} tones)"
        return self.type


@dataclass(frozen=True)
class ReadoutInfo:
    """Readout (ADC) IP of a channel, with its buffer."""

    ro_type: str
    avgbuf_type: str
    tproc_controlled: bool
    """Whether the tProc configures the readout.

    The others (static readouts, e.g. PFB) are configured by PYNQ, once per program.
    """
    has_weights: bool
    """Whether the buffer weights the samples before averaging them."""
    wgt_maxlen: int
    """Maximum number of weights, 0 if the buffer is not weighted."""

    @classmethod
    def from_cfg(cls, readout: Mapping) -> "ReadoutInfo":
        """Read the readout from its qick configuration."""
        has_weights = readout.get("has_weights", False)
        return cls(
            ro_type=readout["ro_type"],
            avgbuf_type=readout["avgbuf_type"],
            tproc_controlled="tproc_ctrl" in readout,
            has_weights=has_weights,
            wgt_maxlen=readout["wgt_maxlen"] if has_weights else 0,
        )

    def describe(self) -> str:
        """Return a short description of the readout."""
        features = ["dynamic" if self.tproc_controlled else "static"]
        if self.has_weights:
            features.append(f"weighted, {self.wgt_maxlen} weights")
        return f"{self.ro_type}, {self.avgbuf_type} ({', '.join(features)})"


@dataclass(frozen=True)
class Firmware:
    """tProcessor, generators and readouts of the loaded firmware."""

    tproc_version: int
    gens: Tuple[GeneratorInfo, ...]
    """Generators, indexed by generator channel."""
    readouts: Tuple[ReadoutInfo, ...]
    """Readouts, indexed by readout channel."""

    @classmethod
    def from_soccfg(cls, soccfg: Mapping) -> "Firmware":
        """Detect the firmware from a qick configuration (QickConfig or dict)."""
        tprocs = soccfg["tprocs"]
        if not tprocs or tprocs[0]["type"] not in TPROC_VERSIONS:
            raise RuntimeError("No tProcessor found")
        return cls(
            tproc_version=TPROC_VERSIONS[tprocs[0]["type"]],
            gens=tuple(GeneratorInfo.from_cfg(gen) for gen in soccfg["gens"]),
            readouts=tuple(ReadoutInfo.from_cfg(ro) for ro in soccfg["readouts"]),
        )

    def describe(self) -> List[str]:
        """Return one line for the tProcessor and one for each channel."""
        lines = [f"tProc v{self.tproc_version}"]
        lines += [f"gen {ch}: {gen.describe()}" for ch, gen in enumerate(self.gens)]
        lines += [
            f"readout {ch}: {ro.describe()}" for ch, ro in enumerate(self.readouts)
        ]
        return lines
