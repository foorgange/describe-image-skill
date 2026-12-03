import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "describe_image.py"
SPEC = importlib.util.spec_from_file_location("describe_image", SCRIPT)
describe_image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(describe_image)


class DescribeImageTests(unittest.TestCase):
    def test_auto_extract_uses_only_latest_user_images(self):
        rows = [
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "b2xk"}}
            ]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "YXNzaXN0YW50"}}
            ]}},
            {"type": "response_item", "payload": {"type": "message", "role": "tool", "content": [
                {"type": "input_image", "image_url": {"url": "data:image/png;base64,dG9vbA=="}}
            ]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                {"type": "input_image", "image_url": {"url": "data:image/png;base64,bmV3MQ=="}},
                {"type": "input_image", "image_url": {"url": "data:image/jpeg;base64,bmV3Mg=="}}
            ]}},
            {"role": "model", "parts": [{"inlineData": {"mimeType": "image/png", "data": "bW9kZWw="}}]},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "tool-1", "content": "done"}
            ]}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Path(tmp) / "session.jsonl"
            transcript.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
            latest = describe_image.extract_images_from_transcript(str(transcript), latest_user_only=True)
            explicit = describe_image.extract_images_from_transcript(str(transcript))

        self.assertEqual([data for _, data in latest], ["bmV3MQ==", "bmV3Mg=="])
        self.assertEqual(len(explicit), 5)

    def test_setup_clears_key_only_when_provider_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            for choice, expected_key in (("2", ""), ("1", "old-key")):
                with self.subTest(choice=choice):
                    config_path.write_text(json.dumps({
                        "provider": "siliconflow",
                        "base_url": "https://api.siliconflow.cn/v1",
                        "model": "old-model",
                        "api_key": "old-key",
                    }), encoding="utf-8")
                    with patch.object(describe_image, "CONFIG_PATH", str(config_path)), \
                         patch("builtins.input", side_effect=[choice, "", "", ""]), \
                         patch.object(describe_image.getpass, "getpass", return_value=""), \
                         patch.dict(os.environ, {
                             "DESCRIBE_IMAGE_API_KEY": "",
                             "DESCRIBE_IMAGE_BASE_URL": "",
                             "DESCRIBE_IMAGE_MODEL": "",
                         }), \
                         contextlib.redirect_stdout(io.StringIO()), \
                         contextlib.redirect_stderr(io.StringIO()):
                        describe_image.run_setup()
                    saved = json.loads(config_path.read_text(encoding="utf-8"))
                    self.assertEqual(saved["api_key"], expected_key)

    def test_bad_config_and_non_utf8_memory_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            config_path.write_text(json.dumps({
                "base_url": 123,
                "model": [],
                "api_key": {},
                "default_prompt": None,
                "max_tokens": 0,
                "temperature": "hot",
            }), encoding="utf-8")
            memory_path = Path(tmp) / "AGENTS.md"
            memory_path.write_bytes(b"\xff\xfe")
            with patch.object(describe_image, "CONFIG_PATH", str(config_path)), \
                 patch.dict(os.environ, {
                     "DESCRIBE_IMAGE_API_KEY": "",
                     "DESCRIBE_IMAGE_BASE_URL": "",
                     "DESCRIBE_IMAGE_MODEL": "",
                 }), \
                 contextlib.redirect_stderr(io.StringIO()) as stderr:
                cfg = describe_image.load_config()
                written = describe_image._ensure_memory_file(str(memory_path))

            defaults = describe_image.default_config()
            for name in ("base_url", "model", "api_key", "default_prompt", "max_tokens", "temperature"):
                self.assertEqual(cfg[name], defaults[name])
            self.assertEqual(written, 0)
            self.assertIn("警告", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
