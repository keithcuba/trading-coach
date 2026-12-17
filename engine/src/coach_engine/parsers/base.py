"""Parser protocol, column map, parse result and the parser registry."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from coach_engine.models import Fill


class ColumnMap(BaseModel):
    """Maps CSV header names to fill fields. Loadable from JSON (map.json)."""

    account: str
    symbol: str
    side: str
    qty: str
    price: str
    timestamp: str
    commission: str | None = None
    fill_id: str | None = None
    order_id: str | None = None
    timestamp_format: str  # strptime format
    side_values: dict[str, Literal["B", "S"]]


class ParseResult(BaseModel):
    fills: list[Fill] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    unreadable_rows: list[int] = Field(default_factory=list)  # 1-based data rows, header excluded


class Parser(Protocol):
    name: str
    default_tz: str

    def sniff(self, header: list[str]) -> bool: ...

    def parse(self, path: Path, source_tz: str) -> ParseResult: ...


PARSERS: list[Parser] = []


def register(parser: Parser) -> None:
    PARSERS.append(parser)


def detect(path: Path) -> Parser | None:
    """Return the first registered parser whose sniff() accepts the file's header, else None."""
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        header = next(csv.reader(fh), [])
    for parser in PARSERS:
        if parser.sniff(header):
            return parser
    return None
