Communication protocol
======================

Originally conceived as a component of ``Qibolab``, ``Qibosoq``, has since evolved into an independent entity, no longer reliant on ``Qibolab`` for its functionality.
Due to is standalone nature, it can now be utilized by any application that adheres to the ``Qibosoq`` communication protocol.

For the user, leveraging the ``qibosoq.client`` module, it is not strictly required to know the communication protocol.

Receiving commands
""""""""""""""""""

The protocol for receiving commands, from the server point of view, is composed of two section:

* an initial handshake
* a single serialized commands dictionary is send

In the initial handshake, qibosoq expects 4 bytes representing, in the big endian byte-ordering, an integer N.
This integer is the size, in bytes, of the command dictionary that the server has to receive just after the handshake.

After the handshake, Qibosoq will wait to receive extacly N bytes.
These bytes represent the commands and are converted back to dictionary form using ``json.loads``.

The dictionary has to contain the following elements:


.. code-block::

    commands = {
        "operation_code": int,
        "cfg": {
            "soft_avgs": int,
            "reps": int,
            "relaxation_time": int,
            "ro_time_of_flight": int,
            "average": bool,
        }
        "sequence": list,
        "qubits": list,
    }

If the operation code is ``OperationCode.EXECUTE_SWEEPS = 3`` then also another list has to be provided

.. code-block::

    commands = {
        ...
        "sweepers": list
    }

The operation codes that execute a program also accept optional weights, for the readouts with a weighted buffer (tProc v2 only):

.. code-block::

    commands = {
        ...
        "weights": dict
    }

If the operation code is ``OperationCode.GET_FIRMWARE_CONFIG = 4``, the dictionary needs only the operation code:

.. code-block::

    commands = {"operation_code": 4}

Let's now analyze element by element every key and value contained in the dictionary.


operation_code
--------------

The operation code can be an int from 1 to 4, but it is better to initially have it as a :class:`qibosoq.components.base.OperationCode` instance.
Therefore, it can assume four different values:

#. EXECUTE_PULSE_SEQUENCE: to execute an arbitrary pulse sequence (with a ``AveragerQickProgram``) and a standard integrated acquisition
#. EXECUTE_PULSE_SEQUENCE_RAW: to execute an arbitrary pulse sequence, but with a non integrated acquistion
#. EXECUTE_SWEEPS: to execute experiments that involve sweepers, fast scan of pulse parameters, with a ``NDAveragerQickProgram``
#. GET_FIRMWARE_CONFIG: to read the configuration of the firmware loaded on the board, without executing any program

.. code-block:: python

    from qibosoq.components.base import OperationCode

    commands = {
        ...
        "operation_code": OperationCode.EXECUTE_PULSE_SEQUENCE
    }


cfg
---

The ``cfg`` key corresponds to another, nested, dictionary.
This can be easily obtained from a :class:`qibosoq.components.base.Config` object.

.. code-block:: python

    from qibosoq.components.base import Config
    from dataclasses import asdict

    cfg = Config(...)
    commands = {
        ...
        "cfg": asdict(cfg),
    }

Just after qibosoq has received all the data, it converts ``cfg`` back into is object form.


sequence
--------

The ``sequence`` key links to list of :class:`qibosoq.components.pulses.Element` objects in the form of dictionaries (Elements are usually pulses, but can also be just measurements).
Also this dictionary can be obtained with ``asdict``.

.. code-block:: python

    from qibosoq.components.pulses import Rectangular, Drag
    from dataclasses import asdict

    sequence = []
    sequence.append(Rectangular(...))
    sequence.append(Drag(...))

    commands = {
        ...
        "sequence": [asdict(pulse) for pulse in sequence],
    }


Note that ``qibosoq``, for Pulse object in dictionary form, will convert these elements back to the respective shape objects, so a general :class:`qibosoq.components.pulses.Pulse` will raise an error.


qubits
------

The ``qubits`` key links to list of :class:`qibosoq.components.base.Qubit` objects in the form of dictionaries.
Also this dictionary can be obtained with ``asdict``.

.. code-block:: python

    from qibosoq.components.base import Qubit
    from dataclasses import asdict

    qubits = []
    qubits.append(Qubit(...))
    qubits.append(Qubit(...))

    commands = {
        ...
        "qubits": [asdict(qubit) for qubit in qubits],
    }


