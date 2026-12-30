"""Synthetic POP reads only. Never consult the user's profile or the network."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str((ROOT/'mature/listing' if (ROOT/'mature').exists() else ROOT)/'scripts'))
import listing_eligibility as le

SHOP = dict(shopId="81", venderId="181", profile="fixture")
def cat(cid, parent, level, leaf=True, enabled=True, **extra):
    return dict(categoryId=cid, parentCategoryId=parent, categoryName="类目"+str(cid), categoryLevel=level,
                leafFlag=leaf, selectableFlag=enabled, **extra)

def response(rows, **kw):
    return dict(success=True, data=rows, **kw)


class ExactEligibility(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def get(self, skill, path, p):
        self.assertEqual(skill, le.SKILL)
        self.calls.append((path, p))
        if path == le.CATEGORIES:
            if p["sceneType"] == 3:
                return response([cat(11,0,1,False,subCategories=[
                    cat(22,11,2,False,subCategories=[cat(33,0,3,False,subCategories=[
                        cat(44,0,4,subCategories=None)])])])])
            self.assertEqual(p["sceneType"], 1)
            return response([cat(cid,33,4,enabled=cid!=45) for cid in p["categoryIdList"] if cid!=99])
        self.assertEqual(path, le.BRANDS)
        self.assertEqual(p["categoryId"],33)
        rows=[dict(brandId=77,brandName="演示",authStatus=2)] if p["queryType"] == 1 else []
        return response(rows,paginationData=dict(totalItems=len(rows),currentPage=1))

    def test_supplement_leaf_missing_in_root(self):
        r=le.evaluate(self.get,SHOP,category_id=46,brand_id=77)
        self.assertEqual(r["status"],"category-brand-verified")
        self.assertEqual(self.calls[0][1],dict(sceneType=1,categoryIdList=[46]))
        self.assertEqual(len(self.calls),2)

    def test_nested_official_subcategories(self):
        r=le.evaluate(self.get,SHOP,terms=["类目44"],brand_id=77)
        self.assertEqual(r["status"],"category-brand-verified")
        self.assertEqual([s["categoryId"] for s in r["category"]["selected"]["path"]],[11,22,33,44])
        self.assertEqual(len(self.calls),2)

    def test_absent_not_denied(self):
        r=le.evaluate(self.get,SHOP,category_id=99,brand_id=77)
        self.assertEqual((r["status"],r["handoff"]["kind"]),("category-unverified","lookup-retry"))
        self.assertEqual(len(self.calls),1)

    def test_nonleaf_is_not_a_denial(self):
        def query(*args):
            self.assertEqual(args[1],le.CATEGORIES)
            return response([cat(33,22,3,False,False)])
        result=le.evaluate(query,SHOP,category_id=33,brand_id=77)
        self.assertEqual(result["status"],"category-not-leaf")
        self.assertEqual(result["handoff"]["kind"],"select-category")

    def test_bad_brand_paging(self):
        for meta in [dict(partial=True),dict(totalPages=2),dict(complete=False)]:
            def read(*args):
                result=self.get(*args)
                if args[1]==le.BRANDS:
                    result["paginationData"].update(meta)
                return result
            self.assertEqual(le.evaluate(read,SHOP,category_id=44,brand_id=77)["status"],"brand-unverified")

    def test_scope_and_duplicates(self):
        items=[dict(categoryId=44,brandId=77,applicationId="a"),
               dict(categoryId=46,brandId=77),dict(categoryId=44,brandId=77,applicationId="b"),
               dict(categoryId=45,brandId=77),dict(categoryId=99,brandId=77)]
        r=le.evaluate_batch(self.get,SHOP,dict(shopId="81",venderId="181",rows=items))
        self.assertEqual(r["status"],"batch-needs-evidence")
        self.assertEqual([x["status"] for x in r["results"]],
                         ["category-brand-verified"]*3+["category-not-selectable","category-unverified"])
        self.assertEqual(r["results"][2]["handoff"]["applicationId"],"b")
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.calls[0][1]["categoryIdList"],[44,46,45,99])
        self.assertEqual(r["platformWrites"],0)

    def test_bad_inputs_stop_before_requests(self):
        for rows in ([],[dict(categoryId=1,shopId="999")],[dict(categoryId=True)], [dict(categoryId=1,brandId="abc")]):
            with self.assertRaises(ValueError):
                le.evaluate_batch(self.get,SHOP,dict(shopId="81",venderId="181",rows=rows))
        self.assertFalse(self.calls)

    def test_conflicting_tree_or_partial_brand(self):
        for reply in [response([cat(44,33,4)],hasNext=True),
                      response([cat(44,33,4)],paginationData=dict(totalItems=1,pageNum=2)),
                      response([cat(44,33,4),cat(44,34,4)]),
                      response([cat(33,22,3,False,subCategories=[cat(44,32,4)])])]:
            self.assertEqual(le.evaluate(lambda *a:reply,SHOP,category_id=44)["status"],"category-unverified")
        def partial(skill,path,p):
            ans=self.get(skill,path,p)
            if path==le.BRANDS:
                ans["hasMore"]=True
            return ans
        self.assertEqual(le.evaluate(partial,SHOP,category_id=44,brand_id=77)["status"],"brand-unverified")


    def test_verified_empty_brand_page_not_a_transport_failure(self):
        base=dict(success=True,paginationData=dict(totalItems=0,totalPages=0,currentPage=1))
        def rows(data):
            return le._brand_rows(le._Reads(lambda *_:data),33,1)
        self.assertEqual(rows(base),[])
        for data in [dict(success=True),dict(base,partial=True),dict(base,data={}),
                     dict(base,paginationData=dict(totalItems=2,currentPage=1)),
                     dict(base,paginationData=dict(totalItems=0,currentPage=2)),
                     dict(base,paginationData=dict(totalItems=0,totalPages=2,currentPage=1)),
                     dict(base,hasMore=True),dict(base,complete=False)]:
            with self.subTest(data=data),self.assertRaises(le.EvidenceError):
                rows(data)

    def test_parent_exact_scoped_child_and_sale_template(self):
        def query(skill,path,p):
            self.calls.append((path,p))
            if path==le.CATEGORIES:
                parent=cat(33,22,3,False)
                if p["sceneType"]==2:
                    parent["subCategories"]=[cat(41,33,4),cat(42,33,4)]
                    parent["subCategories"][0]["categoryName"]="果篮/果盘"
                return response([parent])
            if path==le.SCHEMAS:
                self.assertEqual(p["lastCategoryId"],41)
                return response([dict(lastCategoryId=41,componentList=[
                  dict(componentCode="WareBrand",inputType="number"),
                  dict(componentCode="SKUS",childrenComponents=[
                    dict(componentCode="sale-prop-7",extra=dict(isStructure=False))])])])
            self.assertEqual(path,le.BRANDS)
            self.assertEqual(p['categoryId'],33)
            if p["queryType"]==1:
                return dict(success=True,paginationData=dict(totalItems=0,totalPages=0,currentPage=1))
            return response([dict(brandId=-1,brandName="无品牌")],
                            paginationData=dict(totalItems=1,currentPage=1))
        result=le.evaluate(query,SHOP,category_id=33,terms=["果篮"],brand_id=-1)
        self.assertEqual(result["category"]["selected"]["categoryId"],41)
        self.assertEqual(result["status"],"brandless-option-unverified")
        self.assertTrue(result["brand"]["selectable"])
        self.assertFalse(result["brand"]["authorized"])
        self.assertEqual(result["brand"]["saleAttributes"],"non-structured")
        self.assertEqual(result["platformWrites"],0)
        self.assertEqual(len(self.calls),5)

    def test_no_ambiguous_or_foreign_parent_inference(self):
        for foreign in (False,True):
            def get(skill,path,p):
                self.assertEqual(path,le.CATEGORIES)
                if p["sceneType"]==1:
                    return response([cat(33,22,3,False)])
                children=[dict(cat(41,33,4),categoryName="同名"),dict(cat(42,99 if foreign else 33,4),categoryName="同名")]
                return response(children)
            result=le.evaluate(get,SHOP,category_id=33,terms=["同名"])
            self.assertIsNone(result["category"]["selected"])
            self.assertEqual(result["status"],"category-unverified" if foreign else "category-candidates")

    def test_unbranded_item_prepended_to_selectable_catalog(self):
        special=dict(brandId=-1,brandName="无品牌")
        choices=[special]+[dict(brandId=i,brandName="合成商标") for i in range(1,21)]
        def lookup(items,kind=2):
            reply=response(items,paginationData=dict(totalItems=20,currentPage=1,pageSize=20,totalPages=1))
            return le._brand_rows(le._Reads(lambda *_:reply),33,kind,wanted_id=-1,probe_only=True)
        self.assertEqual(lookup(choices)[0]["brandId"],-1)
        for items in ([choices[1]]+choices[1:], [dict(special,brandName="其他")]+choices[1:],
                      [special,special]+choices[2:]):
            with self.assertRaises(le.EvidenceError):
                lookup(items)
        with self.assertRaises(le.EvidenceError):
            lookup(choices,1)

    def test_no_sale_lookup_without_structured_fields(self):
        from listing_eligibility_entry import sale_templates
        def deny(*args):
            raise AssertionError("must not fetch")
        schema={"componentList":[{"componentCode":"SKUS","childrenComponents":[
            {"componentCode":"sale-prop-7","extra":{"isStructure":False}}]}]}
        self.assertIsNone(sale_templates(deny,schema,41))
        schema["componentList"][0]["childrenComponents"][0]["extra"]["isStructure"]=True
        seen=[]
        self.assertEqual(sale_templates(lambda *p:seen.append(p) or {"data":["ok"]},schema,41),["ok"])
        self.assertEqual(len(seen),1)

    def test_brand_name_filter_still_applies_when_brand_id_is_also_provided(self):
        seen_brand_queries = []

        def query(skill, path, p):
            if path == le.CATEGORIES:
                return response([cat(44, 33, 4)])
            self.assertEqual(path, le.BRANDS)
            seen_brand_queries.append(dict(p))
            if p["queryType"] == 1:
                return dict(success=True, paginationData=dict(totalItems=0, totalPages=0, currentPage=1))
            if "brandName" not in p:
                raise AssertionError("queryType=2 must pass brandName filter when brandName is supplied alongside brandId")
            self.assertEqual(p["brandName"], "合成装饰品牌")
            return response(
                [dict(brandId=766, brandName="合成装饰品牌", brandZhName="合成装饰品牌")],
                paginationData=dict(totalItems=1, totalPages=1, currentPage=1, pageSize=20),
            )

        result = le.evaluate(query, SHOP, category_id=44, brand_id=766, brand_name="合成装饰品牌")
        self.assertEqual(result["status"], "brand-authorization-required")
        self.assertEqual(result["brand"]["selected"]["brandId"], 766)
        self.assertTrue(any(q["queryType"] == 2 and q.get("brandName") == "合成装饰品牌" for q in seen_brand_queries))

    def test_authorized_brand_id_conflict_detected_even_when_brand_name_differs(self):
        def query(skill, path, p):
            if path == le.CATEGORIES:
                return response([cat(44, 33, 4)])
            self.assertEqual(path, le.BRANDS)
            if p["queryType"] == 1:
                if p.get("brandName") == "口述简称":
                    return dict(success=True, paginationData=dict(totalItems=0, totalPages=0, currentPage=1))
                return response(
                    [dict(brandId=77, brandName="OfficialBrand", authStatus=2)],
                    paginationData=dict(totalItems=1, totalPages=1, currentPage=1, pageSize=20),
                )
            raise AssertionError("should not fall through to queryType=2 when authorized brandId already exists")

        result = le.evaluate(query, SHOP, category_id=44, brand_id=77, brand_name="口述简称")
        self.assertEqual(result["status"], "brand-candidates")
        self.assertEqual(result["brand"]["candidates"][0]["brandId"], 77)

if __name__=="__main__":
    unittest.main()
