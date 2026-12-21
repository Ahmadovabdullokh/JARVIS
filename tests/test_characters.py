import unittest
from unittest.mock import patch

from app import characters, persona
from app.config import get_tts_config
from app.tts import TTS
from app.ui_bridge import UiBridge


class CharacterCatalogTests(unittest.TestCase):

    def test_default_character_is_jarvis(self):
        self.assertEqual(characters.normalize_id(None), "jarvis")
        self.assertEqual(characters.normalize_id("unknown"), "jarvis")
        self.assertEqual(characters.normalize_id(" SAKURA "), "sakura")

    def test_catalog_has_male_and_female_characters(self):
        genders = {item["gender"] for item in characters.list_characters()}
        self.assertEqual(genders, {"male", "female"})

    def test_every_character_has_voice_and_prompt(self):
        for character_id, item in characters.CHARACTERS.items():
            with self.subTest(character=character_id):
                self.assertTrue(item["voice"])
                self.assertIn(item["voice"], item["voices"])
                self.assertIn("{name}", item["prompt"])
                self.assertIn("{address}", item["prompt"])

    def test_every_character_has_ui_branding(self):
        required = (
            "brand",
            "mini_brand",
            "version",
            "boot_sub",
            "footer",
            "chat_title",
            "typing",
            "document_title",
        )
        for character_id in characters.CHARACTERS:
            with self.subTest(character=character_id):
                ui = characters.public_item(character_id)["ui"]
                for key in required:
                    self.assertTrue(ui.get(key), key)

    def test_every_character_has_distinct_gender_addresses(self):
        addresses = {
            character_id: characters.addresses_for_character(character_id)
            for character_id in characters.CHARACTERS
        }
        self.assertEqual(
            addresses["jarvis"],
            {"male": "сэр", "female": "госпожа", "unspecified": "сэр"},
        )
        self.assertEqual(
            addresses["sakura"],
            {
                "male": "сэмпай",
                "female": "сэмпай",
                "unspecified": "сэмпай",
            },
        )
        self.assertEqual(
            addresses["kira"],
            {
                "male": "командир",
                "female": "командир",
                "unspecified": "командир",
            },
        )
        self.assertEqual(len(set(map(repr, addresses.values()))), 3)
        for character_id, item in addresses.items():
            with self.subTest(character=character_id):
                self.assertEqual(
                    characters.public_item(character_id)["addresses"],
                    item,
                )

    def test_ui_branding_matches_character(self):
        sakura = characters.public_item("sakura")
        kira = characters.public_item("kira")

        self.assertEqual(sakura["name"], "Сакура")
        self.assertEqual(sakura["ui"]["chat_title"], "Чат с Сакурой")
        self.assertEqual(sakura["ui"]["brand"], "SAKURA")
        self.assertEqual(kira["ui"]["typing"], "КИРА ОБРАБАТЫВАЕТ")
        self.assertEqual(
            characters.public_item("jarvis")["ui"]["brand"],
            "J.A.R.V.I.S.",
        )


class CharacterPersonalityTests(unittest.TestCase):

    def test_every_character_has_personality_and_call_lines(self):
        required_lines = (
            "greeting",
            "startup_suffix",
            "wake",
            "exit",
            "call_greeting",
            "call_farewell",
        )
        required_replies = (
            "greeting",
            "status",
            "identity",
            "abilities",
            "thanks",
            "remembered",
            "memory_cleared",
        )
        for character_id, item in characters.CHARACTERS.items():
            with self.subTest(character=character_id):
                public = characters.public_item(character_id)
                self.assertTrue(public["traits"])
                self.assertTrue(public["self_intro"])
                self.assertTrue(public["call_greeting"])
                self.assertTrue(public["call_farewell"])
                for key in required_lines:
                    self.assertTrue(item["lines"].get(key), key)
                    if key != "startup_suffix":
                        self.assertIn("{", item["lines"][key], key)
                for key in required_replies:
                    self.assertTrue(item["local_replies"].get(key), key)
                self.assertIn("ХАРАКТЕР", item["prompt"])
                self.assertIn("ПРИМЕРЫ ИНТОНАЦИИ", item["prompt"])
                self.assertIn(
                    "никогда не называй себя другим именем",
                    item["prompt"],
                )

    def test_character_local_replies_are_distinct(self):
        from app import commands
        from app.commands import handle_command

        with commands.persona_context(
            {"persona": {"character": "sakura", "name": "Сакура",
                         "address": "сэмпай"}}
        ):
            sakura = handle_command("кто ты")
            greeting = handle_command("привет")
        with commands.persona_context(
            {"persona": {"character": "kira", "name": "Кира",
                         "address": "командир"}}
        ):
            kira = handle_command("кто ты")
        self.assertIn("Сакура", sakura)
        self.assertNotIn("JARVIS", sakura)
        self.assertIn("сэмпай", greeting)
        self.assertIn("Кира", kira)
        self.assertNotIn("JARVIS", kira)
        self.assertNotEqual(sakura, kira)

    def test_normalized_flat_config_keeps_character_and_name(self):
        normalized = persona.normalize_config(
            {"character": "sakura", "name": "Сакура", "address": "сэмпай"}
        )
        self.assertEqual(normalized["character"], "sakura")
        self.assertEqual(normalized["name"], "Сакура")
        prompt = persona.build_system_prompt(normalized)
        self.assertIn("аниме-помощница", prompt)
        self.assertNotIn("дворецкий", prompt)
        line = persona.startup_line(normalized)
        self.assertIn("Сакура", line)
        self.assertNotIn("JARVIS", line)
        call_prompt = persona.build_call_system_prompt(normalized)
        self.assertIn("ТЕЛЕФОННОГО ЗВОНКА", call_prompt)
        self.assertIn("Сакура", call_prompt)

    def test_stale_jarvis_name_does_not_override_character(self):
        normalized = persona.normalize_config(
            {"persona": {"character": "kira", "name": "JARVIS",
                         "address": "командир"}}
        )
        self.assertEqual(normalized["name"], "Кира")
        self.assertIn("Кира", persona.call_greeting(normalized))


