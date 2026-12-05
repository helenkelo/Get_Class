import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from form_automation.adapters.base import DOMAdapter
from form_automation.browser import DrissionBrowser
from form_automation.configuration import expand_short_config, validate
from form_automation.contracts import PageState
from form_automation.safety import INSPECT, SUBMIT, SafetyError
from form_automation.signature_test import _wait_for_open, run_signature_test
from form_automation.special_fields import synthetic_handwriting


class HandwritingTests(unittest.TestCase):
    def test_simple_test_mark_glyphs(self):
        one = synthetic_handwriting("一", 320, 120, test_authorized=True, cursive=False)
        digit = synthetic_handwriting("1", 320, 120, test_authorized=True, cursive=True)
        self.assertEqual((one.status, len(one.strokes)), ("synthetic_test_only", 1))
        self.assertEqual((digit.status, len(digit.strokes)), ("synthetic_test_only", 1))
        self.assertTrue(all(0 < p.x < 320 and 0 < p.y < 120 for stroke in one.strokes + digit.strokes for p in stroke))

    def test_cursive_has_joined_strokes_and_rejects_missing_variants(self):
        text = "\u50bb\u74dc"
        for width, height in ((540, 266), (110, 180), (500, 40)):
            regular = synthetic_handwriting(text, width, height, test_authorized=True, cursive=False)
            cursive = synthetic_handwriting(text, width, height, test_authorized=True, cursive=True)
            self.assertEqual(len(regular.strokes), 18)
            self.assertEqual(len(cursive.strokes), 11)
            self.assertTrue(all(0 < p.x < width and 0 < p.y < height for stroke in cursive.strokes for p in stroke))
        missing = synthetic_handwriting(text + "A", 540, 266, test_authorized=True, cursive=True)
        self.assertEqual((missing.status, missing.strokes), ("unsupported", []))

    def test_order_bounds_and_timing(self):
        result = synthetic_handwriting("\u5c71\u6c34\u6c38", 400, 120, test_authorized=True, cursive=False)
        self.assertEqual(result.status, "synthetic_test_only")
        self.assertEqual(len(result.strokes), 12)
        for stroke in result.strokes:
            self.assertEqual(stroke[0].seconds, 0)
            self.assertTrue(all(p.seconds > 0 for p in stroke[1:]))
            self.assertTrue(all(0 < p.x < 400 and 0 < p.y < 120 for p in stroke))
        self.assertLess(max(p.x for s in result.strokes[:3] for p in s),
                        min(p.x for s in result.strokes[3:7] for p in s))
        self.assertEqual(result, synthetic_handwriting("\u5c71\u6c34\u6c38", 400, 120, test_authorized=True, cursive=False))

    def test_default_joins_two_strokes_without_leaving_canvas(self):
        for width, height in ((632, 268), (684, 300), (95, 260)):
            with self.subTest(width=width, height=height):
                text = "\u5c71\u6c34"
                default = synthetic_handwriting(text, width, height, test_authorized=True)
                self.assertEqual(default, synthetic_handwriting(text, width, height, test_authorized=True, cursive=True))
                self.assertEqual(len(default.strokes), 5)
                self.assertEqual(len(synthetic_handwriting(text, width, height, test_authorized=True, cursive=False).strokes), 7)
                self.assertTrue(all(0 < p.x < width and 0 < p.y < height for stroke in default.strokes for p in stroke))

    def test_rejects_unauthorized_or_unsupported_without_partial_strokes(self):
        denied = synthetic_handwriting("\u5c71", 320, 100, test_authorized=False)
        self.assertEqual((denied.status, denied.strokes), ("manual_required", []))
        for text, width, height in (("\u5c71A", 320, 100), ("", 320, 100),
                                    ("\u5c71" * 9, 320, 100), ("\u5c71\u6c34", 20, 100),
                                    ("\u5c71", float("nan"), 100), ("\u5c71", 320, float("inf"))):
            with self.subTest(text=text, width=width, height=height):
                result = synthetic_handwriting(text, width, height, test_authorized=True)
                self.assertEqual((result.status, result.strokes), ("unsupported", []))


