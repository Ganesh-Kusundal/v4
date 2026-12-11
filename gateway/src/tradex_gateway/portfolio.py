"""Shim (W3B T1): moved to tradex_runtime.broker_portfolio. INT deletes this at 4c."""
import sys
from importlib import import_module

sys.modules[__name__] = import_module("tradex_runtime.broker_portfolio")
