"""Тесты профилей пользователей и первичной настройки JARVIS."""

import json

import pytest

from app import characters, persona, remote_server, user_profiles
from app import config as config_module
from app.llm_client import LLMClient
from app.ui_bridge import UiBridge


def _config_with_profile(**overrides):
    config = {}
    payload = {
        "title": "Ахмад",
        "user_name": "Ахмад",
        "gender": "male",
        "preferences": "Говори кратко и по делу.",
        "style": "concise",
        "deepseek_api_key": "sk-profile-123456",
        "groq_api_key": "gsk-profile-654321",
    }
    payload.update(overrides)
    user_profiles.complete_onboarding(config, payload)
    return config


def _patch_bridge_storage(monkeypatch, config):
    saved = {}
    notified = []
    events = []
    monkeypatch.setattr(
        config_module, "read_config_file", lambda: config
    )

    def save(value):
        saved.clear()
        saved.update(value)

    monkeypatch.setattr(config_module, "save_config", save)
    monkeypatch.setattr(
        "app.ui_bridge.characters.notify",
        lambda value: notified.append(value),
    )
    monkeypatch.setattr(
        "app.ui_bridge.publish_ui_event",
        lambda event, payload: events.append((event, payload)),
    )
    return saved, notified, events


class TestUserProfiles:
    def test_onboarding_required_for_fresh_config(self):
        config = {}
        assert user_profiles.onboarding_required(config) is True
        assert user_profiles.get_active_profile_id(config) == "default"

    def test_complete_onboarding_saves_profile_and_masks_keys(self):
        config = {}
        profile_id = user_profiles.complete_onboarding(
            config,
            {
                "title": "Ахмад",
                "user_name": "Ахмад",
                "gender": "male",
                "preferences": "Без лишних формальностей.",
                "style": "friendly",
                "deepseek_api_key": "sk-secret-123456",
                "groq_api_key": "gsk-secret-654321",
            },
        )
        assert profile_id == "default"
        assert user_profiles.onboarding_required(config) is False
        profile = user_profiles.get_active_profile(config)
        assert profile["user_name"] == "Ахмад"
        assert profile["gender"] == "male"
        assert profile["preferences"] == "Без лишних формальностей."
        assert profile["style"] == "friendly"
        assert profile["api_keys"]["deepseek"] == "sk-secret-123456"
        assert profile["api_keys"]["groq"] == "gsk-secret-654321"

        public = user_profiles.public_profile(profile, "сэр")
        assert public["effective_address"] == "сэр"
        sakura_public = user_profiles.public_profile(
            profile,
            "сэмпай",
            addresses=characters.addresses_for_character("sakura"),
        )
        assert sakura_public["effective_address"] == "сэмпай"
        assert sakura_public["auto_address"] == "сэмпай"
        assert public["api_keys"]["deepseek"] == {
            "configured": True,
            "masked": "••••3456",
        }
        assert public["api_keys"]["groq"]["masked"] == "••••4321"
        dumped = json.dumps(public, ensure_ascii=False)
        assert "sk-secret-123456" not in dumped
        assert "gsk-secret-654321" not in dumped

    def test_address_resolution_follows_gender_and_custom_value(self):
        assert (
            user_profiles.resolve_address(
                {"gender": "male", "address": ""}, "сэмпай"
            )
            == "сэр"
        )
        assert (
            user_profiles.resolve_address(
                {"gender": "female", "address": ""}, "сэмпай"
            )
            == "госпожа"
        )
        assert (
            user_profiles.resolve_address(
                {"gender": "male", "address": "шеф"}, "сэмпай"
            )
            == "шеф"
        )
        assert (
            user_profiles.resolve_address(
                {"gender": "unspecified", "address": ""}, "сэмпай"
            )
            == "сэмпай"
        )

    def test_character_addresses_differ_for_same_profile(self):
        jarvis = characters.addresses_for_character("jarvis")
        sakura = characters.addresses_for_character("sakura")
        kira = characters.addresses_for_character("kira")

        assert jarvis == {
            "male": "сэр",
            "female": "госпожа",
            "unspecified": "сэр",
        }
        assert sakura == {
            "male": "сэмпай",
            "female": "сэмпай",
            "unspecified": "сэмпай",
        }
        assert kira == {
            "male": "командир",
            "female": "командир",
            "unspecified": "командир",
        }
        assert len({repr(item) for item in (jarvis, sakura, kira)}) == 3
        for mapping in (jarvis, sakura, kira):
            for gender in ("male", "female", "unspecified"):
                assert (
                    user_profiles.resolve_address(
                        {"gender": gender, "address": ""},
                        "сэр",
                        addresses=mapping,
                    )
                    == mapping[gender]
                )

    def test_character_switch_changes_auto_address_but_keeps_custom(self):
        config = _config_with_profile(gender="female", address="")
        assert persona.normalize_config(config)["address"] == "госпожа"

        characters.apply_character(config, "sakura")
        normalized = persona.normalize_config(config)
        assert normalized["address"] == "сэмпай"
        assert "сэмпай" in persona.call_greeting(config)

        characters.apply_character(config, "kira")
        normalized = persona.normalize_config(config)
        assert normalized["address"] == "командир"
        assert "командир" in persona.call_greeting(config)

        custom = _config_with_profile(gender="female", address="шеф")
        for character_id in ("jarvis", "sakura", "kira"):
            characters.apply_character(custom, character_id)
            assert persona.normalize_config(custom)["address"] == "шеф"

    def test_prompts_include_gender_name_address_and_preferences(self):
        config = _config_with_profile(
            gender="male",
            preferences="Обращайся на «ты» и не шути про политику.",
            style="formal",
        )
        system = persona.build_system_prompt(config)
        assert "Обращайся к пользователю: «сэр»." in system
        assert "Имя пользователя: Ахмад." in system
        assert "Пол пользователя: мужской" in system
        assert "мужской род" in system
        assert "Обращайся на «ты» и не шути про политику." in system
        assert "официальный" in system.lower()

        call = persona.build_call_system_prompt(config)
        assert "Обращайся к пользователю: «сэр»." in call
        assert "Пол пользователя: мужской" in call
        assert "Обращайся на «ты»" in call

    def test_female_prompt_uses_female_forms(self):
        config = _config_with_profile(gender="female", address="")
        system = persona.build_system_prompt(config)
        assert "Обращайся к пользователю: «госпожа»." in system
        assert "Пол пользователя: женский" in system
        assert "женский род" in system
        assert "мужской род" not in system

    def test_flat_normalized_config_keeps_user_fields(self):
        config = _config_with_profile(
            gender="female", preferences="Поддерживай тёплый тон."
        )
        normalized = persona.normalize_config(config)
        again = persona.normalize_config(normalized)
        assert again["address"] == normalized["address"] == "госпожа"
        assert again["user_gender"] == "female"
        assert again["user_name"] == "Ахмад"
        assert again["user_preferences"] == "Поддерживай тёплый тон."

    def test_profile_api_keys_take_priority_over_env(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "env-deepseek")
        monkeypatch.setenv("GROQ_API_KEY", "env-groq")
        config = _config_with_profile(
            deepseek_api_key="sk-profile-priority",
            groq_api_key="gsk-profile-priority",
        )
        config["deepseek_api_key"] = "config-deepseek"
        config["groq_api_key"] = "config-groq"
        llm = config_module.get_llm_config(config)
        groq = config_module.get_groq_config(config)
        assert llm["api_key"] == "sk-profile-priority"
        assert llm["fallback_api_key"] == "gsk-profile-priority"
        assert groq["api_key"] == "gsk-profile-priority"

    def test_keys_are_preserved_when_field_is_empty_and_can_be_cleared(self):
        config = _config_with_profile()
        user_profiles.save_profile(
            config,
            {"title": "Новое имя", "deepseek_api_key": "", "groq_api_key": ""},
        )
        profile = user_profiles.get_active_profile(config)
        assert profile["title"] == "Новое имя"
        assert profile["api_keys"]["deepseek"] == "sk-profile-123456"
        assert profile["api_keys"]["groq"] == "gsk-profile-654321"

        user_profiles.save_profile(
            config, {"clear_deepseek_api_key": True}
        )
        assert user_profiles.get_active_profile(config)["api_keys"][
            "deepseek"
        ] == ""

    def test_create_switch_and_delete_profiles(self):
        config = _config_with_profile()
        second_id = user_profiles.save_profile(
            config,
            {
                "title": "Работа",
                "user_name": "Коллега",
                "gender": "female",
                "style": "detailed",
            },
            create_new=True,
            complete=True,
        )
        assert second_id != "default"
        assert config["active_user_profile"] == second_id
        assert user_profiles.onboarding_required(config) is False
        assert len(user_profiles.get_user_profiles(config)) == 2

        user_profiles.set_active_profile(config, "default")
        assert user_profiles.get_active_profile_id(config) == "default"

        new_active = user_profiles.delete_profile(config, "default")
        assert new_active == second_id
        assert list(user_profiles.get_user_profiles(config)) == [second_id]
        with pytest.raises(ValueError):
            user_profiles.delete_profile(config, second_id)

    def test_unknown_profile_switch_raises(self):
        config = _config_with_profile()
        with pytest.raises(ValueError):
            user_profiles.set_active_profile(config, "missing")


