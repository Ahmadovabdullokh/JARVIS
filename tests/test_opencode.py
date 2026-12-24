"""Тесты провайдера OpenCode Go (модель Beam Contributor)."""

import logging
from unittest.mock import patch

import pytest

from app import config as config_module
from app import safety, user_profiles
from app.llm_client import OPENCODE_USER_AGENT, LLMClient
from app.logging import _RedactFilter
from app.tools.common import strip_secret_env

OPENCODE_URL = (
    "https://opencode.ai/inference/go/openai/v1/chat/completions"
)


class TestOpenCodeProvider:

    def test_defaults(self):
        client = LLMClient(api_key="oc-test-key", provider="opencode")
        assert client.provider == "opencode"
        assert client.api_url == OPENCODE_URL
        assert client.model == "beam-contributor"
        assert client.allow_without_key is False

    @pytest.mark.parametrize(
        "alias", ["opencode-go", "open-code", "opencode_go"]
    )
    def test_provider_aliases(self, alias):
        client = LLMClient(api_key="oc-test-key", provider=alias)
        assert client.provider == "opencode"
        assert client.api_url == OPENCODE_URL
        assert client.model == "beam-contributor"

    def test_base_url_without_chat_completions_is_completed(self):
        client = LLMClient(
            api_key="oc-test-key",
            provider="opencode",
            base_url="https://opencode.ai/inference/go/openai/v1/",
        )
        assert client.api_url == OPENCODE_URL

        explicit = LLMClient(
            api_key="oc-test-key",
            provider="opencode",
            base_url=OPENCODE_URL,
        )
        assert explicit.api_url == OPENCODE_URL

    def test_reconfigure_to_opencode(self):
        client = LLMClient(api_key="", provider="deepseek", use_llm=False)
        client.reconfigure(
            provider="opencode-go",
            api_key="oc-test-key",
            model="beam-contributor",
            base_url="https://opencode.ai/inference/go/openai/v1",
            enabled=True,
        )
        assert client.provider == "opencode"
        assert client.api_url == OPENCODE_URL
        assert client.model == "beam-contributor"
        assert client.use_llm is True

    def test_headers_include_opencode_user_agent_and_session(self):
        client = LLMClient(
            api_key="oc-test-key",
            provider="opencode",
            session_id="abc123",
        )
        headers = client._headers()
        assert headers["Authorization"] == "Bearer oc-test-key"
        assert headers["User-Agent"] == OPENCODE_USER_AGENT
        assert headers["x-opencode-session"] == "jarvis-abc123"

        deepseek = LLMClient(api_key="sk-test-key", provider="deepseek")
        assert "User-Agent" not in deepseek._headers()

    def test_ask_uses_beam_model(self):
        client = LLMClient(api_key="oc-test-key", provider="opencode")
        payloads = []

        def fake_request(payload, api_url=None, api_key=None):
            payloads.append(payload)
            return {"content": "готово"}

        with patch.object(client, "_request", fake_request):
            assert client.ask("привет") == "готово"
        assert payloads[0]["model"] == "beam-contributor"

    def test_region_error_is_explained(self):
        summary = LLMClient._error_summary(
            403,
            '{"type":"error","error":{"type":"RegionError",'
            '"message":"This model is not available in your country"}}',
        )
        assert "регионе" in summary
        assert "регионе" not in LLMClient._error_summary(403, "forbidden")
        assert "доступ запрещён" in LLMClient._error_summary(403, "forbidden")


class TestOpenCodeConfig:

    def test_env_key_and_default_model(self, monkeypatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "oc-env-key")
        cfg = config_module.get_llm_config(
            {"llm": {"provider": "opencode", "model": "deepseek-chat"}}
        )
        assert cfg["provider"] == "opencode"
        assert cfg["api_key"] == "oc-env-key"
        assert cfg["model"] == "beam-contributor"

    def test_alias_and_explicit_model(self, monkeypatch):
        monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
        cfg = config_module.get_llm_config(
            {
                "llm": {
                    "provider": "opencode-go",
                    "api_key": "oc-config-key",
                    "model": "deepseek-v4.1-flash",
                }
            }
        )
        assert cfg["provider"] == "opencode"
        assert cfg["api_key"] == "oc-config-key"
        assert cfg["model"] == "deepseek-v4.1-flash"

    def test_profile_key_has_priority(self, monkeypatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "oc-env-key")
        config = {}
        user_profiles.complete_onboarding(
            config,
            {"opencode_api_key": "oc-profile-key-123456"},
        )
        cfg = config_module.get_llm_config(
            {**config, "llm": {"provider": "opencode"}}
        )
        assert cfg["api_key"] == "oc-profile-key-123456"
        public = user_profiles.public_profile(
            user_profiles.get_active_profile(config)
        )
        assert public["api_keys"]["opencode"] == {
            "configured": True,
            "masked": "••••3456",
        }

    def test_validation_accepts_opencode_and_alias(self):
        assert config_module.validate_config(
            {"llm": {"provider": "opencode"}}
        ) == []
        assert config_module.validate_config(
            {"llm": {"provider": "opencode-go"}}
        ) == []


class TestOpenCodeSecrets:

    def test_safety_redacts_opencode_key(self):
        key = "oc_sk_abcdefghijklmnopqrstuvwxyz123456"
        text = safety.redact_secrets(f"ключ {key} и Authorization: Bearer {key}")
        assert key not in text
        assert "***" in text

    def test_logging_redacts_opencode_key(self):
        key = "oc_sk_abcdefghijklmnopqrstuvwxyz123456"
        record = logging.LogRecord(
            "test",
            logging.INFO,
            __file__,
            1,
            "key %s",
            (key,),
            None,
        )
        _RedactFilter().filter(record)
        assert key not in record.getMessage()
        assert "***" in record.getMessage()

    def test_secret_env_is_stripped_for_tools(self):
        env = {"OPENCODE_API_KEY": "secret", "PATH": "C:/bin"}
        cleaned = strip_secret_env(env)
        assert "OPENCODE_API_KEY" not in cleaned
        assert cleaned["PATH"] == "C:/bin"
