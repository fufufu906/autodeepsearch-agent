"""Verify LangGraph checkpoint persistence across Python processes."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from operator import add
from pathlib import Path
from typing import Annotated, Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from src1.models import TodoItem


class ExperimentState(TypedDict, total=False):
    """State persisted for one experiment thread."""

    input_text: str
    invocation_count: int
    observations: Annotated[list[str], add]
    todo_items: list[TodoItem]


def record_invocation(state: ExperimentState) -> ExperimentState:
    """Record one invocation using restored checkpoint values."""
    invocation_count = state.get("invocation_count", 0) + 1
    input_text = state["input_text"]
    return {
        "invocation_count": invocation_count,
        "observations": [f"第 {invocation_count} 次输入：{input_text}"],
    }


def build_graph(checkpointer: AsyncSqliteSaver) -> Any:
    """Compile the experiment graph with a SQLite checkpointer."""
    builder = StateGraph(ExperimentState)
    builder.add_node("record_invocation", record_invocation)
    builder.add_edge(START, "record_invocation")
    builder.add_edge("record_invocation", END)
    return builder.compile(checkpointer=checkpointer)


def graph_config(thread_id: str) -> dict[str, Any]:
    """Build the LangGraph checkpoint configuration."""
    return {"configurable": {"thread_id": thread_id}}


def serialize_snapshot(snapshot: Any) -> dict[str, Any]:
    """Convert a state snapshot into safe diagnostic output."""
    values = snapshot.values or {}
    todo_items = values.get("todo_items") or []
    checkpoint_id = None
    if snapshot.config:
        checkpoint_id = snapshot.config.get("configurable", {}).get(
            "checkpoint_id"
        )
    return {
        "values": {
            "input_text": values.get("input_text"),
            "invocation_count": values.get("invocation_count"),
            "observations": values.get("observations", []),
            "todo_items": [
                {
                    "type": type(item).__name__,
                    "id": getattr(item, "id", None),
                    "title": getattr(item, "title", None),
                    "status": getattr(item, "status", None),
                }
                for item in todo_items
            ],
        },
        "next": list(snapshot.next),
        "checkpoint_id": checkpoint_id,
        "metadata": snapshot.metadata,
    }


async def write_checkpoint(
    database_path: Path,
    thread_id: str,
    input_text: str,
) -> None:
    """Write one graph execution to SQLite."""
    database_path.parent.mkdir(parents=True, exist_ok=True)
    initial_state: ExperimentState = {
        "input_text": input_text,
        "todo_items": [
            TodoItem(
                id=1,
                title="验证TodoItem持久化",
                intent="验证数据类能够通过Checkpointer序列化",
                query="LangGraph SQLite checkpointer",
                status="pending",
            )
        ],
    }

    async with AsyncSqliteSaver.from_conn_string(
        str(database_path)
    ) as checkpointer:
        graph = build_graph(checkpointer)
        result = await graph.ainvoke(
            initial_state,
            config=graph_config(thread_id),
        )

    todo_items = result.get("todo_items") or []
    payload = {
        "operation": "write",
        "database": str(database_path.resolve()),
        "thread_id": thread_id,
        "invocation_count": result.get("invocation_count"),
        "todo_item_type": (
            type(todo_items[0]).__name__ if todo_items else None
        ),
        "todo_item_count": len(todo_items),
    }
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    )


async def read_checkpoint(
    database_path: Path,
    thread_id: str,
    *,
    expect_empty: bool,
    expected_invocation_count: int | None,
) -> None:
    """Read the latest state and history without invoking the graph."""
    if not database_path.is_file():
        raise FileNotFoundError(
            f"checkpoint database does not exist: {database_path}"
        )

    async with AsyncSqliteSaver.from_conn_string(
        str(database_path)
    ) as checkpointer:
        graph = build_graph(checkpointer)
        config = graph_config(thread_id)
        snapshot = await graph.aget_state(config)
        history = [
            item async for item in graph.aget_state_history(config)
        ]

    values = snapshot.values or {}
    if expect_empty:
        if values:
            raise AssertionError(
                f"expected empty thread, got: {values}"
            )
    else:
        if not values:
            raise AssertionError(
                f"thread has no saved state: {thread_id}"
            )

        todo_items = values.get("todo_items") or []
        if not todo_items:
            raise AssertionError("TodoItem was not restored")
        if not isinstance(todo_items[0], TodoItem):
            raise AssertionError(
                "TodoItem type was not preserved: "
                f"{type(todo_items[0]).__name__}"
            )
        if (
            expected_invocation_count is not None
            and values.get("invocation_count")
            != expected_invocation_count
        ):
            raise AssertionError(
                "unexpected invocation count: "
                f"{values.get('invocation_count')}"
            )
        if len(history) < 2:
            raise AssertionError(
                "checkpoint history is unexpectedly short"
            )

    payload = {
        "operation": "read",
        "database": str(database_path.resolve()),
        "thread_id": thread_id,
        "expect_empty": expect_empty,
        "history_count": len(history),
        "latest": serialize_snapshot(snapshot),
        "history": [
            serialize_snapshot(item) for item in history
        ],
    }
    sys.stdout.write(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        + "\n"
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the experiment command line."""
    parser = argparse.ArgumentParser(
        description=(
            "Verify LangGraph SQLite persistence "
            "across independent Python processes."
        )
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=Path("./data/checkpoints.sqlite3"),
    )

    subparsers = parser.add_subparsers(
        dest="operation",
        required=True,
    )

    write_parser = subparsers.add_parser(
        "write",
        help="Invoke the graph and persist its state.",
    )
    write_parser.add_argument(
        "--thread-id",
        default="research-001",
    )
    write_parser.add_argument(
        "--input-text",
        default="第一次研究请求",
    )

    read_parser = subparsers.add_parser(
        "read",
        help="Read state without invoking the graph.",
    )
    read_parser.add_argument(
        "--thread-id",
        default="research-001",
    )
    read_parser.add_argument(
        "--expect-empty",
        action="store_true",
    )
    read_parser.add_argument(
        "--expected-invocation-count",
        type=int,
    )

    return parser


async def main_async() -> int:
    """Run the selected experiment operation."""
    args = build_parser().parse_args()

    if args.operation == "write":
        await write_checkpoint(
            args.database,
            args.thread_id,
            args.input_text,
        )
        return 0

    if args.operation == "read":
        await read_checkpoint(
            args.database,
            args.thread_id,
            expect_empty=args.expect_empty,
            expected_invocation_count=args.expected_invocation_count,
        )
        return 0

    raise ValueError(f"unsupported operation: {args.operation}")


def main() -> int:
    """Run the asynchronous experiment."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    return asyncio.run(main_async())


if __name__ == "__main__":
    raise SystemExit(main())
