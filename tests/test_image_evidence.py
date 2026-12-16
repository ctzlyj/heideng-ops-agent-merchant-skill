import unittest

from heideng_merchant.image_evidence import canonical, observe

ID = {"shopId": "11", "venderId": "22", "productId": "33"}
A = "https://img10.360buyimg.com/n0/s450x450_jfs/t1/a/x.jpg.avif?q=80"
B = "https://img14.360buyimg.com/n1/s54x54_jfs/t1/b/x.jpg.avif?q=70"
C = "jfs/t1/c/y.jpg"
PA, PB = "jfs/t1/a/x.jpg", "jfs/t1/b/x.jpg"


def page(sid, gallery=(), options=(), **kw):
    p = {
        "skuId": sid,
        "shopId": "11",
        "venderId": "22",
        "productId": "33",
        "pageUrl": f"https://item.jd.com/{sid}.html",
        "gallery": list(gallery),
        "options": [{"name": n, "src": s} for n, s in options],
    }
    p.update(kw)
    return p


class CanonicalTest(unittest.TestCase):
    def test_valid_and_distinct_directories(self):
        self.assertEqual(canonical(A), PA)
        self.assertEqual(canonical(B), PB)
        self.assertEqual(canonical(C), C)
        self.assertNotEqual(canonical(A), canonical(B))

    def test_domain_confusion_rejected(self):
        for bad in (
            "http://img10.360buyimg.com/n0/s450x450_jfs/t1/a/x.jpg",
            "https://img10.360buyimg.com.evil.test/n0/s450x450_jfs/t1/a/x.jpg",
            "https://evil.test/img10.360buyimg.com/n0/s450x450_jfs/t1/a/x.jpg",
            "https://imgx.360buyimg.com/n0/s450x450_jfs/t1/a/x.jpg",
            "https://evil360buyimg.com/n0/s450x450_jfs/t1/a/x.jpg",
            "",
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(canonical(bad))


class ObserveTest(unittest.TestCase):
    def test_gallery_order_kept(self):
        g, _, _ = observe([page("1", gallery=[B, A, C])], ID, {"1": "红色"})
        self.assertEqual(g["1"], [PB, PA, C])

    def test_repeated_consistent_options_not_conflict(self):
        opts = [("红色", A), ("蓝色", B)]
        front = [page("1", [A], opts), page("2", [B], opts)]
        _, o, issues = observe(front, ID, {"1": "红色", "2": "蓝色"})
        self.assertEqual(o, {"1": PA, "2": PB})
        self.assertFalse(issues)

    def test_cross_page_conflict_pending(self):
        front = [page("1", [A], [("红色", A)]), page("2", [B], [("红色", B)])]
        _, o, issues = observe(front, ID, {"1": "红色", "2": "蓝色"})
        self.assertNotIn("1", o)
        self.assertNotIn("2", o)
        self.assertTrue(issues)

    def test_duplicate_name_on_page_pending(self):
        front = [page("1", [A], [("红色", A), ("红色", B)])]
        _, o, issues = observe(front, ID, {"1": "红色"})
        self.assertNotIn("1", o)
        self.assertTrue(issues)

    def test_same_alias_multiple_skus_pending(self):
        front = [page("1", [A], [("红色", A)])]
        _, o, issues = observe(front, ID, {"1": "红色", "2": "红色"})
        self.assertNotIn("1", o)
        self.assertNotIn("2", o)
        self.assertTrue(issues)

    def test_missing_front_stays_unknown(self):
        g, o, _ = observe([page("1", [A], [("红色", A)])], ID,
                          {"1": "红色", "3": "绿色"})
        self.assertIsNone(g.get("3"))
        self.assertNotIn("3", o)

    def test_rejects(self):
        cases = {
            "shop": [page("1", shopId="99")],
            "vender": [page("1", venderId="99")],
            "url": [page("1", pageUrl="https://item.jd.com/2.html")],
            "host": [page("1", pageUrl="https://item.jd.com.evil.test/1.html")],
            "dup": [page("1", [A]), page("1", [A])],
        }
        for name, front in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    observe(front, ID, {"1": "红色"})


if __name__ == "__main__":
    unittest.main()
