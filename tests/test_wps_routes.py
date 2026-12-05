import unittest

from form_automation.adapters.wps import WPSAdapter


class WPSRouteTests(unittest.TestCase):
    def adapter(self, url):
        return WPSAdapter(None, {"direct_authorization_url": url})

    def test_short_share_link_maps_to_dynamic_write_route(self):
        adapter = self.adapter("https://f.wps.cn/g/EXAMPLEWPSINSPECT/")
        self.assertEqual(
            adapter._direct_write_route(),
            "https://f.wps.cn/ksform/w/write/EXAMPLEWPSINSPECT?solitaire=1#routePromt",
        )

    def test_sequence_and_write_routes_reuse_form_id(self):
        for url in (
            "https://f.wps.cn/ksform/w/seq/EXAMPLEWPSINSPECT",
            "https://f.wps.cn/ksform/w/write/EXAMPLEWPSINSPECT?source=test#routePromt",
        ):
            with self.subTest(url=url):
                self.assertEqual(
                    self.adapter(url)._direct_write_route(),
                    "https://f.wps.cn/ksform/w/write/EXAMPLEWPSINSPECT?solitaire=1#routePromt",
                )

    def test_route_comparison_ignores_query_and_fragment(self):
        adapter = self.adapter("https://f.wps.cn/g/EXAMPLEWPSINSPECT/")
        self.assertTrue(
            adapter._same_write_route("https://f.wps.cn/ksform/w/write/EXAMPLEWPSINSPECT?solitaire=1#routePromt")
        )
        self.assertTrue(adapter._same_write_route("https://f.wps.cn/ksform/w/write/EXAMPLEWPSINSPECT"))
        self.assertFalse(adapter._same_write_route("https://f.wps.cn/ksform/w/write/EXAMPLEWPSSUBMIT"))


if __name__ == "__main__":
    unittest.main()
