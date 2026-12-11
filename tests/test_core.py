import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nooblox.core import (apply_graphics, game_url, normalize_russian, parse_stats, restore_graphics,
                          translate, translate_lines)


class CoreTests(unittest.TestCase):
    def test_game_url_accepts_place_links_only(self):
        self.assertEqual(game_url("42"), "https://www.roblox.com/games/42")
        self.assertEqual(game_url("https://www.roblox.com/games/42/title?privateServerLinkCode=x"),
                         "https://www.roblox.com/games/42/title?privateServerLinkCode=x")
        for value in ("https://roblox.com.bad.example/games/42", "https://roblox.com@bad.example/games/42",
                      "javascript:alert(1)", "https://roblox.com/games/0", "https://roblox.com:444/games/42"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                game_url(value)

    def test_graphics_preserves_unmanaged_settings_and_restores_original(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "ClientAppSettings.json"
            original = {"FIntDebugForceMSAASamples": "1", "Other": "keep"}
            path.write_text(json.dumps(original))
            apply_graphics(path, "4", "3", "Vulkan")
            data = json.loads(path.read_text())
            self.assertEqual(data["FIntDebugForceMSAASamples"], "4")
            self.assertEqual(data["DFFlagTextureQualityOverrideEnabled"], "True")
            self.assertEqual(data["FFlagDebugGraphicsPreferVulkan"], "True")
            self.assertEqual(data["Other"], "keep")
            apply_graphics(path, "2", "0", "Direct3D 11")
            self.assertNotIn("FFlagDebugGraphicsPreferVulkan", json.loads(path.read_text()))
            restore_graphics(path)
            self.assertEqual(json.loads(path.read_text()), original)

    def test_graphics_rejects_malformed_config_and_unsupported_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "ClientAppSettings.json"
            path.write_text("{bad")
            with self.assertRaises(ValueError):
                apply_graphics(path, "4", "3", "Vulkan")
            self.assertEqual(path.read_text(), "{bad")
            with self.assertRaises(ValueError):
                apply_graphics(path, "999", "3", "Vulkan")

    def test_stats_use_labelled_numbers_only(self):
        self.assertEqual(parse_stats("60,3 FPS (16.6 ms)\nNetwork Ping: 46.25 ms"), ("60.3", "46.25"))
        self.assertEqual(parse_stats("FPS: 144\nPing\n92 ms"), ("144", "92"))
        self.assertEqual(parse_stats("CPU 16 ms\nGPU 44 ms\nCPU 7 FPS"), (None, None))
        self.assertEqual(parse_stats("Target FPS: 240\nPing: 80 ms"), (None, "80"))
        self.assertEqual(parse_stats("FPS: 60.2 Network Ping: 4.3975ms"), ("60.2", "4.3975"))
        self.assertEqual(parse_stats("FPS\nNetwork Ping\n60.2\n74 ms"), (None, None))

    @patch("nooblox.core.LOCAL_HTTP")
    def test_slang_dictionary_and_model_normalization(self, http):
        self.assertEqual(translate_lines(["Brainrot", "BTW", "gg wp"], "Русский", "gemma3:4b"),
                         ["Брэйнрот", "кстати", "хорошая игра, отлично сыграно"])
        self.assertEqual(normalize_russian("brain\trot, btw"), "Брэйнрот, кстати")
        http.open.assert_not_called()
        response = http.open.return_value.__enter__.return_value
        response.read.return_value = json.dumps({
            "message": {"content": json.dumps({"lines": ["btw, собери мозговая гниль"]})}
        }).encode()
        self.assertEqual(translate_lines(["gg", "btw, get the Brainrot"], "Русский", "gemma3:4b"),
                         ["хорошая игра", "кстати, собери Брэйнрот"])
        body = json.loads(http.open.call_args.args[0].data)
        self.assertEqual(json.loads(body["messages"][1]["content"]), ["кстати, get the Брэйнрот"])

    @patch("nooblox.core.LOCAL_HTTP")
    def test_batch_does_not_assign_incomplete_model_response_to_wrong_line(self, http):
        response = http.open.return_value.__enter__.return_value
        response.read.return_value = b'{"message":{"content":"{\"lines\":[\"hello\"]}"}}'
        with self.assertRaises(RuntimeError):
            translate_lines(["first", "second"], "Русский", "gemma3:4b")

    @patch("nooblox.core.LOCAL_HTTP")
    def test_translation_keeps_roles_separate_and_requests_local_model(self, http):
        response = http.open.return_value.__enter__.return_value
        response.read.return_value = json.dumps({"message": {"content": "изи, катка наша"}}).encode()
        self.assertEqual(translate("gg ez", "Русский", "gemma3:4b"), "изи, катка наша")
        request = http.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
        body = json.loads(request.data)
        self.assertEqual(body["messages"][1]["content"], "gg ez")
        with self.assertRaises(ValueError):
            translate("gg", "Русский", "gemma3:cloud")


if __name__ == "__main__":
    unittest.main()
