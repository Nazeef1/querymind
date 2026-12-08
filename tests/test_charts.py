import pytest

from querymind.charts import ChartError, ChartRequest, build_chart
from querymind.db import QueryResult


def result(columns, rows):
    return QueryResult(
        sql="SELECT 1", columns=columns, rows=rows, row_count=len(rows), truncated=False, elapsed_ms=1
    )


def test_bar_chart_sorted_by_value():
    res = result(["channel", "revenue"], [["web", 10.5], ["mobile", 20.0]])
    spec = build_chart(ChartRequest(chart_type="bar", x="channel", y="revenue", title="Revenue"), res)
    assert spec["mark"]["type"] == "bar"
    assert spec["encoding"]["x"] == {"field": "channel", "type": "nominal", "sort": "-y"}
    assert spec["data"]["values"][0] == {"channel": "web", "revenue": 10.5}


def test_line_chart_detects_dates():
    res = result(["month", "orders"], [["2025-01-01", 3], ["2025-02-01", 5]])
    spec = build_chart(ChartRequest(chart_type="line", x="month", y="orders", title="Orders"), res)
    assert spec["encoding"]["x"]["type"] == "temporal"


def test_pie_chart():
    res = result(["method", "n"], [["card", 3], ["paypal", 1]])
    spec = build_chart(ChartRequest(chart_type="pie", x="method", y="n", title="Methods"), res)
    assert spec["mark"]["type"] == "arc" and spec["encoding"]["theta"]["field"] == "n"


def test_horizontal_bar_swaps_axes():
    res = result(["name", "n"], [["a", 3], ["b", 1]])
    spec = build_chart(ChartRequest(chart_type="horizontal_bar", x="name", y="n", title="t"), res)
    assert spec["encoding"]["y"]["field"] == "name" and spec["encoding"]["x"]["field"] == "n"


@pytest.mark.parametrize(
    ("req", "msg"),
    [
        (ChartRequest(chart_type="bar", x="missing", y="n", title="t"), "not in the last query result"),
        (ChartRequest(chart_type="bar", x="n", y="name", title="t"), "must be numeric"),
    ],
)
def test_chart_errors(req, msg):
    with pytest.raises(ChartError, match=msg):
        build_chart(req, result(["name", "n"], [["a", 1]]))


def test_empty_result_rejected():
    with pytest.raises(ChartError, match="no rows"):
        build_chart(ChartRequest(chart_type="bar", x="name", y="n", title="t"), result(["name", "n"], []))
