import unittest

from form_automation.configuration import expand_short_config


class ShortConfigTests(unittest.TestCase):
    def test_optional_fill_applies_to_all_platforms_unless_rule_overrides(self):
        config = expand_short_config({
            "account": "main",
            "platforms": ["tencent", "wps", "jielong"],
            "optional_fill": False,
            "personal": {"备注": "备用文本", "其他": "另一个文本"},
            "rules": [
                {"match": ["备注"], "from": "备注"},
                {"match": ["其他"], "from": "其他", "fill_optional": True},
            ],
        })
        for task in config["tasks"]:
            self.assertFalse(task["fields"][0]["fill_optional"])
            self.assertTrue(task["fields"][1]["fill_optional"])

    def test_random_when_missing_is_preserved_in_short_config(self):
        config = expand_short_config({
            "account": "main",
            "platforms": ["tencent", "wps", "jielong"],
            "personal": {},
            "rules": [{"match": ["学院"], "random_when_missing": True}],
        })
        for task in config["tasks"]:
            self.assertTrue(task["fields"][0]["random_when_missing"])


if __name__ == "__main__":
    unittest.main()
