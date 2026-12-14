"""Qibosoq server for qibolab-qick integration."""

import json
import logging
import os
import socket
import traceback
from socketserver import BaseRequestHandler, TCPServer
from typing import Dict, List, cast

import numpy as np
from qick import QickSoc

import qibosoq.configuration as cfg
from qibosoq.components.base import Config, OperationCode, Parameter, Qubit, Sweeper
from qibosoq.components.pulses import (
    Conditional,
    Element,
    Measurement,
    Pulse,
    SequenceItem,
    Shape,
)
from qibosoq.firmware import Firmware
from qibosoq.log import collect_warnings
from qibosoq.programs.pulse_sequence import ExecutePulseSequence, ExecutePulseSequenceV2
from qibosoq.programs.sweepers import ExecuteSweeps, execute_sweeps_v2

logger = logging.getLogger(cfg.MAIN_LOGGER_NAME)
qick_logger = logging.getLogger(cfg.PROGRAM_LOGGER_NAME)
MUX4_PHASE_BITS = 32


def load_pulse(element: Dict) -> Pulse:
    """Convert a pulse in dict form to its object."""
    return Shape[element["shape"].upper()].value(**element)


def load_element(element: Dict) -> Element:
    """Convert a pulse or a measurement in dict form to its object."""
    if "amplitude" in element:  # if element is a pulse
        return load_pulse(element)
    return Measurement(**element)


def load_elements(list_sequence: List[Dict]) -> List[SequenceItem]:
    """Convert a list of elements in dict form to a list of Pulse objects."""
    obj_sequence: List[SequenceItem] = []
    for element in list_sequence:
        if element.get("type") == "conditional":
            obj_sequence.append(
                Conditional(
                    measurement=load_element(element["measurement"]),
                    threshold=element["threshold"],
                    angle=element.get("angle", 0.0),
                    if_one=[load_pulse(p) for p in element.get("if_one", [])],
                    if_zero=[load_pulse(p) for p in element.get("if_zero", [])],
                    repeat=element.get("repeat", 1),
                )
            )
        else:
            obj_sequence.append(load_element(element))
    return obj_sequence


def load_sweeps(list_sweepers: List[Dict]) -> List[Sweeper]:
    """Convert a list of sweepers (in dict form) to a list of Sweeper objects."""
    sweepers = []
    for sweep in list_sweepers:
        converted_sweep = Sweeper(
            expts=sweep["expts"],
            parameters=[Parameter(par) for par in sweep["parameters"]],
            starts=np.array(sweep["starts"]),
            stops=np.array(sweep["stops"]),
            indexes=sweep["indexes"],
        )
        sweepers.append(converted_sweep)
    return sweepers


def load_weights(data: dict) -> Dict[int, np.ndarray]:
    """Convert the weights payload to {adc: complex weights}.

    The payload maps each ADC to the I and Q lists of its weights.
    """
    weights = {}
    for adc, values in data.get("weights", {}).items():
        if not isinstance(values, dict) or set(values) != {"i", "q"}:
            raise ValueError(f"The weights of ADC {adc} need an 'i' and a 'q' list.")
        i_vals = np.asarray(values["i"], dtype=float)
        q_vals = np.asarray(values["q"], dtype=float)
        if i_vals.ndim != 1 or i_vals.shape != q_vals.shape or len(i_vals) == 0:
            raise ValueError(
                f"The weights of ADC {adc} need non-empty 'i' and 'q' lists "
                "of the same length."
            )
        weights[int(adc)] = i_vals + 1j * q_vals
    return weights


def validate_sweeps_payload(data: dict) -> List[Dict]:
    """Validate and return sweeper payload for EXECUTE_SWEEPS."""
    if "sweepers" not in data:
        raise ValueError("Missing 'sweepers' payload for EXECUTE_SWEEPS.")

    sweepers = data["sweepers"]
    if not isinstance(sweepers, list) or len(sweepers) == 0:
        raise ValueError("'sweepers' must be a non-empty list for EXECUTE_SWEEPS.")

    required = {"expts", "parameters", "starts", "stops", "indexes"}
    for idx, sweep in enumerate(sweepers):
        if not isinstance(sweep, dict):
            raise ValueError(f"Sweeper at index {idx} must be a dictionary.")

        missing = required - set(sweep)
        if missing:
            missing_str = ", ".join(sorted(missing))
            raise ValueError(f"Sweeper at index {idx} is missing keys: {missing_str}.")

        if not isinstance(sweep["expts"], int) or sweep["expts"] <= 0:
            raise ValueError(f"Sweeper at index {idx} has invalid 'expts'.")

        for field in ("parameters", "starts", "stops", "indexes"):
            if not isinstance(sweep[field], list):
                raise ValueError(
                    f"Sweeper at index {idx} field '{field}' must be a list."
                )

        lengths = {
            "parameters": len(sweep["parameters"]),
            "starts": len(sweep["starts"]),
            "stops": len(sweep["stops"]),
            "indexes": len(sweep["indexes"]),
        }
        if any(length == 0 for length in lengths.values()):
            raise ValueError(f"Sweeper at index {idx} cannot have empty fields.")

        if len(set(lengths.values())) != 1:
            raise ValueError(
                f"Sweeper at index {idx} has inconsistent field lengths: {lengths}."
            )

    return sweepers


