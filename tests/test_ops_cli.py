"""Exercise the regular merchant entry with isolated, synthetic local files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MerchantOps(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.shop = dict(shopId="101", venderId="202")

    def save(self, name, obj):
        p = self.root/name
        p.write_text(obj if isinstance(obj,str) else json.dumps(obj),encoding="utf-8")
        return str(p)

    def check(self, action, data, *extra, code=0, sheet=False):
        executable = ROOT/"scripts/merchant.py"
        ids = [] if sheet else ["--shop-id","101","--vender-id","202"]
        state = str(self.root/"state")
        child = subprocess.run([sys.executable, "-I", "-B", str(executable), "--state", state,
                                "ops", action, "--input", self.save("input",data), *ids, *extra],
                               capture_output=True,encoding="utf-8",timeout=30,
                               env={**os.environ,"HEIDENG_MERCHANT_HOME":state})
        self.assertEqual(child.returncode,code,child.stdout+child.stderr)
        result = json.loads(child.stdout)
        if not code or code == 1:
            self.assertTrue(result["readOnly"])
            self.assertFalse(result["writeAllowed"])
        else:
            self.assertEqual(result["status"], "blocked")
        self.assertFalse((self.root/"state"/"work").exists())
        return result

    def test_listing_and_prior_receipt(self):
        row=dict(itemNo="A",skuId="0001",spec={"尺码":"S"},title="样例",categoryId="101",
                 price="10.00",stock=0,images=["a.jpg"],history="clear",writeStatus="none")
        other=dict(row,skuId="0002",spec={"尺码":"M"})
        good=self.check("listing-check",dict(self.shop,rows=[row,other]))
        self.assertEqual(good["groupCount"],1)
        held=self.check("listing-check",dict(self.shop,rows=[row,dict(other,applyId="A1")]),code=2)
        self.assertEqual(held["blockedGroupCount"],1)
        self.check("listing-check",dict(self.shop,shopId="999",rows=[row]),code=2)

    def test_spend_source_and_missing_identity(self):
        window=["2026-11-01","2026-11-07"]
        data=dict(self.shop, spuId="303", period=window, units=10, effectivePrice="100",
                  unitCost="40",unitExtras="10",returnRate="5%",feeRate="10%")
        ad=dict(self.shop, spuId="303",domain="ads",period="current",window=window,
                source="synthetic",channel="POP",basis="期间实际消耗",metrics={"spend":100})
        report=self.save("report",dict(periods=dict(current=window),rows=[ad]))
        checked=self.check("profit",data,"--commerce",report)
        self.assertEqual(checked["estimatedContribution"],"280.00")
        self.assertTrue(checked["evidenceGaps"])
        self.check("profit",dict(data,adPeriod=["2026-10-01","2026-10-07"]),"--commerce",report,code=2)
        self.check("profit",dict(data,spuId="904"),"--commerce",report,code=2)
        self.check("profit",dict(data,adSpend="50"),"--commerce",report,code=2)
        for meta in (dict(currency="USD"),dict(moneyUnit="分")):
            self.save("report",dict(periods=dict(current=window),rows=[dict(ad, **meta)]))
            self.check("profit",data,"--commerce",report,code=2)

    def test_both_stock_projection_sources(self):
        key=dict(self.shop, productId="303",skuId="404",asOf="2026-11-01T08:00:00+08:00")
        data=dict(key, style="常规款", periodDays=14,turnoverDays=7,shippingDays=2,
                  warehouses=[dict(warehouseId="5",outbound=28,inTransit=4)])
        for source in ("jdo-cli","bpcli"):
            snapshot=dict(key, source=source, readOnly=True,complete=True,status="checked",
                          warehouses=[dict(warehouseId="5",onHand=3)])
            out=self.check("replenish",data,"--stock",self.save("snap",snapshot),"--pack","5")
            self.assertEqual((out["totalUnits"],out["purchaseUnits"]),(11,15))
            self.check("replenish",data,"--stock",self.save("snap",dict(snapshot,complete=False)),code=2)

    def test_erp_and_product_reviews(self):
        queue=self.check("reviews",dict(self.shop,rows=[dict(reviewId="R1",skuId="404",
                         rating="差评",replied=False,appeal="审核中",content="do-not-copy")]))
        self.assertNotIn("do-not-copy",json.dumps(queue))
        self.assertEqual(queue["items"][0]["appealAction"],"track-original")
        self.check("erp",dict(self.shop,rows=[dict(skuId="403",erpCode="001")]))
        self.check("erp",'{"shopId":"101","shopId":"101","venderId":"202"}',code=2)

    def test_file_formats(self):
        self.check("products","店铺名称,SPU,货号,商品名称,添加人,商品成本,退货率,京东价,到手价\n甲,300,M,样例,测试,10,5%,25,22\n",sheet=True,code=1)
        self.check("erp-sheet","组合商品编码,组合商品名称,组合成本价,组合重量\n001,样例,3.50,2\n",sheet=True,code=1)
        self.check("allocation","店铺名称,发生日期,利润表项目编码,金额,摘要\n甲,2026/1/2,002,1.20,样例\n",sheet=True)


if __name__ == "__main__":
    unittest.main()
