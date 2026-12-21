Installation instructions
=========================

``Qibosoq`` is fully compatible with Python >=3.10, <3.14.

Installing with pip
"""""""""""""""""""

This is the raccomended approach in order to install ``Qibosoq``.

.. code-block:: bash

    pip install qibosoq

.. warning::
    For running qibosoq on board, sudo privileges are required, so the installation must be done with:
.. code-block:: bash

    sudo -i python -m pip install qibosoq

Installing from source
""""""""""""""""""""""

In order to install ``qibosoq`` from source, you have to clone the GitHub repository with:

.. code-block:: bash

    git clone https://github.com/qiboteam/qibosoq.git
    cd qibosoq

Now the installation can be done in normal mode or in developer mode (using ``poetry``):

.. code-block:: bash

    pip install .  # normal mode
    poetry install  # developer mode

.. warning::
    For running qibosoq on board, sudo privileges are required, so the installation must be done with:
.. code-block:: bash

    sudo -E python -m pip install <path_to_qibosoq>  # normal mode
    sudo -E python -m poetry install <path_to_qibosoq> # developer mode

Finally, if Poetry cannot be used on the board, the provided installation script installs ``qibosoq`` in developer mode
in the PYNQ virtual environment (``/usr/local/share/pynq-venv``). It must be run via sudo:

.. code-block:: bash

    sudo <path_to_qibosoq>/qibosoq/dev-install.bash

And to uninstall it:

.. code-block:: bash

    sudo <path_to_qibosoq>/qibosoq/dev-uninstall.bash

.. _supported-firmware:

Supported firmware
""""""""""""""""""

``Qibosoq`` runs on QICK firmware with a tProc v2 (``qick_processor``) and needs the ``qick`` version given in ``pyproject.toml``.
Firmware with a tProc v1 (``axis_tproc64x32_x8``), such as the bitstreams shipped with ``qick``, is supported only by ``Qibosoq`` 0.1.

The ``firmwares`` folder of the repository has tProc v2 firmware for the ZCU216 and the RFSoC4x2, each with a ``README.txt``
describing its channels and checks. The server loads one of them by default (see :doc:`usage`).

The server detects the IPs of each channel from the firmware, so no configuration is needed:

* generators: the arbitrary waveform ones (e.g. ``axis_signal_gen_v6``, ``axis_sg_int4_v2``) play any pulse,
  the multiplexed ones (e.g. ``axis_sg_mux4_v2``, ``axis_sg_mux8_v1``, ``axis_sg_mixmux8_v1``) play only rectangular readout pulses
  (see :doc:`pulses`).
  The interpolated ones (e.g. ``axis_sg_int4_v2``) play within a quarter of the DAC sampling rate around their mixer,
  which is centred on the frequencies of the generator. The frequencies of a program must fit in this range,
  wider frequency sweeps run one program per point (see :doc:`sweepers`)
* readouts: the static ones (configured by PYNQ, e.g. ``axis_readout_v2``, ``axis_pfb_readout_v2``) take a single frequency per program,
  the dynamic ones (configured by the tProc, e.g. ``axis_dyn_readout_v1``) can change frequency within a sequence
* buffers: ``axis_avg_buffer``, or ``axis_weighted_buffer`` to weight the readout samples (see :doc:`communication`)

Some features need specific IPs: weighted readouts need a weighted buffer, and conditionals need a dynamic readout (see :doc:`conditional`).
