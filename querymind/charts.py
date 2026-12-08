"""Chart generator tool: turns a query result into a validated Vega-Lite spec."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .db import QueryResult

ChartType = Literal["bar", "horizontal_bar", "line", "area", "scatter", "pie"]


class ChartRequest(BaseModel):
    chart_type: ChartType = Field(description="Kind of chart to draw.")
    x: str = Field(description="Result column for the x axis (or the slice labels for a pie chart).")
    y: str = Field(description="Numeric result column for the y axis (or slice sizes for a pie chart).")
    color: str | None = Field(
        default=None, description="Optional result column used to split series by color."
    )
    title: str = Field(description="Short chart title.")


class ChartError(ValueError):
    pass


def _is_numeric(values: list[Any]) -> bool:
    present = [v for v in values if v is not None]
    return bool(present) and all(isinstance(v, int | float) and not isinstance(v, bool) for v in present)


def _is_temporal(values: list[Any]) -> bool:
    present = [v for v in values if v is not None]
    return bool(present) and all(
        isinstance(v, str) and len(v) >= 7 and v[4] == "-" and v[:4].isdigit() for v in present
    )


def build_chart(req: ChartRequest, result: QueryResult) -> dict[str, Any]:
    cols = result.columns
    for name in filter(None, [req.x, req.y, req.color]):
        if name not in cols:
            raise ChartError(f"Column '{name}' is not in the last query result. Available columns: {cols}")
    if not result.rows:
        raise ChartError("The last query returned no rows; there is nothing to chart.")

    idx = {c: i for i, c in enumerate(cols)}
    records = [{c: row[i] for c, i in idx.items()} for row in result.rows]
    y_vals = [r[req.y] for r in records]
    x_vals = [r[req.x] for r in records]
    if not _is_numeric(y_vals):
        raise ChartError(f"Column '{req.y}' must be numeric to be plotted on the y axis.")

    if _is_temporal(x_vals):
        x_type = "temporal"
    elif _is_numeric(x_vals) and req.chart_type in ("line", "area", "scatter"):
        x_type = "quantitative"
    else:
        x_type = "nominal"

    spec: dict[str, Any] = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "title": req.title,
        "data": {"values": records},
        "width": "container",
        "height": 320,
    }
    tooltip = [
        {"field": c, "type": "quantitative" if _is_numeric([r[c] for r in records]) else "nominal"}
        for c in cols
    ]

    if req.chart_type == "pie":
        spec["mark"] = {"type": "arc", "tooltip": True}
        spec["encoding"] = {
            "theta": {"field": req.y, "type": "quantitative"},
            "color": {"field": req.x, "type": "nominal"},
            "tooltip": tooltip,
        }
        return spec

    mark = {"horizontal_bar": "bar"}.get(req.chart_type, req.chart_type)
    if mark == "scatter":
        mark = "point"
    spec["mark"] = {"type": mark, "tooltip": True, **({"point": True} if mark == "line" else {})}
    x_enc: dict[str, Any] = {"field": req.x, "type": x_type}
    y_enc: dict[str, Any] = {"field": req.y, "type": "quantitative"}
    if x_type == "nominal" and mark == "bar":
        x_enc["sort"] = "-y" if req.chart_type == "bar" else "-x"
    encoding = {"x": x_enc, "y": y_enc, "tooltip": tooltip}
    if req.chart_type == "horizontal_bar":
        encoding["x"], encoding["y"] = {"field": req.y, "type": "quantitative"}, {**x_enc, "sort": "-x"}
    if req.color:
        encoding["color"] = {"field": req.color, "type": "nominal"}
    spec["encoding"] = encoding
    return spec
