"""Shim (W3B): moved to tradex_market_data.feed.integrity. INT deletes this at 4c."""
import sys
from importlib import import_module

sys.modules[__name__] = import_module("tradex_market_data.feed.integrity")
