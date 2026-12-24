"""Тесты провайдера OpenCode Go (Beam Contributor, режим кода)."""

import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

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

    def test_training_permission_error_is_explained(self):
        summary = LLMClient._error_summary(
            400,
            '{"error":{"type":"invalid_request_error","message":'
            '"Every provider serving this model trains on request data. '
            'Turn on \\"Allow paid endpoints that train on request '
            'data\\" at https://opencode.ai/console/.../privacy#training"}}',
        )
        assert "обучение" in summary
        assert "Settings → Privacy" in summary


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


class TestCodeModeModel:

    def test_code_model_overrides_only_model(self, monkeypatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "oc-env-key")
        cfg = {
            "llm": {
                "provider": "opencode",
                "model": "beam-contributor",
                "fallback_base_url": OPENCODE_URL,
                "fallback_model": "deepseek-v4.1-flash",
            },
            "code": {"model": "iceman-contributor-free"},
        }
        base = config_module.get_llm_config(cfg)
        code = config_module.get_code_llm_config(cfg)
        assert base["model"] == "beam-contributor"
        assert code["model"] == "iceman-contributor-free"
        for key in (
            "provider",
            "api_key",
            "base_url",
            "fallback_base_url",
            "fallback_model",
        ):
            assert code[key] == base[key]

    def test_empty_code_model_uses_llm_model(self, monkeypatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "oc-env-key")
        for code_section in ({}, {"model": ""}, {"model": "   "}):
            cfg = {
                "llm": {"provider": "opencode"},
                "code": code_section,
            }
            assert (
                config_module.get_code_llm_config(cfg)["model"]
                == "beam-contributor"
            )

    def test_clone_for_model_keeps_connection_settings(self):
        client = LLMClient(
            api_key="oc-test-key",
            provider="opencode",
            model="beam-contributor",
            fallback_base_url=OPENCODE_URL,
            fallback_model="deepseek-v4.1-flash",
            session_id="sess1",
        )
        code = client.clone_for_model("iceman-contributor-free")
        assert code is not client
        assert code.model == "iceman-contributor-free"
        assert client.model == "beam-contributor"
        assert code.provider == "opencode"
        assert code.api_url == OPENCODE_URL
        assert code.api_key == "oc-test-key"
        assert code.fallback_model == "deepseek-v4.1-flash"
        assert code.fallback_api_url == OPENCODE_URL
        assert code.allow_without_key is False
        assert code._circuit is not client._circuit
        assert (
            code._headers()["x-opencode-session"]
            == client._headers()["x-opencode-session"]
        )

    def test_process_command_code_mode_uses_code_llm(self):
        from app import main as assistant_main

        with (
            patch("app.main.publish_ui_event"),
            patch("app.main.handle_command", return_value=None),
            patch("app.main.resolve_project_reference") as resolve,
            patch("app.main.tracer") as tracer,
            patch("app.main.call_service.current_call", return_value=None),
            patch(
                "app.main.call_service.wants_call_on_finish",
                return_value=False,
            ),
        ):
            resolve.return_value = SimpleNamespace(
                status="none", path=None, name="", searched=""
            )
            tracer.return_value.start.return_value = Mock()
            pc_agent = Mock()
            pc_agent.config = {}
            pc_agent.handle.return_value = None
            pc_agent.get_code_llm_tools.return_value = []
            pc_agent.is_tool_parallel_safe.return_value = True
            pc_agent.tasks.create.return_value = "task-1"
            pc_agent.tasks.get.return_value = None

            main_llm = Mock()
            main_llm.use_llm = True
            main_llm.model = "beam-contributor"
            main_llm.provider = "opencode"
            main_llm.session_store = None

            code_llm = Mock()
            code_llm.use_llm = True
            code_llm.model = "iceman-contributor-free"
            code_llm.provider = "opencode"
            code_llm.session_store = None
            code_llm.ask_with_tools.return_value = "Готово."

            result = assistant_main.process_command(
                text="сделай рефакторинг модуля",
                tts=None,
                pc_agent=pc_agent,
                llm=main_llm,
                code_llm=code_llm,
                persona_config={"address": "сэр"},
                speak_output=False,
                mode="code",
            )

            assert result is True
            code_llm.ask_with_tools.assert_called_once()
            kwargs = code_llm.ask_with_tools.call_args.kwargs
            assert kwargs["code_state"] is pc_agent.code_state
            main_llm.ask_with_tools.assert_not_called()
            pc_agent.code_state.begin_task.assert_called_once()
