from src1.models import TodoItem, task_reducer


def make_task(
    task_id: int,
    status: str = "pending",
    summary: str | None = None,
) -> TodoItem:
    return TodoItem(
        id=task_id,
        title=f"任务{task_id}",
        intent=f"研究任务{task_id}",
        query=f"query-{task_id}",
        status=status,
        summary=summary,
    )


def test_task_reducer_adds_new_task() -> None:
    existing = [make_task(1)]
    update = make_task(2)

    result = task_reducer(existing, [update])

    assert [task.id for task in result] == [1, 2]


def test_task_reducer_replaces_same_id() -> None:
    existing = [
        make_task(1),
        make_task(2),
    ]
    completed = make_task(
        1,
        status="completed",
        summary="任务完成",
    )

    result = task_reducer(existing, [completed])

    assert len(result) == 2
    assert result[0].id == 1
    assert result[0].status == "completed"
    assert result[0].summary == "任务完成"
    assert result[1].id == 2


def test_task_reducer_does_not_duplicate_id() -> None:
    existing = [make_task(1)]
    updates = [
        make_task(1, status="in_progress"),
        make_task(1, status="completed"),
    ]

    result = task_reducer(existing, updates)

    assert len(result) == 1
    assert result[0].status == "completed"


def test_task_reducer_handles_empty_inputs() -> None:
    task = make_task(1)

    assert task_reducer([], [task]) == [task]
    assert task_reducer([task], []) == [task]
    assert task_reducer([], []) == []


def test_task_reducer_preserves_existing_order() -> None:
    existing = [
        make_task(3),
        make_task(1),
        make_task(2),
    ]
    completed = make_task(1, status="completed")

    result = task_reducer(existing, [completed])

    assert [task.id for task in result] == [3, 1, 2]
    assert result[1].status == "completed"


def test_task_reducer_does_not_modify_input_lists() -> None:
    existing = [make_task(1)]
    updates = [make_task(2)]
    existing_before = list(existing)
    updates_before = list(updates)

    task_reducer(existing, updates)

    assert existing == existing_before
    assert updates == updates_before
