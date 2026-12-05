import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from form_automation.configuration import ConfigError, expand_short_config
from form_automation.contracts import Field, Form, PageState
from form_automation.operations import extract_template


ROOT = Path(__file__).resolve().parents[1]


class TemplateTests(unittest.TestCase):
    def test_invalid_start_time_fails_before_browser_opens(self):
        with tempfile.TemporaryDirectory() as d, \
             patch("form_automation.operations.DrissionBrowser", side_effect=AssertionError("browser opened")):
            with self.assertRaises(ConfigError):
                extract_template(
                    ROOT / "config/prefill.json",
                    "https://jielong.com/s/example",
                    "2026-12-05T015:30:00+08:00",
                    Path(d) / "generated.json",
                )

    def test_extract_template_previews_and_persists_unmatched_required(self):
        class Browser:
            url = "https://jielong.com/s/example"
            def __init__(self, config, runtime):
                self.root = Path(runtime)
            def restore_cookies(self, cookies):
                pass
            def cookies(self):
                return []
            def close(self):
                pass

        class Adapter:
            def __init__(self):
                self.form = Form([
                    Field("name", "姓名", "text", True, "#name"),
                    Field("phone", "联系电话", "text", True, "#phone"),
                    Field("note", "备注", "text", False, "#note"),
                ], True)
            def open(self, url):
                self.url = url
            def state(self):
                return PageState.UNKNOWN
            def fields(self):
                return self.form
            def prepare_fields(self):
                return self.form

        with tempfile.TemporaryDirectory() as d:
            base = expand_short_config(json.loads((ROOT / "config/prefill.json").read_text(encoding="utf-8")))
            base["runtime_dir"] = str(Path(d) / "runtime")
            base["artifacts_dir"] = str(Path(d) / "artifacts")
            base["accounts"]["main"]["session"] = "ephemeral"
            base["tasks"][0]["fields"] = [
                {"label": "姓名", "kind": "text", "required": True, "strategies": ["exact"], "value": "张三"},
                {"label": "备注", "kind": "text", "required": False, "strategies": ["exact"], "value": "不会填写"},
            ]
            base_path = Path(d) / "base.json"
            base_path.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
            output = Path(d) / "generated.json"
            with patch("form_automation.operations.DrissionBrowser", Browser), \
                 patch("form_automation.operations.create_adapter", return_value=Adapter()), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = extract_template(base_path, "https://jielong.com/s/example", "now", output)
            self.assertEqual(result["preview"][0]["field"], "姓名")
            self.assertEqual(result["needs_input"][0]["field"], "联系电话")
            generated = json.loads(output.read_text(encoding="utf-8"))
            self.assertTrue(generated["tasks"][0]["direct_authorization"])
            self.assertEqual(generated["tasks"][0]["mode"], "submit")
            self.assertEqual(len(generated["tasks"][0]["fields"]), 3)

    def test_extract_template_confirms_session_and_opens_normal_entry(self):
        class Browser:
            url = "https://jielong.com/s/example"
            def __init__(self, config, runtime):
                self.root = Path(runtime)
            def restore_cookies(self, cookies):
                pass
            def cookies(self):
                return []
            def close(self):
                pass

        class Adapter:
            def __init__(self):
                self.entered = False
            def open(self, url):
                self.url = url
            def state(self):
                return PageState.UNKNOWN
            def session_ready(self):
                return True
            def enter_if_needed(self):
                self.entered = True
                return True
            def fields(self):
                if not self.entered:
                    return Form([], False)
                return Form([Field("name", "姓名", "text", True, "#name")], True)
            def prepare_fields(self):
                return self.fields()

        adapter = Adapter()
        with tempfile.TemporaryDirectory() as d:
            base = expand_short_config(json.loads((ROOT / "config/prefill.json").read_text(encoding="utf-8")))
            base["runtime_dir"] = str(Path(d) / "runtime")
            base["artifacts_dir"] = str(Path(d) / "artifacts")
            base["accounts"]["main"]["session"] = "ephemeral"
            base_path = Path(d) / "base.json"
            base_path.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
            output = Path(d) / "generated.json"
            with patch("form_automation.operations.DrissionBrowser", Browser), \
                 patch("form_automation.operations.create_adapter", return_value=adapter), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = extract_template(base_path, "https://jielong.com/s/example", "now", output)
            self.assertTrue(adapter.entered)
            self.assertEqual(result["preview"][0]["field"], "姓名")
            generated = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(generated["tasks"][0]["fields"][0]["label"], "姓名")


if __name__ == "__main__":
    unittest.main()
