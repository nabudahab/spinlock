"""Run Spinlock with frames drawn by the Rust engine: ``python -m spinlock_native [spinlock options]``.

Put both the Spinlock checkout and this ``native/python`` folder on ``PYTHONPATH``, for example
from the checkout:

    PYTHONPATH=.:/path/to/native/python python -m spinlock_native --demo
"""
import sys

import spinlock_native
from spinlock.__main__ import main

spinlock_native.install()
sys.exit(main())
