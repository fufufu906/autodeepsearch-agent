from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from src1.config import Configuration
from src1.main import _format_config_error, create_app


class ConfigurationTests(unittest.TestCase):
    def test_custom_provider_requires_base_url_and_model(self) -> None:
        with self.assertRaises(ValidationError) as context:
            Configuration(
                llm_provider="custom",
                llm_base_url=None,
                llm_model_id=None,
            )

        message = _format_config_error(context.exception)
        self.assertIn("LLM_BASE_URL", message)
        self.assertIn("LLM_MODEL_ID", message)

    def test_custom_provider_accepts_valid_configuration(self) -> None:
        config = Configuration(
            llm_provider="custom",
            llm_base_url="https://example.test/v1",
            llm_model_id="example-model",
        )

        self.assertEqual(config.resolved_base_url(), "https://example.test/v1")
        self.assertEqual(config.resolved_model(), "example-model")

    def test_ollama_resolves_openai_compatible_url(self) -> None:
        config = Configuration(
            llm_provider="ollama",
            local_llm="qwen3:8b",
            ollama_base_url="http://localhost:11434",
        )

        self.assertEqual(
            config.resolved_base_url(),
            "http://localhost:11434/v1",
        )

    def test_tool_calling_requires_notes(self) -> None:
        with self.assertRaises(ValidationError) as context:
            Configuration(enable_notes=False, use_tool_calling=True)

        self.assertIn("ENABLE_NOTES=true", _format_config_error(context.exception))

    def test_empty_optional_values_become_none(self) -> None:
        config = Configuration(
            llm_api_key="",
            llm_base_url=" ",
            llm_model_id="",
            database_url=" ",
            business_database_url=" ",
        )

        self.assertIsNone(config.llm_api_key)
        self.assertIsNone(config.llm_base_url)
        self.assertIsNone(config.llm_model_id)
        self.assertIsNone(config.database_url)
        self.assertIsNone(config.business_database_url)

    def test_postgres_checkpoint_backend_requires_database_url(self) -> None:
        with self.assertRaises(ValidationError) as context:
            Configuration(
                checkpoint_backend="postgres",
                database_url=None,
            )

        self.assertIn("DATABASE_URL", _format_config_error(context.exception))

    def test_postgres_checkpoint_backend_accepts_database_url(self) -> None:
        config = Configuration(
            checkpoint_backend="POSTGRES",
            database_url=(
                "postgresql://autodeepsearch:test@127.0.0.1:5432/autodeepsearch"
            ),
        )

        self.assertEqual(config.checkpoint_backend, "postgres")

    def test_stage5_runtime_defaults(self) -> None:
        config = Configuration()

        self.assertEqual(config.run_task_concurrency, 3)
        self.assertEqual(config.global_search_concurrency, 8)
        self.assertEqual(config.global_llm_concurrency, 4)
        self.assertEqual(config.global_blocking_workers, 8)
        self.assertEqual(config.request_timeout_seconds, 900)
        self.assertEqual(config.search_timeout_seconds, 60)
        self.assertEqual(config.resource_acquire_timeout_seconds, 60)
        self.assertEqual(config.cancel_grace_period_seconds, 10)
        self.assertEqual(config.search_max_attempts, 3)
        self.assertEqual(config.llm_max_attempts, 2)
        self.assertEqual(config.retry_base_delay_seconds, 0.5)
        self.assertEqual(config.retry_max_delay_seconds, 8)

    def test_stage5_runtime_settings_load_from_environment(self) -> None:
        environment = {
            "RUN_TASK_CONCURRENCY": "2",
            "GLOBAL_SEARCH_CONCURRENCY": "6",
            "GLOBAL_LLM_CONCURRENCY": "3",
            "GLOBAL_BLOCKING_WORKERS": "7",
            "REQUEST_TIMEOUT_SECONDS": "600",
            "SEARCH_TIMEOUT_SECONDS": "45",
            "RESOURCE_ACQUIRE_TIMEOUT_SECONDS": "30",
            "CANCEL_GRACE_PERIOD_SECONDS": "5",
            "SEARCH_MAX_ATTEMPTS": "4",
            "LLM_MAX_ATTEMPTS": "3",
            "RETRY_BASE_DELAY_SECONDS": "1.5",
            "RETRY_MAX_DELAY_SECONDS": "12",
        }

        with patch.dict(os.environ, environment, clear=False):
            config = Configuration.from_env()

        self.assertEqual(config.run_task_concurrency, 2)
        self.assertEqual(config.global_search_concurrency, 6)
        self.assertEqual(config.global_llm_concurrency, 3)
        self.assertEqual(config.global_blocking_workers, 7)
        self.assertEqual(config.request_timeout_seconds, 600)
        self.assertEqual(config.search_timeout_seconds, 45)
        self.assertEqual(config.resource_acquire_timeout_seconds, 30)
        self.assertEqual(config.cancel_grace_period_seconds, 5)
        self.assertEqual(config.search_max_attempts, 4)
        self.assertEqual(config.llm_max_attempts, 3)
        self.assertEqual(config.retry_base_delay_seconds, 1.5)
        self.assertEqual(config.retry_max_delay_seconds, 12)

    def test_request_timeout_cannot_be_shorter_than_operation_timeout(
        self,
    ) -> None:
        with self.assertRaises(ValidationError) as context:
            Configuration(
                request_timeout_seconds=30,
                search_timeout_seconds=60,
            )

        self.assertIn(
            "REQUEST_TIMEOUT_SECONDS",
            _format_config_error(context.exception),
        )

    def test_retry_max_delay_cannot_be_less_than_base_delay(self) -> None:
        with self.assertRaises(ValidationError) as context:
            Configuration(
                retry_base_delay_seconds=10,
                retry_max_delay_seconds=2,
            )

        self.assertIn(
            "RETRY_MAX_DELAY_SECONDS",
            _format_config_error(context.exception),
        )

    def test_safe_error_message_does_not_include_api_key(self) -> None:
        secret = "super-secret-api-key"
        with self.assertRaises(ValidationError) as context:
            Configuration(
                llm_provider="custom",
                llm_api_key=secret,
                llm_base_url=None,
                llm_model_id=None,
            )

        self.assertNotIn(secret, _format_config_error(context.exception))

    def test_invalid_configuration_stops_application_startup(self) -> None:
        secret = "startup-secret-api-key"
        invalid_environment = {
            "LLM_PROVIDER": "custom",
            "LLM_BASE_URL": "",
            "LLM_MODEL_ID": "",
            "LLM_API_KEY": secret,
        }

        with patch.dict(os.environ, invalid_environment, clear=False):
            with self.assertRaises(RuntimeError) as context:
                with TestClient(create_app()):
                    self.fail("application should not start with invalid configuration")

        message = str(context.exception)
        self.assertIn("LLM_BASE_URL", message)
        self.assertIn("LLM_MODEL_ID", message)
        self.assertNotIn(secret, message)


if __name__ == "__main__":
    unittest.main()
