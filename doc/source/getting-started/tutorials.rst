Examples
========

Let's now do some examples of how to use ``Qibosoq``.
Note that, for these examples to be run, the Qibosoq server needs to be running and reachable from the client.

A standard program will be executed with something like:

.. testsetup:: python

   import numpy as np
   import qibosoq.client as qiboclient

   def pass_func(commands, host, port):
      try:
        if "sweepers" in commands:
          return [[1, 2, 3]], [[6, 7, 8]]

        measurements = [i for i in commands["sequence"] if i.type=="readout"]
        if len(measurements) == 1:
          return [[1]], [[2]]
        if len(measurements) == 2:
          if measurements[0].adc == measurements[1].adc:
            return [[1, 5]], [[2, 9]]
          else:
            return [[1], [5]], [[2], [9]]
      except:
        return None, None

   qiboclient.execute = pass_func
   some_object = None

.. testcode:: python

    import json
    import socket

    from qibosoq.client import execute

    HOST = "192.168.0.200"
    PORT = 6000

    server_commands = {
        "operation_code": some_object,
        "cfg": some_object,
        "sequence": some_object,
        "qubits": [some_object],
    }

    i_values, q_values = execute(server_commands, HOST, PORT)

Reading the firmware configuration
""""""""""""""""""""""""""""""""""

Before sending any program, a client can ask the server which firmware is loaded on the board.
The :func:`qibosoq.client.get_firmware_config` function returns a ``qick.QickConfig`` object, which lists the tProcessor, the generators and the readouts of the board:

.. code-block:: python

    from qibosoq.client import get_firmware_config

    soccfg = get_firmware_config(HOST, PORT)

    print(soccfg)  # human-readable description of the firmware
    for ch, readout in enumerate(soccfg["readouts"]):
        print(ch, readout["ro_type"], readout["has_weights"])

``qick`` warns if the ``qick`` versions of the client and of the board are different.

Execution of a sequence of pulses
"""""""""""""""""""""""""""""""""

To send a simple pulse sequence, we just needed to define all the server_commands to be sent with the ``qibosoq_execute`` function:

.. testcode:: python

    from qibosoq.client import execute
    from qibosoq.components.base import (
        Qubit,
        OperationCode,
        Config
    )
    from qibosoq.components.pulses import Rectangular

    pulse_1 = Rectangular(
                frequency = 5400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0,
                duration = 0.04,
                name = "drive_pulse",
                type = "drive",
                dac = 0,
                adc = None
    )

    pulse_2 = Rectangular(
                frequency = 6400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0.04,
                duration = 2,
                name = "readout_pulse",
                type = "readout",
                dac = 1,
                adc = 0
    )

    sequence = [pulse_1, pulse_2]
    config = Config()
    qubit = Qubit()

    server_commands = {
        "operation_code": OperationCode.EXECUTE_PULSE_SEQUENCE,
        "cfg": config,
        "sequence": sequence,
        "qubits": [qubit],
    }

    i, q = execute(server_commands, HOST, PORT)

    print(f"{i} + 1j * {q}")

.. testoutput:: python

    [[1]] + 1j * [[2]]

For multiple readout pulses, on the same dac:

.. testcode:: python

    from qibosoq.client import execute
    from qibosoq.components.base import (
        Qubit,
        OperationCode,
        Config,
        Parameter
    )
    from qibosoq.components.pulses import Rectangular

    pulse_1 = Rectangular(
                frequency = 6400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0,
                duration = 0.04,
                name = "readout_pulse_0",
                type = "readout",
                dac = 1,
                adc = 0
    )

    pulse_2 = Rectangular(
                frequency = 6400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0.04,
                duration = 2,
                name = "readout_pulse",
                type = "readout",
                dac = 1,
                adc = 0
    )

    sequence = [pulse_1, pulse_2]
    config = Config()
    qubit = Qubit()

    server_commands = {
        "operation_code": OperationCode.EXECUTE_PULSE_SEQUENCE,
        "cfg": config,
        "sequence": sequence,
        "qubits": [qubit],
    }

    i, q = execute(server_commands, HOST, PORT)

    print(f"{i} + 1j * {q}")

.. testoutput:: python

    [[1, 5]] + 1j * [[2, 9]]


While if the measurement is done on a different adc the result will be slightly different:

.. testcode:: python

    from qibosoq.client import execute
    from qibosoq.components.base import (
        Qubit,
        OperationCode,
        Config,
        Parameter
    )
    from qibosoq.components.pulses import Rectangular

    pulse_1 = Rectangular(
                frequency = 6400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0,
                duration = 0.04,
                name = "readout_pulse_0",
                type = "readout",
                dac = 2,
                adc = 1
    )

    pulse_2 = Rectangular(
                frequency = 6400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0.04,
                duration = 2,
                name = "readout_pulse",
                type = "readout",
                dac = 1,
                adc = 0
    )

    sequence = [pulse_1, pulse_2]
    config = Config()
    qubit = Qubit()

    server_commands = {
        "operation_code": OperationCode.EXECUTE_PULSE_SEQUENCE,
        "cfg": config,
        "sequence": sequence,
        "qubits": [qubit],
    }

    i, q = execute(server_commands, HOST, PORT)

    print(f"{i} + 1j * {q}")