class CharacterPromptTests(unittest.TestCase):

    def test_jarvis_prompt_keeps_butler_style(self):
        prompt = persona.build_system_prompt(
            {"persona": {"character": "jarvis", "name": "JARVIS",
                         "address": "сэр"}},
        )

        self.assertIn("дворецкий-ИИ", prompt)
        self.assertIn("«сэр»", prompt)

    def test_sakura_prompt_uses_anime_girl_style(self):
        prompt = persona.build_system_prompt(
            {"persona": {"character": "sakura", "name": "Сакура",
                         "address": "сэмпай"}},
        )

        self.assertIn("Сакура", prompt)
        self.assertIn("аниме-помощница", prompt)
        self.assertIn("женском роде", prompt)
        self.assertNotIn("дворецкий", prompt)

    def test_safety_rules_are_shared_by_all_characters(self):
        for character_id in characters.CHARACTERS:
            with self.subTest(character=character_id):
                prompt = persona.build_system_prompt(
                    {"persona": {"character": character_id}},
                )
                self.assertIn("screen_send", prompt)
                self.assertIn("Характер и речь персонажа", prompt)

    def test_normalize_config_resolves_character(self):
        self.assertEqual(
            persona.normalize_config({"persona": {"character": "kira"}})[
                "character"
            ],
            "kira",
        )
        self.assertEqual(
            persona.normalize_config({})["character"],
            "jarvis",
        )


class CharacterApplyTests(unittest.TestCase):

    def test_apply_sets_persona_and_voice(self):
        config = {"persona": {"humor": "subtle"}, "tts": {"output_device": "x"}}

        characters.apply_character(config, "sakura")

        self.assertEqual(config["persona"]["character"], "sakura")
        self.assertEqual(config["persona"]["name"], "Сакура")
        self.assertEqual(config["persona"]["address"], "сэмпай")
        self.assertEqual(config["persona"]["humor"], "subtle")
        self.assertEqual(config["tts"]["gender"], "female")
        self.assertEqual(config["tts"]["voice"], "en-US-AvaMultilingualNeural")
        self.assertEqual(config["tts"]["output_device"], "x")

    def test_tts_config_reads_applied_character(self):
        config = characters.apply_character({}, "sakura")

        tts_config = get_tts_config(config)

        self.assertEqual(tts_config["gender"], "female")
        self.assertEqual(tts_config["voice"], "en-US-AvaMultilingualNeural")
        self.assertEqual(tts_config["pitch"], "+25Hz")
        self.assertEqual(tts_config["rate"], 185)
        self.assertIn(
            "en-US-EmmaMultilingualNeural",
            tts_config["fallback_voices"],
        )

    def test_jarvis_stays_male_by_default(self):
        tts_config = get_tts_config({})

        self.assertEqual(tts_config["gender"], "male")
        self.assertIsNone(tts_config["fallback_voices"])

    def test_notify_calls_subscribers_and_survives_errors(self):
        seen = []

        def broken(config):
            raise RuntimeError("boom")

        def good(config):
            seen.append(config["persona"]["character"])

        characters.subscribe(broken)
        characters.subscribe(good)
        try:
            characters.notify(characters.apply_character({}, "kira"))
        finally:
            characters._LISTENERS.remove(broken)
            characters._LISTENERS.remove(good)

        self.assertEqual(seen, ["kira"])

    def test_sakura_applied_to_tts_switches_voice_live(self):
        tts = TTS()
        config = characters.apply_character({}, "sakura")
        tts_config = get_tts_config(config)

        tts.configure(
            voice=tts_config["voice"],
            voices=tts_config["voices"],
            pitch=tts_config["pitch"],
            rate=tts_config["rate"],
            gender=tts_config["gender"],
            fallback_voices=tts_config["fallback_voices"],
        )

        self.assertEqual(tts.gender, "female")
        self.assertEqual(tts.voices[0], "en-US-AvaMultilingualNeural")
        self.assertNotIn("en-US-BrianMultilingualNeural", tts.voices)


class CharacterBridgeTests(unittest.TestCase):

    def test_set_character_writes_config_and_notifies(self):
        saved = {}
        config = {"persona": {"name": "JARVIS"}}

        with (
            patch(
                "app.ui_bridge.config_module.read_config_file",
                return_value=config,
            ),
            patch(
                "app.ui_bridge.config_module.save_config",
                side_effect=lambda value: saved.update(value),
            ),
            patch("app.ui_bridge.characters.notify") as notify,
        ):
            result = UiBridge().set_character({"character": "sakura"})

        self.assertEqual(result["active"], "sakura")
        self.assertEqual(result["character"]["ui"]["brand"], "SAKURA")
        self.assertEqual(saved["persona"]["character"], "sakura")
        notify.assert_called_once()

    def test_get_characters_lists_active_character(self):
        with patch(
            "app.ui_bridge.config_module.read_config_file",
            return_value={"persona": {"character": "kira"}},
        ):
            data = UiBridge().get_characters()

        self.assertEqual(data["active"], "kira")
        self.assertEqual(
            {item["id"] for item in data["items"]},
            set(characters.CHARACTERS),
        )
        self.assertTrue(all(item["ui"]["brand"] for item in data["items"]))


if __name__ == "__main__":
    unittest.main()
