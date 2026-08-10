from pathlib import Path

import yaml


def load_config(name: str) -> dict:
    backend_dir = Path(__file__).resolve().parents[1]
    path = backend_dir / "evals" / name
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_frozen_plus_baseline_remains_unchanged() -> None:
    config = load_config("eval_config.yaml")

    assert config["baseline"]["id"] == "eval-baseline-v0"
    assert config["llm"]["model"] == "qwen3.7-plus"
    assert config["execution"]["repeated_runs_per_selected_question"] == 3


def test_max_model_uses_independent_baseline() -> None:
    config = load_config("eval_config.qwen37-max-v1.yaml")

    assert config["baseline"]["id"] == "eval-baseline-qwen37-max-v1"
    assert config["baseline"]["evaluation_date"] == "2026-07-26"
    assert config["llm"]["model"] == "qwen3.7-max"
    assert config["execution"]["benchmark_request_concurrency"] == 1
    assert config["execution"]["repeated_runs_per_selected_question"] == 3


def test_deepseek_v2_configs_form_a_single_variable_comparison() -> None:
    serial = load_config("eval_config.deepseek-v4-flash-serial-v2.yaml")
    concurrent = load_config("eval_config.deepseek-v4-flash-concurrent-v2.yaml")

    assert serial["baseline"]["id"] != concurrent["baseline"]["id"]
    assert serial["comparison"]["group"] == concurrent["comparison"]["group"]
    assert serial["comparison"]["variant"] == "serial"
    assert concurrent["comparison"]["variant"] == "concurrent"
    assert serial["runtime"]["run_task_concurrency"] == 1
    assert concurrent["runtime"]["run_task_concurrency"] == 3

    serial_comparable = {
        key: value
        for key, value in serial.items()
        if key not in {"baseline", "comparison", "runtime"}
    }
    concurrent_comparable = {
        key: value
        for key, value in concurrent.items()
        if key not in {"baseline", "comparison", "runtime"}
    }
    assert serial_comparable == concurrent_comparable

    serial_runtime = dict(serial["runtime"])
    concurrent_runtime = dict(concurrent["runtime"])
    serial_runtime.pop("run_task_concurrency")
    concurrent_runtime.pop("run_task_concurrency")
    assert serial_runtime == concurrent_runtime