class TestUserProfileBridge:
    def test_bridge_complete_onboarding_and_management(
        self, monkeypatch
    ):
        config = {"language": "ru"}
        saved, notified, events = _patch_bridge_storage(monkeypatch, config)
        bridge = UiBridge()

        result = bridge.complete_onboarding(
            {
                "title": "Ахмад",
                "user_name": "Ахмад",
                "gender": "male",
                "preferences": "Кратко.",
                "deepseek_api_key": "sk-bridge-123456",
            }
        )
        assert result["onboarding_required"] is False
        assert result["profile"]["effective_address"] == "сэр"
        assert result["character"]["address"] == "сэр"
        assert "sk-bridge-123456" not in json.dumps(
            result, ensure_ascii=False
        )
        assert saved["user_profiles"]["default"]["api_keys"][
            "deepseek"
        ] == "sk-bridge-123456"
        assert notified
        assert events

        second = bridge.save_user_profile(
            {
                "title": "Гостья",
                "user_name": "Анна",
                "gender": "female",
                "style": "friendly",
                "new_profile": True,
                "complete": True,
            }
        )
        assert second["profile"]["gender"] == "female"
        assert second["profile"]["effective_address"] == "госпожа"
        second_id = second["active"]
        assert second_id != "default"

        switched = bridge.set_user_profile({"profile_id": "default"})
        assert switched["active"] == "default"
        assert switched["profile"]["effective_address"] == "сэр"

        deleted = bridge.delete_user_profile({"profile_id": second_id})
        assert len(deleted["profiles"]) == 1

    def test_bridge_profile_address_follows_character(self, monkeypatch):
        config = _config_with_profile(gender="female", address="")
        saved, notified, events = _patch_bridge_storage(monkeypatch, config)
        bridge = UiBridge()

        jarvis = bridge.get_user_profiles()
        assert jarvis["profile"]["effective_address"] == "госпожа"
        assert jarvis["address_by_gender"] == {
            "male": "сэр",
            "female": "госпожа",
            "unspecified": "сэр",
        }

        sakura_result = bridge.set_character({"character": "sakura"})
        assert sakura_result["character"]["address"] == "сэмпай"
        assert sakura_result["character"]["addresses"] == {
            "male": "сэмпай",
            "female": "сэмпай",
            "unspecified": "сэмпай",
        }
        sakura = bridge.get_user_profiles()
        assert sakura["profile"]["effective_address"] == "сэмпай"
        assert sakura["address_by_gender"] == {
            "male": "сэмпай",
            "female": "сэмпай",
            "unspecified": "сэмпай",
        }

        kira_result = bridge.set_character({"character": "kira"})
        assert kira_result["character"]["address"] == "командир"
        assert bridge.get_user_profiles()["profile"][
            "effective_address"
        ] == "командир"

        jarvis_result = bridge.set_character({"character": "jarvis"})
        assert jarvis_result["character"]["address"] == "госпожа"

    def test_get_user_profiles_masks_saved_keys(self, monkeypatch):
        config = _config_with_profile()
        _patch_bridge_storage(monkeypatch, config)
        data = UiBridge().get_user_profiles()
        dumped = json.dumps(data, ensure_ascii=False)
        assert "sk-profile-123456" not in dumped
        assert "gsk-profile-654321" not in dumped
        assert data["profile"]["api_keys"]["deepseek"]["configured"] is True
        assert data["onboarding_required"] is False

    def test_profile_methods_are_local_only(self):
        for method in (
            "get_user_profiles",
            "save_user_profile",
            "set_user_profile",
            "delete_user_profile",
            "complete_onboarding",
        ):
            assert method in remote_server.LOCAL_ONLY_METHODS


class TestLiveReconfigure:
    def test_llm_client_reconfigure_updates_key_and_provider(self):
        client = LLMClient(use_llm=False, api_key="")
        assert client.use_llm is False
        client.reconfigure(
            api_key="sk-new-key",
            provider="deepseek",
            model="deepseek-chat",
            base_url="",
            fallback_base_url="",
            fallback_model="",
            fallback_api_key="",
            enabled=True,
            request_timeout=60,
        )
        assert client.use_llm is True
        assert client.api_key == "sk-new-key"
        assert client.provider == "deepseek"
        assert client.request_timeout == 60

        client.reconfigure(
            api_key="gsk-new-key",
            provider="groq",
            model="openai/gpt-oss-120b",
            base_url="",
            fallback_base_url="",
            fallback_model="",
            fallback_api_key="",
            enabled=True,
        )
        assert client.provider == "groq"
        assert client.api_key == "gsk-new-key"
        assert "api.groq.com" in client.api_url