def log_program(program):
    """Log the assembly of a program in a new qick log file."""
    asm_prog = program.asm()
    qick_logger.handlers[0].doRollover()  # type: ignore
    qick_logger.info(asm_prog)


def execute_program(data: dict, qick_soc: QickSoc, firmware: Firmware) -> dict:
    """Create and execute qick programs.

    The programs are chosen by the tProc version of the loaded ``firmware``.

    Returns:
        (dict): dictionary with two keys (i, q) to lists of values
    """
    opcode = OperationCode(data["operation_code"])
    if opcode is OperationCode.GET_FIRMWARE_CONFIG:
        return qick_soc.get_cfg()
    args = []
    weights = load_weights(data)

    # soft_avgs is the deprecated name of rounds, still sent by older clients
    soft_avgs = data["cfg"].pop("soft_avgs", 1)
    if data["cfg"].get("rounds", 1) == 1:
        data["cfg"]["rounds"] = soft_avgs

    if firmware.tproc_version == 1:
        if weights:
            raise NotImplementedError("Weighted readouts need a tProc v2 firmware.")
        if any(elem.get("type") == "conditional" for elem in data["sequence"]):
            raise NotImplementedError("Conditionals need a tProc v2 firmware.")
        if opcode is OperationCode.EXECUTE_PULSE_SEQUENCE:
            programcls = ExecutePulseSequence
        elif opcode is OperationCode.EXECUTE_PULSE_SEQUENCE_RAW:
            programcls = ExecutePulseSequence
            # using rounds in acquire_decimated() to loop the same pulse sequence in QICK, aka soft_avg
            data["cfg"]["rounds"] = data["cfg"]["reps"]
            data["cfg"]["reps"] = 1
        elif opcode is OperationCode.EXECUTE_SWEEPS:
            programcls = ExecuteSweeps
            args = load_sweeps(validate_sweeps_payload(data))
        else:
            raise NotImplementedError(
                f"Operation code {data['operation_code']} not supported"
            )

        # remove ASMv2 specific keys from the config for tProc v1
        if "final_wait" in data["cfg"]:
            del data["cfg"]["final_wait"]
        if "initial_delay" in data["cfg"]:
            del data["cfg"]["initial_delay"]
        if "reps_innermost" in data["cfg"]:
            del data["cfg"]["reps_innermost"]

        program = programcls(
            qick_soc,
            Config(**data["cfg"]),
            # conditionals were rejected above
            cast(List[Element], load_elements(data["sequence"])),
            [Qubit(**qubit) for qubit in data["qubits"]],
            *args,
        )

        asm_prog = program.asm()
        qick_logger.handlers[0].doRollover()  # type: ignore
        qick_logger.info(asm_prog)

        num_instructions = len(program.prog_list)
        max_mem = qick_soc["tprocs"][0]["pmem_size"]
        if num_instructions > max_mem:
            raise MemoryError(
                f"The tproc has a max memory size of {max_mem}, "
                f"but the program had {num_instructions} instructions"
            )

        if opcode is OperationCode.EXECUTE_PULSE_SEQUENCE_RAW:
            results = program.acquire_decimated(  # pylint: disable=E1120
                qick_soc,
                load_pulses=True,
                progress=False,
            )
            toti = [[results[0][0].tolist()]]
            totq = [[results[0][1].tolist()]]
        else:
            # Note: Ensure perform_experiment is implemented in your BaseProgramV2
            toti, totq = program.perform_experiment(
                qick_soc,
                average=data["cfg"]["average"],
            )

    elif firmware.tproc_version == 2:
        if opcode is OperationCode.EXECUTE_PULSE_SEQUENCE:
            programcls = ExecutePulseSequenceV2
        elif opcode is OperationCode.EXECUTE_PULSE_SEQUENCE_RAW:
            programcls = ExecutePulseSequenceV2
            # using rounds in acquire_decimated() to loop the same pulse sequence in QICK, aka soft_avg
            data["cfg"]["rounds"] = data["cfg"]["reps"]
            data["cfg"]["reps"] = 1
        elif opcode is OperationCode.EXECUTE_SWEEPS:
            # sweeps the tProc cannot run need several programs
            toti, totq = execute_sweeps_v2(
                qick_soc,
                Config(**data["cfg"]),
                load_elements(data["sequence"]),
                [Qubit(**qubit) for qubit in data["qubits"]],
                *load_sweeps(validate_sweeps_payload(data)),
                weights=weights,
                average=data["cfg"].get("average", True),
                prepare=log_program,
            )
            return {"i": toti, "q": totq}
        else:
            raise NotImplementedError(
                f"Operation code {data['operation_code']} not supported"
            )

        program = programcls(
            qick_soc,
            Config(**data["cfg"]),
            load_elements(data["sequence"]),
            [Qubit(**qubit) for qubit in data["qubits"]],
            weights=weights,
        )
        log_program(program)

        if opcode is OperationCode.EXECUTE_PULSE_SEQUENCE_RAW:
            # rounds reruns the (reps=1) program in software and averages the
            # decimated traces; without it only a single un-averaged shot is kept.
            results = program.correct_decimated(
                program.acquire_decimated(
                    qick_soc, rounds=data["cfg"]["rounds"], progress=False
                )
            )
            if results:
                toti = [[results[0][..., 0].tolist()]]
                totq = [[results[0][..., 1].tolist()]]
            else:
                logger.info("results is empty, most likely there is no Readout")
                toti = None
                totq = None
        else:
            toti, totq = program.perform_experiment(
                qick_soc, average=data["cfg"].get("average", True)
            )
    else:
        raise RuntimeError(f"Unknown tProc version {firmware.tproc_version}")

    return {"i": toti, "q": totq}


