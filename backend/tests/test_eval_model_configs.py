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
