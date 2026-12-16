import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from heideng_merchant.shop_reports import rollup, run


TZ = timezone(timedelta(hours=8))
NOW = datetime.now(TZ).date()
DAY = NOW - timedelta(days=2)
START = int(datetime.combine(DAY, datetime.min.time(), TZ).timestamp() * 1000)
SCOPE = dict(venderId="202", shopId="101", shopName="合成甲店", date=DAY.isoformat())
STOCK = dict(SCOPE, skuIds=["1001", "1002"], date=NOW.isoformat())


class Fake:
    def __init__(self, *responses):
        self.calls, self.responses = [], list(responses)

    def get(self, skill, path, params):
        self.calls.append((skill, path, params))
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def batch(*rows):
    return dict(success=True, data=list(rows))


def page(*rows, index=1, total=None):
    return dict(batch(*rows), paginationData=dict(currentPage=index, pageSize=50,
                                                  totalItems=len(rows) if total is None else total))


def order(n=0, **changes):
    return dict(dict(venderId=202, orderId=123456789000+n, orderStatus="FINISHED",
                     createdTime=START, skuItemInfoList=[dict(num=2, skuId=1001)],
                     paymentInfo=dict(actualPayAmount="8.10", freightFee=0),
                     transportInfo=dict(waybillCode="WAYBILL_PRIVATE"),
                     buyerRemark="PRIVATE"), **changes)


def account(n=1, **changes):
    return dict(dict(shopName=SCOPE["shopName"], yn=1, waiter=f"PRIVATE_{n}"), **changes)


def kpi(n=1, **changes):
    return dict(dict(waiter=f"PRIVATE_{n}", consultCount=4, replyCount=3,
                     unReplyCount=1, onlineTotalTime=2.5, avgWaitTime=3.0), **changes)


def inventory(sku=1001, **changes):
    return dict(dict(warehouseId=40, skuId=sku, stockNum=9), **changes)


