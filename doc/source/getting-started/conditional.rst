Conditionals
""""""""""""

On tProc v2, a :class:`qibosoq.components.pulses.Conditional` measures a readout and plays some drive pulses depending on the result, during the sequence.
It takes the place of an element in the sequence. For example, an active reset before the experiment:

.. code-block:: python

    from qibosoq.components.pulses import Conditional

    reset = Conditional(
        measurement=readout,  # a readout pulse or a Measurement
        threshold=0.5,
        angle=0.3,  # rad
        if_one=[rx],  # drive pulses
        if_zero=[],
        repeat=2,
    )
    sequence = [reset, drive, final_readout]

The result is 1 when ``cos(angle) I - sin(angle) Q > threshold``, as qibolab classifies the shots, and then ``if_one`` is played, otherwise ``if_zero``.
The start delay of a pulse of a branch counts from the start of the previous pulse of the branch, the first one from the start of the branch.
With ``repeat`` the measurement and its branch are played several times in a row.

The tProc reads the result ``feedback_latency`` (:class:`qibosoq.components.base.Config`, in us, default 0.2) after the end of the acquisition window.
Reading it earlier would give the previous result, so it should be measured for each board: on a ZCU216 the result is ready about 0.15 us after the window, whatever its length or weights.
Only the measurement sets this time: other readouts or pulses playing at the same time do not delay it.
The branches start 0.2 us after the result is read, to give the tProc time to jump.
Both branches last as long as the longest one, so the timing of the rest of the sequence does not depend on the result.
The ``start_delay`` of the element after a conditional counts from the end of the branches.

The tProc compares a single component of the raw result with the threshold.
To compare along the rotated I axis, the readout of the measurement is rotated by ``angle`` with its phase.
The results of the measurement are returned with the other readouts, once per repetition, and rotated back.

Conditionals need a readout configured by the tProc (dynamic readouts).
Multiplexed and static readouts are not supported, nor are sweeps of the conditional elements.
The other elements of the sequence can be swept as usual: their indexes do not change.
