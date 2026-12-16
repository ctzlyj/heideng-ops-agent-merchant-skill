"""Only in-memory page events. No session, profile, credential, SDK, browser or network."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from heideng_merchant import desk_web as web


SHOP = dict(shopId="123", venderId="456", shopName="合成店铺甲")
DAY = "2026-11-30"


def score(**overrides):
    record = dict(SHOP, afterServiceScore="4.50", logisticsLvyueScore=0, dsrScoreRate=None)
    return dict(record, **overrides)


def metrics(sales="32.00", orders=2):
    return {web.METRICS["sales"]: sales, web.METRICS["orders"]: orders,
            web.METRICS["visitors"]: 0, web.METRICS["conversion"]: "--"}


def response(method, data, *, host="szgateway.jd.com", status=200, body=None):
    request = SimpleNamespace(post_data=json.dumps(body or {"startDate": DAY, "endDate": DAY}))
    return SimpleNamespace(url=f"https://{host}/api/{method}.ajax", status=status,
                           request=request, json=lambda: data)


def overview(left="4.50", right="4.5", count=0):
    return {"dashboard": {"scores": {"afterServiceScore": left}, "pending": {"待打印订单": count}},
            "analytics": {"scores": {"afterServiceScore": right}}}


class SyntheticPage:
    def __init__(self, *events, redirect=None, title=SHOP["shopName"]):
        self.events, self.redirect, self.title = events, redirect, title

    def on(self, event, callback):
        assert event == "response"
        self.callback = callback

    def goto(self, url, **options):
        self.url = self.redirect or url
        for event in self.events:
            self.callback(event)

    def wait_for_timeout(self, milliseconds):
        pass

    def locator(self, selector):
        assert selector == "body"
        return SimpleNamespace(inner_text=lambda **kwargs: self.title)


def capture(*events, page_url=web.SZ, **kwargs):
    # The clock also bounds negative cases such as a login redirect.
    page = SyntheticPage(*events, **kwargs)
    with patch.object(web.time, "monotonic", side_effect=range(100)):
        return web._capture(page, page_url, SHOP)


class DeskWebTests(unittest.TestCase):
    def test_raw_values_distinguish_unknown_zero_and_boolean(self):
        for value in (None, False, True, "", " ", "--", "1,000", "1e3", "NaN", "inf", {}, []):
            with self.subTest(value=value):
                self.assertIsNone(web._num(value))
        self.assertEqual(web._num(0), "0")
        self.assertEqual(web._num("0.00"), "0.00")
        self.assertEqual(web._num("0.125"), "0.125")

    def test_score_requires_merchant_and_matching_shop(self):
        expected = web._scores({"body": {"data": [score(venderId=456, shopId=123)]}}, SHOP)
        self.assertEqual(expected["afterServiceScore"], "4.50")
        self.assertEqual(expected["logisticsLvyueScore"], "0")
        self.assertIsNone(expected["dsrScoreRate"])
        self.assertTrue(set(expected) <= set(web.SCORES))
        self.assertIsNone(web._scores({"shopId":"123", "afterServiceScore":1}, SHOP))
        self.assertIsNone(web._scores({"venderId":"456", "afterServiceScore":1}, SHOP))

    def test_score_conflict_fails_even_among_valid_records(self):
        for change in ({"venderId": "457"}, {"shopId": "321"}, {"shopName": "合成店铺乙"}):
            for obj in (score(**change), {"data": [score(), score(**change)]}):
                with self.subTest(change=change, mixed="data" in obj), self.assertRaises(ValueError):
                    web._scores(obj, SHOP)

    def test_queue_is_whitelisted_preserves_zero_and_conflict(self):
        result = web._queue({"data": [{"name":"待打印订单", "value":0},
                                      {"name":"待打印订单", "value":"0"},
                                      {"name":"待审核促销", "value":"7"},
                                      {"name":"待审核促销", "value":"8"},
                                      {"name":"待审核促销", "value":"7"},
                                      {"name":"待收货售后", "value":None},
                                      {"name":"待审核售后", "value":False},
                                      {"name":"未知对象", "value":55}]})
        self.assertEqual(result["待打印订单"], 0)
        self.assertIsNone(result["待审核促销"])
        self.assertIsNone(result.get("待收货售后"))
        self.assertIsNone(result.get("待审核售后"))
        self.assertNotIn("未知对象", result)

    def test_zero_pending_is_not_a_gap(self):
        self.assertIsNone(web._window('{"startDate":"2026-12-13","startDate":"2026-12-14","endDate":"2026-12-14"}'))
        self.assertIsNone(web._scores({"body":{"errors":["failed"],"data":[score()]}},SHOP))
        self.assertIn("待打印订单",web._queue({"name":"待打印订单","value":None}))
        out = web._summarize(overview())
        self.assertEqual(out["status"], "checked")
        self.assertFalse(out["conflicts"])
        self.assertIn("afterServiceScore", out["checkedKeys"])

    def test_unknown_counts_or_only_rank_rate_do_not_prove_health(self):
        no_score = overview()
        for side in no_score.values():
            side["scores"] = {"scoreRankRate":"0"}
        missing = overview()
        missing["analytics"] = {}
        for input_data in (no_score, missing, overview(count=None), overview(left=None, right="0")):
            with self.subTest(data=input_data):
                out = web._summarize(input_data)
                self.assertEqual(out["status"], "partial")
                self.assertTrue(out["gaps"])

    def test_cross_page_disagreement_requires_review(self):
        out = web._summarize(overview(left="0", right="4.50"))
        self.assertEqual(out["status"], "partial")
        self.assertIn("afterServiceScore", out["conflicts"])
        self.assertTrue(out["gaps"])

    def test_window_requires_reliable_single_calendar_day(self):
        for field in ("Date", "Day", "Time"):
            body = {"compareDate":"2026-11-29", "start"+field: DAY, "end"+field: DAY}
            self.assertEqual(web._window(json.dumps(body)), DAY)
        for body in (None, "", "not json", "[]", "null", '{"startDate": "2026-11-30"}',
                     '{"startDay": "2026-11-30", "endTime": "2026-11-30"}',
                     '{"startDate": "2026-02-30", "endDate": "2026-02-30"}',
                     '{"other": ["2026-11-30", "2026-11-30"]}',
                     '{"startDay":"2026-11-29","endDay":"2026-11-30"}'):
            with self.subTest(body=body):
                self.assertIsNone(web._window(body))

    def test_summary_is_single_record_and_only_public_metrics(self):
        m = metrics()
        m["private"] = "synthetic-note"
        out = web._summary({"list": [m]})
        self.assertEqual(out["visitors"], "0")
        self.assertIsNone(out["conversion"])
        self.assertIsNone(out["buyers"])
        self.assertEqual(out["sales"], "32.00")
        self.assertNotIn("private", out)
        self.assertIsNone(web._summary({"list": [m, m]}))
        self.assertIsNone(web._summary({web.METRICS["orders"]:2}))
        self.assertEqual(web._summary(metrics("0.00", 0))["orders"], "0")
        self.assertIsNone(web._summary(metrics("0.00", -1)))
        self.assertIsNone(web._summary(metrics("0.00", "1.5")))
        self.assertIsNone(web._summary({"header":{"errors":["synthetic"]}, "body":m}))
        self.assertIsNone(web._summary({"header":{"code":200}, "body":{"success":False, "data":m}}))

    def test_same_page_owner_or_score_change_stops_capture(self):
        identity = response("getShopStars", score())
        for event in (response("summary", dict(metrics(), shopId="555")),
                      response("getShopStars", score(logisticsLvyueScore=2)),
                      response("getShopStars", score(venderId="998"))):
            with self.subTest(url=event.url), self.assertRaises(ValueError):
                capture(identity, event)

    def test_home_queue_conflicts_and_promotion_modules_are_not_combined(self):
        home = "shop.jd.com"
        first = {"name":"待审核促销","value":2}
        first_cost = {"indicators":[{"name":"花费","value":"10.00"},
                                    {"name":"投产比","value":"2.4"}]}
        second_cost = {"indicators":[{"name":"花费","value":"0.00"},
                                     {"name":"未知指标","value":12}]}
        out = capture(response("VaneStarsFacade", score(), host=home),
                      response("findHomeDisplay", {"data":[first]}, host=home),
                      response("findHomeDisplay", {"data":[dict(first, value=1)]}, host=home),
                      response("findPromoteData", {"data":[first_cost, second_cost]}, host=home),
                      page_url=web.HOME)
        self.assertIsNone(out["pending"]["待审核促销"])
        self.assertEqual(out["promotionIndicators"], [{"花费":"10.00","投产比":"2.4"}, {"花费":"0.00"}])
        self.assertEqual(web._summarize(dict(overview(), dashboard=out))["status"], "partial")

    def test_snapshot_requires_matching_identity_and_allows_matching_repeats(self):
        identity = response("getShopStars", {"data":score()})
        trend = response("summary", {"body":{"data":metrics()}})
        out = capture(identity, trend, trend)
        self.assertEqual(out["snapshot"]["day"], DAY)
        self.assertEqual(out["snapshot"]["indicators"]["orders"], "2")
        self.assertFalse(out.get("snapshotConflict"))
        self.assertNotIn(SHOP["shopName"], str(out))
        self.assertFalse(capture(trend))
        self.assertFalse(capture(identity, trend, title="完全不同主体"))
        self.assertFalse(capture(identity, trend, redirect="https://passport.jd.com/"))
        self.assertFalse(capture(identity, trend, redirect="https://jdsz.jd.com.example.com/"))

    def test_untrusted_or_unsuccessful_response_cannot_supply_snapshot(self):
        identity = response("getShopStars", {"data":score()})
        out = capture(identity, response("summary", metrics(), host="szgateway.jd.com.example.com"),
                      response("summary", metrics(), status=403),
                      response("summary", {"success":False, "data":metrics()}),
                      response("summary", {"code":500, "data":metrics()}),
                      response("summary", metrics(), body={"startDate":"2026-11-29","endDate":DAY}))
        self.assertTrue(out["scores"])
        self.assertNotIn("snapshot", out)

    def test_conflicting_snapshots_stay_unknown_even_after_repeating_first(self):
        first = response("summary", metrics())
        other = response("summary", metrics("42.00", 3))
        analytics = capture(response("getShopStars", score()), first, other, first)
        self.assertTrue(analytics["snapshotConflict"])
        self.assertNotIn("snapshot", analytics)
        out = web._summarize(dict(overview(), analytics=analytics))
        self.assertEqual(out["status"], "partial")
        self.assertTrue(out["gaps"])

    def test_unverified_client_is_rejected_before_runtime(self):
        with patch.object(web, "_collect", side_effect=AssertionError("unexpected browser call")):
            with self.assertRaises(ValueError):
                web.run("website", {}, SimpleNamespace(checked=False))
