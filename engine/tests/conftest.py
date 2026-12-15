import pytest

from coach_engine.parsers.base import ColumnMap


@pytest.fixture
def cmap() -> ColumnMap:
    return ColumnMap(
        account="Account",
        symbol="Instrument",
        side="Action",
        qty="Quantity",
        price="Fill Price",
        timestamp="Time",
        commission="Commission",
        fill_id="ExecId",
        order_id=None,
        timestamp_format="%Y-%m-%d %H:%M:%S",
        side_values={"Buy": "B", "Sell": "S"},
    )
