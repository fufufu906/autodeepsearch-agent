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
                "postgresql://autodeepsearch:test@127.0.0.1:5432/"
                "autodeepsearch"
            ),
        )

        self.assertEqual(config.checkpoint_backend, "postgres")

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
