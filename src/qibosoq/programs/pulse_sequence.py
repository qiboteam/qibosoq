"""Program used by qibosoq to execute sequences."""

from qick.asm_v2 import AveragerProgramV2

from qibosoq.components.pulses import Pulse
from qibosoq.programs.flux import FluxProgram


class ExecutePulseSequence(FluxProgram, AveragerProgramV2):
    """Class to execute arbitrary PulseSequences."""

    def _initialize(self, cfg):
        """Execute once before the reps loop.

        Declares generators and readouts, then pre-registers all pulse
        waveforms so that _body can fire them without calling add_pulse.
        """
        self.declare_gen_and_ro(self.pulse_sequence)
        self.register_bias_pulses()

        for pulse in self.sequence:
            if pulse.type == "flux":
                self._register_flux_pulse(pulse)
            elif pulse.type == "drive":
                self.add_pulse_to_register(pulse)
            elif (
                pulse.type == "readout"
                and isinstance(pulse, Pulse)
                and pulse.adc is not None
                and not self.is_mux_gen(pulse.dac)
            ):
                self.add_pulse_to_register(pulse)

        self.register_mux_readout_groups()

    def _body(self, cfg):
        """Execute inside the hardware repetitions loop. Plays the pulse sequence."""
        self.play_sequence()
