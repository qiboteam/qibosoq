Usage instructions
==================

After the installation, there are several configuration parameter that one could want to change (IP address of the server, port of the server, path of logs...).
These changes can be done with enviromental variables.
A list of the configurable variables (with values set to the default ones) is the following:

.. code-block:: bash

   # server address
   export QIBOSOQ_HOST=192.168.0.81
   # server port
   export QIBOSOQ_PORT=6000
   # main logger path
   export QIBOSOQ_MAIN_LOGGER_FILE=/home/xilinx/logs/qibosoq.log
   # main logger name
   export QIBOSOQ_MAIN_LOGGER_NAME=qibosoq_logger
   # program logger path
   export QIBOSOQ_PROGRAM_LOGGER_FILE=/home/xilinx/logs/program.log
   # program logger name
   export QIBOSOQ_PROGRAM_LOGGER_NAME=qick_logger
   # bitstream path, a tProc v2 firmware (default: the firmware of the board in firmwares/)
   export QIBOSOQ_BITSTREAM=<path_to_qibosoq>/firmwares/zcu216_weighted/qick_216_weighted.bit
   # is an external clock used as a reference?
   export QIBOSOQ_EXT_CLK=False

.. note::

    Boolean values in the configuration should be written in string form: True/False.

.. note::

    By default, the server loads the firmware of its board from the ``firmwares`` folder of the repository,
    chosen by the ``BOARD`` environment variable that PYNQ sets (``ZCU216`` or ``RFSoC4x2``).
    This works when ``qibosoq`` is installed from its source, the firmwares are not part of the package.
    Otherwise, or to load another firmware, set ``QIBOSOQ_BITSTREAM``: the ``.hwh`` file must be next to the bitstream, with the same name.

Running the server
""""""""""""""""""

To run the server:

.. code-block:: bash

    nohup sudo -E python -m qibosoq &
    sudo -E python -m qibosoq  # or with on-screen output

When it starts, the server loads the bitstream and detects the firmware from it: the tProcessor and, channel by channel, the generators (e.g. multiplexed or not) and the readouts (e.g. tProc-controlled or not, with a weighted buffer or not).
No configuration is needed for this, and the detected firmware is written in the log file.
The server refuses to start if the firmware does not have a tProc v2 (see :ref:`supported-firmware`).
Clients can read the same information with :func:`qibosoq.client.get_firmware_config`.

The warnings that qick and qibosoq log while running a program are written in the main log file and sent back to the client with the results.
The client logs each of them as a warning of the ``qibosoq.client`` logger, prefixed by ``Board:``.

To close the server you will need to find the PID of the process (present in the second line of the log file) and:

.. code-block:: bash

    sudo kill PID

Useful aliases
""""""""""""""

We suggest to add to your ``.bashrc`` some aliases to speed up the process.

.. warning::
    Note that with ``server-run-bkg`` the sudo password is not requested, but if the shell does not have sudo privileges it will fail.

Some examples are:

.. code-block:: bash

    alias server-run-bkg="nohup sudo -E python -m qibosoq &"  # run the server in detached mode
    alias server-pid="cat /home/xilinx/logs/qibosoq.log | head -2 | tail -1 | awk '{print \$9}'"  # prints PID

    # print PID of server running in bkg (if it is running)
    serverinfo () {
      num=$(sudo netstat -lnp | grep 6000 | wc -l)

      if [ $num == 1 ]
      then
          echo "Server running at PID $(server-pid)"
      else
          echo "No running server"
      fi
    }

    # close the server running in bkg (if it is running)
    serverclose () {
      num=$(sudo netstat -lnp | grep 6000 | wc -l)

      if [ $num == 1 ]
      then
          echo "Closing server"
          sudo kill $(server-pid)
      else
          echo "No running server"
      fi
    }

External clock reference
""""""""""""""""""""""""

It is possible to provide an external clock reference to the board, allowing all clocks to be synchronized with other instruments.

- For the **RFSoC4x2**, connect a 10 MHz reference to the **CLK_IN** SMA input.
- For the **ZCU111**, provide a 12.8 MHz reference on **External_REF_CLK**.
- For the **ZCU216**, supply a 10 MHz reference to **INPUT_REF_CLK**.

Note that, for the external reference to be detected, the environment variable `QIBOSOQ_EXT_CLK` must be set to `True`.