.. testoutput:: python

    [[1], [5]] + 1j * [[2], [9]]

Execution of a sweeper experiment
"""""""""""""""""""""""""""""""""

A sweeper is a fast scan on a pulse parameter, executed on the FPGA logic to maximize the speed.

.. testcode:: python

    from qibosoq.client import execute
    from qibosoq.components.base import (
        Qubit,
        OperationCode,
        Config,
        Sweeper,
        Parameter
    )
    from qibosoq.components.pulses import Rectangular

    pulse_1 = Rectangular(
                frequency = 5400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0,
                duration = 0.04,
                name = "drive_pulse",
                type = "drive",
                dac = 0,
                adc = None
    )

    pulse_2 = Rectangular(
                frequency = 6400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0.04,
                duration = 2,
                name = "readout_pulse",
                type = "readout",
                dac = 1,
                adc = 0
    )

    sequence = [pulse_1, pulse_2]
    config = Config()
    qubit = Qubit()

    sweeper = Sweeper(
                parameters = [Parameter.AMPLITUDE],
                indexes = [0],
                starts = [0],
                stops = [1],
                expts = 100
    )

    server_commands = {
        "operation_code": OperationCode.EXECUTE_SWEEPS,
        "cfg": config,
        "sequence": sequence,
        "qubits": [qubit],
        "sweepers": [sweeper],
    }

    i, q = execute(server_commands, HOST, PORT)

    print(f"{i} + 1j * {q}")

.. testoutput:: python

    [[1, 2, 3]] + 1j * [[6, 7, 8]]


Weighted readouts
"""""""""""""""""

On a firmware with weighted buffers (tProc v2), each readout sample can be weighted before the average, for example with an optimal integration kernel.
The weights are given for each ADC, as complex values with I and Q between -1 and 1, in the ``weights`` key of the commands:

.. code-block:: python

    import numpy as np

    from qibosoq.client import execute, get_firmware_config

    soccfg = get_firmware_config(HOST, PORT)
    readout = soccfg["readouts"][0]
    assert readout["has_weights"]

    # weights for a readout of 1 us, at most readout["wgt_maxlen"] samples
    n_samples = int(1 * readout["f_output"])
    kernel = np.exp(-np.linspace(0, 3, n_samples)) * np.exp(1j * np.pi / 4)

    server_commands = {
        "operation_code": OperationCode.EXECUTE_PULSE_SEQUENCE,
        "cfg": config,
        "sequence": sequence,
        "qubits": [qubit],
        "weights": {0: kernel},
    }

    i, q = execute(server_commands, HOST, PORT)

The weights are resampled to the readout length, so their number of samples does not need to match it exactly.

Example of a qubit spectroscopy
"""""""""""""""""""""""""""""""

As a real example, let's perform a qubit spectroscopy experiment.

We first import all the needed ``qibosoq`` components and ``matplotlib`` for plotting:

.. testcode:: python

    import numpy as np

    from qibosoq.client import execute
    from qibosoq.components.base import (
        Qubit,
        OperationCode,
        Config,
        Sweeper,
        Parameter
    )
    from qibosoq.components.pulses import Rectangular

In a qubit spectroscopy experiment we send two pulses: the first drives a qubit but has a variable frequency (we will use a sweeper) and the second is a fix readout pulse.

.. testcode:: python

    pulse_1 = Rectangular(
                frequency = 5400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0,
                duration = 0.04,
                name = "drive_pulse",
                type = "drive",
                dac = 0,
                adc = None
    )

    pulse_2 = Rectangular(
                frequency = 6400, #MHz
                amplitude = 0.05,
                relative_phase = 0,
                start_delay = 0.04,
                duration = 2,
                name = "readout_pulse",
                type = "readout",
                dac = 1,
                adc = 0
    )

    sequence = [pulse_1, pulse_2]

Next, we can define the sweeper:

.. testcode:: python

   from qibosoq.components.base import Sweeper, Parameter

   sweeper = Sweeper(
               parameters = [Parameter.FREQUENCY],
               indexes = [0],
               starts = [4154],
               stops = [4185],
               expts = 150
   )

Now we can define the :class:`qibosoq.components.base.Config` object and our :class:`qibosoq.components.base.Qubit` object:

.. testcode:: python

    config = Config(
        relaxation_time = 10,
        reps = 2000
    )
    qubit = Qubit(
        bias = 0.1,
        dac = 3
    )

And we can execute and plot the results:

.. testcode:: python

    server_commands = {
        "operation_code": OperationCode.EXECUTE_SWEEPS,
        "cfg": config,
        "sequence": sequence,
        "qubits": [qubit],
        "sweepers": [sweeper],
    }

    i, q = execute(server_commands, HOST, PORT)

And we can plot the final rsults with:

.. code-block:: python

    import matplotlib.pyplot as plt

    frequency = np.linspace(sweeper.starts[0], sweeper.stops[0], sweeper.expts)
    results = np.array((i[0][0]) + 1j * np.array(q[0][0]))
    plt.plot(frequency, np.abs(results))

.. image:: qubit_spectroscopy.png
