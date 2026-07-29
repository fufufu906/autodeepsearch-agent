"""Cross-process PostgreSQL checkpoint restart acceptance worker."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import TypedDict

from langgraph.constants import END, START
from langgraph.graph import StateGraph

from src1.asyncio_compat import create_selector_event_loop
from src1.config import Configuration
from src1.persistence import open_checkpointer


class RestartState(TypedDict):
    value: int


def _build_graph(checkpointer):
    builder = StateGraph(RestartState)
    builder.add_node("increment", lambda state: {"value": state["value"] + 1})
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)
    return builder.compile(checkpointer=checkpointer)


async def _run(mode: str, thread_id: str) -> dict[str, object]:
    database_url = os.environ["POSTGRES_TEST_DATABASE_URL"]
    config = Configuration(
        checkpoint_backend="postgres",
        database_url=database_url,
    )
    runtime_config = {"configurable": {"thread_id": thread_id}}

    async with open_checkpointer(config) as checkpointer:
        graph = _build_graph(checkpointer)
        if mode == "write":
            result = await graph.ainvoke({"value": 40}, config=runtime_config)
            return {
                "mode": mode,
                "thread_id": thread_id,
                "value": result["value"],
            }

        snapshot = await graph.aget_state(runtime_config)
        return {
            "mode": mode,
            "thread_id": thread_id,
            "value": snapshot.values.get("value"),
            "created_at": snapshot.created_at,
        }


def main() -> None:
    """Run one side of the restart acceptance scenario."""
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("write", "read"))
    parser.add_argument("--thread-id", required=True)
    arguments = parser.parse_args()

    with asyncio.Runner(loop_factory=create_selector_event_loop) as runner:
        result = runner.run(_run(arguments.mode, arguments.thread_id))

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