class Reports(unittest.TestCase):
    def test_multi_shop_desk_uses_verified_aliases_and_daily_partial(self):
        from heideng_merchant import desk
        from heideng_merchant.desk_client import shop_key
        def client(_state, req):
            result = Fake(page(order()) if req["shopId"] == "101" else page(),
                          page(account()), batch(kpi()))
            return SimpleNamespace(get=result.get, verify=lambda: shop_key(req),
                                   shop_name=req["shopName"], calls=5)
        with patch.object(desk, "ReadClient", client):
            data = {"steps": ["daily"], "shops": [SCOPE, dict(SCOPE, shopId="102")]}
            report = desk.execute("workflow", data, None)
        self.assertEqual(report["crossStore"]["orders"]["total"], 1)
        self.assertEqual(report["crossStore"]["orders"]["emptyStores"], 1)
        self.assertEqual(report["crossStore"]["service"]["consultCount"], 8)
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_time_cutoff_and_store_boundaries(self):
        value = run("orders", dict(SCOPE, date=NOW.isoformat()),
                    Fake(page(order(createdTime=START + 2*86400000))))
        self.assertFalse(value["complete"])
        one = dict(shop=value["scopeFingerprint"], identityChecked=True, results={"orders":value})
        self.assertFalse(rollup([one], ["orders"])["complete"])
        with self.assertRaises(ValueError):
            rollup([dict(one, shop="other")], ["orders"])
        with self.assertRaises(ValueError):
            run("stock", dict(STOCK, date=SCOPE["date"]), Fake())

    def test_blocked_and_incomplete_data(self):
        for payload in (dict(page(order()), paginationData={"totalItems":1, "hasNextPage":True}),
                        dict(page(order()), paginationData={"totalItems":1, "totalPages":2}),
                        page(order(skuItemInfoList=[dict(num=2, skuId=1001), dict(num=3, skuId=1001)])),
                        page(order(orderStatus="PRIVATE")), page(order(orderId=None)),
                        page(order(transportInfo={}))):
            result = run("orders", SCOPE, Fake(payload))
            self.assertFalse(result["complete"])
            self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertFalse(run("stock", STOCK, Fake(batch(inventory(), inventory(), inventory(1002))))["complete"])

    def test_rollup_keeps_unknown_and_empty_distinct(self):
        def store(n, rows, staff):
            daily = run("daily", dict(SCOPE, shopId=str(n)), Fake(rows, page(account()), staff))
            return dict(shop=daily["scopeFingerprint"], identityChecked=True, results={"daily":daily})
        good = store(101, page(order()), batch(kpi()))
        zero = store(102, page(), batch(kpi(consultCount=6, replyCount=6, unReplyCount=0)))
        unknown = store(103, page(order(paymentInfo={})), ValueError("PRIVATE"))
        blocked = dict(identityChecked=False, status="blocked")
        result = rollup([good, zero, unknown, blocked], ["daily"])
        self.assertEqual(result["requestedStores"], 4)
        data = result["orders"]
        self.assertEqual((data["knownStores"], data["emptyStores"], data["total"]), (3, 1, 2))
        self.assertEqual((data["paidStores"], data["actualPayAmount"]), (2, "8.10"))
        self.assertEqual(result["service"]["knownStores"], 2)
        self.assertEqual(result["service"]["responseRate"], "0.9000")
        self.assertFalse(result["complete"])
        self.assertEqual(rollup([zero], ["orders", "daily"])["orders"]["total"], 0)
        self.assertIsNone(rollup([blocked], ["orders"])["orders"]["total"])
        self.assertTrue(rollup([good], ["daily"])["complete"])
        self.assertEqual(rollup([good], ["quality"]), {})
        with self.assertRaises(ValueError):
            rollup([good, good], ["daily"])
        zero["results"]["daily"]["date"] = "2000-01-01"
        with self.assertRaises(ValueError):
            rollup([zero, good], ["daily"])

    def test_batches_and_missing_timestamps(self):
        team = [account(i) for i in range(22)]
        response = Fake(page(*team), *(batch(*(kpi(i) for i in range(j,min(22,j+7)))) for j in range(0,22,7)))
        report = run("service", SCOPE, response)
        self.assertTrue(report["complete"])
        self.assertEqual([len(call[2]["waiterList"]) for call in response.calls[1:]], [7, 7, 7, 1])
        quiet = dict(consultCount=0, replyCount=0, unReplyCount=0, avgWaitTime=None)
        report = run("service", SCOPE, Fake(page(account()), batch(kpi(**quiet))))
        self.assertTrue(report["complete"])
        self.assertIsNone(report["service"]["responseRate"])
        self.assertFalse(run("orders", SCOPE, Fake(page(order(createdTime=None))))["complete"])

    def test_day_and_mask(self):
        client = Fake(page(order(), order(1, orderStatus="TRADE_CANCELED", paymentInfo={}),
                           order(2, createdTime=START+86399999, paymentInfo={"actualPayAmount":0.2,
                                                                           "freightFee":"0.10"})))
        result = run("orders", SCOPE, client)
        self.assertTrue(result["complete"])
        self.assertFalse(result["writeAllowed"])
        data = result["orders"]
        self.assertEqual((data["total"], data["active"], data["cancelled"]), (3, 2, 1))
        self.assertEqual((data["actualPayAmount"], data["freightFee"]), ("8.30", "0.10"))
        self.assertEqual((data["waybillCount"], data["units"]), (1, 4))
        self.assertEqual(len(data["skuSummary"]), 1)
        for sensitive in ("PRIVATE", "123456789000", SCOPE["shopName"]):
            self.assertNotIn(sensitive, json.dumps(result, ensure_ascii=False))
        skill, path, args = client.calls[0]
        self.assertEqual((skill, path), ("jdo-order-manage", "/rest/sp-order/v0/orders"))
        self.assertEqual((args["startTime"], args["endTime"]), (START, START+86399999))
        self.assertNotIn("buyerPin", args["scopeSet"])

    def test_bad_dates_rejected_before_io(self):
        client = Fake()
        for day in ("2026-02-30", "20261201", "PRIVATE", (NOW+timedelta(days=1)).isoformat(), None):
            with self.assertRaises(ValueError) as err:
                run("orders", dict(SCOPE, date=day), client)
            self.assertNotIn("PRIVATE", str(err.exception))
        self.assertFalse(client.calls)

    def test_bad_page_or_scope_does_not_report_totals(self):
        first = page(*(order(n) for n in range(50)), total=51)
        for bad in (page(order(), order()), page(order(venderId=203)), page(order(shopId="999")),
                    page(order(createdTime=START-1)), page(order(createdTime=START+86400000)),
                    page(order(), total=2), page(order(), index=2), batch(order()),
                    dict(page(order()), success=False), dict(page(order()), errorList=["PRIVATE"]),
                    page(order(skuItemInfoList=[dict(num=1, skuId=1001, venderId=203)]))):
            self.assertFalse(run("orders", SCOPE, Fake(bad))["complete"])
        for second in (page(order(50), index=2, total=52), page(order(0), index=2, total=51)):
            self.assertFalse(run("orders", SCOPE, Fake(first, second))["complete"])
        self.assertEqual(run("orders", SCOPE, Fake(first, page(order(50), index=2, total=51)))
                         ["orders"]["total"], 51)
        self.assertEqual(run("orders", SCOPE, Fake(page()))["status"], "empty")

    def test_missing_and_unallocable_amounts(self):
        rows = page(order(skuItemInfoList=[dict(num=1, skuId=1001), dict(num=1, skuId=1002)]))
        report = run("orders", SCOPE, Fake(rows))
        self.assertFalse(report["complete"])
        self.assertEqual(report["orders"]["actualPayAmount"], "8.10")
        for bad in [None, True, "NaN", "12.009", "-1"]:
            result = run("orders", SCOPE, Fake(page(order(paymentInfo=dict(actualPayAmount=bad, freightFee=0)))))
            self.assertFalse(result["complete"])
            self.assertIsNone(result.get("orders", {}).get("actualPayAmount"))

    def test_daily_keeps_successful_sections(self):
        orders = run("daily", SCOPE, Fake(page(order()), ValueError("PRIVATE")))
        self.assertFalse(orders["complete"])
        self.assertEqual(orders["orders"]["total"], 1)
        self.assertNotIn("PRIVATE", json.dumps(orders))
        service = run("daily", SCOPE, Fake(page(order(venderId=203)), page(account()), batch(kpi())))
        self.assertFalse(service["complete"])
        self.assertEqual(service["service"]["responseRate"], "0.7500")

    def test_weighted_service_and_exact_set(self):
        result = run("service", SCOPE, Fake(page(account(), account(2), account(3, yn=0)),
                     batch(kpi(), kpi(2, consultCount=6, replyCount=6, unReplyCount=0))))
        self.assertTrue(result["complete"])
        self.assertEqual(result["service"]["responseRate"], "0.9000")
        self.assertNotIn("PRIVATE", json.dumps(result))
        for bad in (batch(kpi(2)), batch(kpi(), kpi()), batch(kpi(replyCount=9)), batch(),
                    batch(kpi(avgWaitTime=None)), batch(kpi(onlineTotalTime=-1))):
            self.assertFalse(run("service", SCOPE, Fake(page(account()), bad))["complete"])
        client = Fake(page(account(shopName="另一店")))
        self.assertFalse(run("service", SCOPE, client)["complete"])
        self.assertEqual(len(client.calls), 1)

    def test_inventory_requires_complete_warehouse_scope(self):
        result = run("stock", STOCK, Fake(batch(inventory(), inventory(1002, stockNum=0),
                                                inventory(warehouseId=41))))
        self.assertEqual(result["stock"]["returnedSkus"], 2)
        self.assertTrue(result["stock"]["warehouseComplete"])
        for bad in [inventory(warehouseId=0), inventory(warehouseId=None), inventory(storeId=2),
                    inventory(stockNum=-1), inventory(1003), inventory(1002), inventory(venderId=1)]:
            self.assertFalse(run("stock", STOCK, Fake(batch(bad, inventory(1002))))["complete"])
        self.assertFalse(run("stock", STOCK, Fake(batch(inventory())))["complete"])
        for ids in [[], ["1001",1001], ["1001", "01001"], [False], "pass", [None]]:
            with self.assertRaises(ValueError):
                run("stock", dict(STOCK, skuIds=ids), Fake())


if __name__ == "__main__":
    unittest.main()
