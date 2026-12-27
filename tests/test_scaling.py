"""The whole-graph reads grow with the graph, not with its square.

Measured 2026-12-27 on a served roadmap of 1,923 items: ``GET /admin/roadmap``
took 60 s, past the client's 30 s, because every row rescanned every other item
for its relations, what it blocks and its artifact contention.

Counted, not timed: a wall-clock bound is flaky on a slow runner and passes a
quadratic on a fast one. These count how often the items are read, and doubling
the graph may not much more than double that.
"""

from __future__ import annotations

import argparse
from typing import Any

import pytest

from roadmap_core import cli, graph, mcp_server, server


class _Counted(dict):
    """An item that records every time a field is looked at."""

    reads = 0

    def get(self, *args: Any) -> Any:
        _Counted.reads += 1
        return super().get(*args)

    def __getitem__(self, name: str) -> Any:
        _Counted.reads += 1
        return super().__getitem__(name)


def _graph(n: int) -> dict[str, dict[str, Any]]:
    keys = [f"item-{i:04d}" for i in range(n)]
    return {
        key: _Counted(
            key=key,
            title=key,
            status="ready",
            evidence="measured",
            blocked_on=[keys[i - 1]] if i % 5 == 1 else [],
            related_to=[{"key": keys[(i + 7) % n], "note": "shares a file"}],
            artifacts=["roadmap"],
            claimed_by="someone" if i % 100 == 0 else None,
        )
        for i, key in enumerate(keys)
    }


class _Store:
    def __init__(self, by_key: dict[str, dict[str, Any]]) -> None:
        self.by_key = by_key

    def items(self) -> dict[str, dict[str, Any]]:
        return self.by_key


def _served(handler):
    def read(by_key):
        handler(server._Request(_Store(by_key), None, None, {}, {}))  # type: ignore[arg-type]

    return read


def _cli_ready(by_key, monkeypatch):
    monkeypatch.setattr(cli, "load", lambda _source: by_key)
    cli.cmd_ready(argparse.Namespace(source="files"))


def _mcp(tool):
    def read(by_key, monkeypatch):
        monkeypatch.setattr(mcp_server, "load", lambda _source: by_key)
        tool("files")

    return read


READS = {
    "served list": _served(server._list_items),
    "served ready": _served(server._ready),
    "ROADMAP.md": graph.render_markdown,
    "mcp list": _mcp(mcp_server.tool_list),
    "mcp ready": _mcp(mcp_server.tool_ready),
    "roadmap ready": _cli_ready,
}


@pytest.mark.parametrize("name", READS)
def test_a_whole_graph_read_does_not_rescan_the_graph_per_item(name, monkeypatch):
    """Broken looks like: twice the items costing four times the reads."""

    def cost(n: int) -> int:
        by_key = _graph(n)
        _Counted.reads = 0
        read = READS[name]
        if name.startswith(("mcp", "roadmap ")):
            read(by_key, monkeypatch)
        else:
            read(by_key)
        return _Counted.reads

    small, large = cost(200), cost(400)
    assert large <= small * 2.5, f"{name}: {small} reads at 200 items, {large} at 400"


def test_the_indexes_keep_both_directions_and_whose_note_wins():
    """Broken looks like: a faster list that drops an inbound edge, lets the other
    side's note beat this item's own, or warns about a finished or unclaimed item."""
    by_key = {
        "a": {"key": "a", "related_to": [{"key": "b", "note": "from a"}, "a", "gone"],
              "artifacts": ["web", "roadmap"]},
        "b": {"key": "b", "related_to": [{"key": "a", "note": "from b"}], "blocked_on": ["a"],
              "artifacts": ["roadmap", "web"], "claimed_by": "s1"},
        "c": {"key": "c", "related_to": ["a"], "blocked_on": ["a", "a"],
              "artifacts": ["web"], "claimed_by": "s2", "status": "done"},
    }
    relations = graph.relations_index(by_key)
    assert relations["a"] == [{"key": "b", "note": "from a"}, {"key": "c", "note": ""},
                              {"key": "gone", "note": ""}]
    assert relations["b"] == [{"key": "a", "note": "from b"}]
    assert graph.relations_for("gone", by_key) == [{"key": "a", "note": ""}]
    assert graph.blocks_index(by_key) == {"a": ["b", "c"]}
    assert graph.contention_index(by_key) == {
        "a": [{"key": "b", "claimed_by": "s1", "artifacts": ["roadmap", "web"]}],
        "c": [{"key": "b", "claimed_by": "s1", "artifacts": ["web"]}],
    }
