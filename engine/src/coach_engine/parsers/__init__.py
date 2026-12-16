"""Fills parsers. Importing the package registers every platform parser, so
coach_engine.parsers.base.detect() and PARSERS see them."""

from coach_engine.parsers.base import register
from coach_engine.parsers.tradovate import TradovateParser

register(TradovateParser())