class ConnectionHandler(BaseRequestHandler):
    """Handle requests to the server."""

    def receive_command(self) -> dict:
        """Receive commands from qibolab client.

        The communication protocol is:
        * first the server receives  a 4 bytes integer with the length
        of the message to actually receive
        * waits for the message and decode it
        * returns the unpcikled dictionary
        """
        count = int.from_bytes(self.request.recv(4), "big")
        received = self.request.recv(count, socket.MSG_WAITALL)
        data = json.loads(received)
        return data

    def handle(self):
        """Handle a connection to the server.

        * Receives command from client
        * Executes qick program
        * Return results
        """
        # set the server in non-blocking mode
        self.server.socket.setblocking(False)

        try:
            data = self.receive_command()
            with collect_warnings() as warnings:
                results = execute_program(
                    data, self.server.qick_soc, self.server.firmware
                )
            if warnings:
                results = {**results, "warnings": warnings}
        except Exception:  # pylint: disable=W0612,W0718
            logger.exception("")
            logger.error("Faling command: %s", data)
            results = traceback.format_exc()
            self.server.qick_soc.reset_gens()

        self.request.sendall(bytes(json.dumps(results), "utf-8"))


def fix_mux4_generators():
    """Let QickSoc load firmware with axis_sg_mux4 generators.

    qick leaves B_PHASE unset for AxisSgMux4V1/V2/V3, but asserts it for every
    pulsed generator, so QickSoc() fails on such firmware. These generators have
    no phase register, so any width works. Only a missing B_PHASE is set, so
    this does nothing on other firmware or once qick defines it.
    """
    # pylint: disable-next=import-outside-toplevel
    from qick.drivers import generator  # needs pynq, only on the board

    for name in ("AxisSgMux4V1", "AxisSgMux4V2", "AxisSgMux4V3"):
        driver = getattr(generator, name, None)
        if driver is not None and driver.B_PHASE is None:
            driver.B_PHASE = MUX4_PHASE_BITS


def log_initial_info(firmware: Firmware):
    """Log info regarding the loaded firmware."""
    logger.info("Server listening, PID %d", os.getpid())
    logger.info("Firmware loaded from %s", cfg.QICKSOC_LOCATION)
    for line in firmware.describe():
        logger.info("%s", line)


def serve(host, port):
    """Open the TCPServer and wait forever for connections."""
    # initialize QickSoc object (firmware and clocks)
    TCPServer.allow_reuse_address = True
    with TCPServer((host, port), ConnectionHandler) as server:
        fix_mux4_generators()
        server.qick_soc = QickSoc(
            bitfile=cfg.QICKSOC_LOCATION, external_clk=cfg.EXT_CLK
        )
        server.firmware = Firmware.from_soccfg(server.qick_soc)
        print(server.qick_soc)
        log_initial_info(server.firmware)
        server.serve_forever()
