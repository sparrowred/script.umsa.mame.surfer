"""Workflow modules of the UMSA frontend, one per topic.

A workflow function never gets the ``UMSA`` window: it takes the context of its
module (``MenuCtx``, ``SoftwareCtx`` ...) with the shared state blocks
(``state``), a few window callbacks and the contexts of the modules it calls.
``wiring.build_contexts`` creates all contexts once.
"""