class FormHandwritingTests(unittest.TestCase):
    def setUp(self):
        self.browser = DrissionBrowser.__new__(DrissionBrowser)
        self.browser.tab = SimpleNamespace(url=SUBMIT['tencent'])
        self.canvas = Mock(tag='canvas', rect=SimpleNamespace(size=(320, 120)))
        self.actions = Mock()

    def draw(self, authorized=True):
        self.browser.draw_form_test_handwriting('tencent', self.canvas, self.actions,
                                                lambda: None, test_authorized=authorized)

    def test_denies_unapproved_landing_or_authorization_before_touching_canvas(self):
        for url, authorization in ((SUBMIT['tencent'], False), (INSPECT['tencent'], True),
                                   (SUBMIT['tencent'] + '?unexpected=1', True)):
            with self.subTest(url=url), self.assertRaises(SafetyError):
                self.browser.tab.url = url
                self.draw(authorization)
        self.canvas.run_js.assert_not_called()
        self.assertFalse(self.actions.mock_calls)

    def test_existing_ink_is_not_overwritten(self):
        self.canvas.run_js.side_effect = [True, False]
        with self.assertRaisesRegex(SafetyError, 'not empty'):
            self.draw()
        self.assertFalse(self.actions.mock_calls)

    def test_rejects_unchanged_canvas_even_if_all_strokes_were_dispatched(self):
        self.canvas.run_js.side_effect = lambda js, *_: 'data:image/png;base64,static' if 'toDataURL' in js else True
        with self.assertRaisesRegex(SafetyError, 'did not change'):
            self.draw()
        self.assertEqual((self.actions.hold.call_count, self.actions.release.call_count), (5, 5))

    def test_stops_before_next_stroke_when_page_leaves_approved_landing(self):
        self.canvas.run_js.side_effect = [True, True, 'data:image/png;base64,before', True]
        self.actions.release.side_effect = lambda: setattr(self.browser.tab, 'url', INSPECT['tencent'])
        with self.assertRaisesRegex(SafetyError, 'page changed'):
            self.draw()
        self.actions.hold.assert_called_once()
        self.actions.release.assert_called_once()

    def test_save_requires_readback(self):
        with self.assertRaisesRegex(SafetyError, 'not confirmed'):
            DOMAdapter(None, {}).verify_signature_saved(lambda: None, lambda: False, timeout=0)

    def test_signature_waits_for_delayed_manual_dialog(self):
        now = [0.0]
        adapter = Mock()
        adapter.state.side_effect = [PageState.OPEN, PageState.MANUAL]
        adapter.manual_reason = None
        with self.assertRaisesRegex(SafetyError, 'not ready'):
            _wait_for_open(
                adapter,
                2,
                settle_seconds=.5,
                clock=lambda: now[0],
                pause=lambda seconds: now.__setitem__(0, now[0] + seconds),
            )

    def test_signature_requires_a_stable_open_form(self):
        now = [0.0]
        adapter = Mock()
        adapter.state.return_value = PageState.OPEN
        adapter.manual_reason = None
        _wait_for_open(
            adapter,
            2,
            settle_seconds=.5,
            clock=lambda: now[0],
            pause=lambda seconds: now.__setitem__(0, now[0] + seconds),
        )
        self.assertGreaterEqual(now[0], .5)

    @patch('form_automation.signature_test._run_test')
    def test_command_cannot_promote_inspect_task_or_inspect_only_link(self, run):
        for mode, url in (('inspect', SUBMIT['tencent']), ('fill', INSPECT['tencent'])):
            settings = SimpleNamespace(path=Mock(), data={'accounts': {'account': {'authorized': True}}},
                                       tasks=[{'id': 'test', 'mode': mode, 'platform': 'tencent', 'url': url,
                                               'account': 'account', 'automation_authorized': True, 'test_data': True}])
            with self.assertRaises(SafetyError):
                run_signature_test(settings, 'test')
        run.assert_not_called()

    def test_short_config_builds_only_supported_test_signature_modes(self):
        base = {
            "account": "main",
            "platforms": ["jielong"],
            "personal": {},
            "rules": [{"match": ["签名"], "kind": "signature", "fill_optional": False}],
        }
        cases = {
            "line": ("line", ""),
            "一": ("glyphs", "一"),
            "1": ("glyphs", "1"),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                config = expand_short_config({**base, "test_signature": value})
                validate(config)
                profile = config["platforms"]["jielong"]["profile"]
                self.assertEqual((profile["test_signature_mode"], profile["test_signature_text"]), expected)
                self.assertTrue(profile["direct_test_signature"])
        with self.assertRaises(ValueError):
            expand_short_config({**base, "test_signature": "测试用户"})
