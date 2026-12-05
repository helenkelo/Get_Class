import random
import unittest
from form_automation.contracts import Field, Choice
from form_automation.matching import decide, missing, select_rule, normalize

NORMAL = {"nfkc": True, "casefold": True, "whitespace": True, "punctuation": True}


class MatchingTests(unittest.TestCase):
    def setUp(self):
        self.field = Field("x", "学院", "single", True, "#x", [Choice("计算机学院", "#a"), Choice("软件学院", "#b")])
        self.rule = {"label": "学院", "kind": "single", "required": True, "strategies": ["exact", "fuzzy", "default", "random"], "threshold": .6, "normalization": NORMAL, "value": "计算机学院", "default": "软件学院", "random": {"choices": ["计算机学院", "软件学院"], "count": 1}}

    def test_exact(self):
        self.assertEqual(decide(self.field, [self.rule]).strategy, "exact")

    def test_fuzzy(self):
        self.rule["value"] = "计算机学"
        self.assertEqual(decide(self.field, [self.rule]).strategy, "fuzzy")

    def test_default(self):
        self.rule["value"] = "totally different"
        self.assertEqual(decide(self.field, [self.rule]).value, ["软件学院"])

    def test_random_scoped(self):
        self.rule["strategies"] = ["random"]
        d = decide(self.field, [self.rule], random.Random(1))
        self.assertIn(d.value[0], self.rule["random"]["choices"])

    def test_invisible_candidates_are_not_randomly_guessed(self):
        self.field.choices = []
        self.assertFalse(decide(self.field, [self.rule]).matched)

    def test_random_when_missing_uses_only_visible_candidates(self):
        rule = {**self.rule, "kind": "single", "strategies": ["exact"], "random_when_missing": True}
        rule.pop("value", None)
        decision = decide(self.field, [rule], random.Random(1))
        self.assertTrue(decision.matched)
        self.assertEqual(decision.strategy, "random_missing")
        self.assertIn(decision.value[0], {"计算机学院", "软件学院"})

    def test_ambiguous_choices_are_missing(self):
        self.field.choices.append(Choice("计算机学院", "#duplicate"))
        self.rule["strategies"] = ["exact"]
        self.assertFalse(decide(self.field, [self.rule]).matched)

    def test_missing_required_report(self):
        d = decide(self.field, [])
        report = missing([self.field], [d], [])
        self.assertEqual(report[0]["field"], "学院")
        self.assertIn("action", report[0])

    def test_unknown_required_is_blocked(self):
        self.field.required = None
        self.assertEqual(missing([self.field], [decide(self.field, [])], [])[0]["match"], "unknown_required")

    def test_page_required_cannot_be_disabled_by_config(self):
        self.rule["required"] = False
        self.rule["value"] = None
        self.rule["strategies"] = ["exact"]
        self.assertTrue(missing([self.field], [decide(self.field, [self.rule])], [self.rule]))

    def test_optional_field_is_skipped_by_default(self):
        self.field.required = False
        self.rule["required"] = False
        decision = decide(self.field, [self.rule])
        self.assertFalse(decision.matched)
        self.assertIn("Optional", decision.reason)
        self.assertEqual(missing([self.field], [decision], [self.rule]), [])

    def test_optional_field_requires_explicit_fill_setting(self):
        self.field.required = False
        self.rule["required"] = False
        self.rule["fill_optional"] = True
        self.assertEqual(decide(self.field, [self.rule]).strategy, "exact")

    def test_multi_count(self):
        self.field.kind = self.rule["kind"] = "multi"
        self.rule["strategies"] = ["random"]
        self.rule["random"]["count"] = 2
        self.assertEqual(len(decide(self.field, [self.rule]).value), 2)

    def test_disabled(self):
        self.field.editable = False
        self.assertFalse(decide(self.field, [self.rule]).matched)

    def test_explicit_text_candidates(self):
        field = Field("x", "备注", "text", True, "#x")
        rule = {"label": "备注", "kind": "text", "required": True, "strategies": ["fuzzy"], "value": "自动化测", "text_candidates": ["自动化测试"], "normalization": NORMAL, "threshold": .6}
        self.assertEqual(decide(field, [rule]).value, "自动化测试")

    def test_text_candidate_source_can_be_overridden(self):
        field = Field("x", "备注", "text", True, "#x")
        rule = {"label": "备注", "kind": "text", "required": True, "strategies": ["fuzzy"],
                "value": "自动化测", "text_candidates": [], "备用文本": "自动化测试",
                "text_candidate_sources": ["备用文本"], "normalization": NORMAL, "threshold": .6}
        self.assertEqual(decide(field, [rule]).value, "自动化测试")

    def test_alias_and_duplicate_rules(self):
        self.rule["label"] = "院系"
        self.rule["aliases"] = ["学院"]
        self.assertIs(select_rule(self.field, [self.rule]), self.rule)
        self.assertIsNone(select_rule(self.field, [self.rule, dict(self.rule)]))

    def test_auto_kind_matches_text_and_single(self):
        rule = {
            "label": "班级",
            "aliases": ["班级/部门"],
            "kind": "auto",
            "required": False,
            "fill_optional": True,
            "field_match": "fuzzy",
            "threshold": .6,
            "normalization": NORMAL,
            "strategies": ["exact"],
            "value": "测试班级",
        }
        text = Field("x", "3.班级", "text", False, "#text")
        single = Field("y", "5.班级", "single", False, "#single", [Choice("测试班级", "#choice")])
        self.assertEqual(decide(text, [rule]).value, "测试班级")
        self.assertEqual(decide(single, [rule]).value, ["测试班级"])

    def test_single_item_list_can_fill_text_and_fuzzy_choice(self):
        rule = {
            "label": "学院",
            "aliases": ["院系"],
            "kind": "auto",
            "required": False,
            "fill_optional": True,
            "field_match": "fuzzy",
            "threshold": .6,
            "normalization": NORMAL,
            "strategies": ["exact", "fuzzy"],
            "value": ["计算机学院"],
        }
        text = Field("x", "4.学院", "text", False, "#text")
        single = Field("y", "5.学院", "single", True, "#single", [Choice("人工智能", "#a"), Choice("计算机", "#b")])
        self.assertEqual(decide(text, [rule]).value, "计算机学院")
        self.assertEqual(decide(single, [rule]).value, ["计算机"])

    def test_normalization_is_explicit(self):
        self.assertEqual(normalize(" ＡＢ！ ", NORMAL), "ab")
        self.assertEqual(normalize(" ＡＢ！ ", {}), " ＡＢ！ ")

    def test_readonly_populated_field_is_satisfied_without_input(self):
        field = Field("x", "学院", "text", True, "#x", editable=False, populated=True)
        rule = {**self.rule, "kind": "text", "strategies": ["exact"]}
        decision = decide(field, [rule])
        self.assertTrue(decision.matched)
        self.assertEqual(decision.strategy, "manual")
        self.assertEqual(missing([field], [decision], [rule]), [])

    def test_readonly_empty_field_still_requires_manual_action(self):
        field = Field("x", "学院", "text", True, "#x", editable=False, populated=False)
        rule = {**self.rule, "kind": "text", "strategies": ["exact"]}
        decision = decide(field, [rule])
        self.assertFalse(decision.matched)
        self.assertTrue(missing([field], [decision], [rule]))