sweepers
--------

This key is used and requested only if operation_code is ``EXECUTE_SWEEPS`` and is a list of :class:`qibosoq.components.base.Sweeper` objects in dictionary form:

.. code-block:: python

    from qibosoq.components.base import Sweeper
    from dataclasses import asdict

    sweepers= []
    sweepers.append(Sweeper(...))
    sweepers.append(Sweeper(...))

    commands = {
        ...
        "sweepers": [asdict(sweep) for sweep in sweepers],
    }

For each sweeper dictionary:

* ``expts`` must be a positive integer.
* ``parameters``, ``starts``, ``stops`` and ``indexes`` must all be non-empty lists.
* ``parameters``, ``starts``, ``stops`` and ``indexes`` must all have the same length.

If these constraints are not respected, ``EXECUTE_SWEEPS`` requests are rejected with a clear error message.


weights
-------

This optional key gives the weights of the readouts with a weighted buffer, which weights each sample before averaging them.
It maps each ADC to the I and Q lists of its weights:

.. code-block:: python

    commands = {
        ...
        "weights": {
            0: {"i": [0.1, 0.5, 1.0, ...], "q": [0.0, 0.2, 0.0, ...]},
        },
    }

JSON turns the ADC keys into strings, and the server converts them back to integers.
With :func:`qibosoq.client.convert_commands`, the weights can be given as a complex array for each ADC.

For each ADC:

* ``i`` and ``q`` must be non-empty lists of the same length, with values between -1 and 1. A weight of 1 leaves the sample as it is.
* the readout must have a weighted buffer. :func:`qibosoq.client.get_firmware_config` tells which readouts have one (``has_weights``) and how many weights they hold (``wgt_maxlen``).
* the sequence must have a readout on that ADC.

The weights are resampled to the length of the readout, in samples of the readout output (``f_output``).
A weights array taken from a raw acquisition of the same readout is therefore used as it is.
All the readouts of an ADC share the same weights, since a program declares each ADC once.

On a weighted buffer, a readout cannot be longer than ``wgt_maxlen`` samples, even without weights, since the remaining samples would be weighted by stale values.
Without weights, all the weights are 1 and the results are the same as with a standard buffer.

A weighted buffer returns the average of ``w * x`` over the readout, with ``x`` the samples and ``w`` the complex weights (not their conjugate).
Raw acquisitions return ``w * x`` sample by sample.
The buffer itself scales its results by ``-j/2``. The server undoes this, together with the readout offset, so the results do not depend on it.


average
-------

This is just a simple boolean value, that indicates to qibosoq whether or no average the results.


.. code-block:: python

    commands = {
        ...
        "average": True,
    }


Sending results
"""""""""""""""

For every possible ``operation_code``, ``qibosoq`` has to return some values.
For the operation codes that execute a program, these are returned in a json-serialized dictionary:

.. code-block:: python

    results = {"i": list, "q": list}
    to_send = bytes(json.dumps(results), "utf-8")


The value of "i" and "q" are the measured quandrature values.
The shape of "i" ("q") is

* for operation_code ``EXECUTE_PULSE_SEQUENCE`` and ``EXECUTE_PULSE_SEQUENCE_RAW``
    * if ``average`` is false: (adc_channels, number_of_readouts, number_of_shots)
    * if ``average`` is true: (adc_channels, number_of_readouts)
* for operation_code ``EXECUTE_SWEEPS``
    * if ``average`` is false: (adc_channels, number_of_readouts, number_of_points, number_of_shots)
    * if ``average`` is true: (adc_channels, number_of_readouts, number_of_points)

For operation_code ``GET_FIRMWARE_CONFIG``, the server returns instead the configuration dictionary of the board, as given by ``QickSoc.get_cfg()``.
It describes the tProcessor, the generators, the readouts and their buffers (for example, whether a buffer is weighted).
The client can rebuild the ``qick.QickConfig`` object from it, which is what :func:`qibosoq.client.get_firmware_config` does.

Note that the server can also send a different thing: errors.
When the server encounters an error, in the communication protocol, in the json de-serialization or during the execution, it does not crash but raises an error that get's logged in the server and sent through the open socket so that also the client can see it.
