"""A lost upload response is not resolved by a partial media inventory."""
from pathlib import Path
import sys
from unittest import TestCase, main
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT if (ROOT/'heideng_merchant').exists() else ROOT/'scripts'))
if (ROOT/'heideng_merchant').exists():
    from heideng_merchant.media_upload import named_images
else:
    from pop_refresh.media_upload import named_images

ROW=dict(imgId=1, imgUrl="jfs/one.jpg", imgName="one.jpg", categoryId=2)
INTENT=dict(zoneId="Z",categoryId=2)

def find(*pages):
    client=Mock()
    client.get.side_effect=list(pages)
    return named_images(client,INTENT,"one.jpg")

class MediaPages(TestCase):
    def test_short_page_with_next(self):
        first=dict(data=[ROW],hasMore=True)
        second=dict(data=[dict(ROW,imgId=2,imgUrl="jfs/two.jpg")],hasMore=False)
        self.assertEqual(len(find(first,second)),2)

    def test_incomplete_or_failed_lookup(self):
        for extra in [dict(partial=True),dict(success=False),dict(errorList=[dict(code=1)]),
                      dict(complete=False),dict(paginationData=dict(partial=True)),
                      dict(paginationData=dict(totalItems=1,currentPage=2)),
                      dict(paginationData=dict(totalItems=1,hasNextPage=True)),
                      dict(paginationData=dict(totalItems=0))]:
            with self.subTest(metadata=extra):
                self.assertIsNone(find(dict(data=[ROW],**extra)))
        for second in [dict(data=[]),dict(data=[ROW]),dict(data=[dict(ROW,imgId=2)],paginationData=dict(totalItems=3))]:
            self.assertIsNone(find(dict(data=[ROW],paginationData=dict(totalItems=2)),second))
        self.assertIsNone(find(dict(data=[ROW],totalPages=2),
                               dict(data=[dict(ROW,imgId=22,imgUrl="jfs/other")],totalPages=3)))

    def test_duplicate_rows_or_conflicting_media_id(self):
        for second in (ROW,dict(ROW,imgId=2),dict(ROW,imgId=None)):
            self.assertIsNone(find(dict(data=[ROW,second])))
        self.assertEqual(find(dict(data=[ROW])),{"jfs/one.jpg":ROW})

    def test_detail_url_map_writes_absolute_imgzone_urls_and_flags_relative_readback(self):
        import importlib.util
        scripts_dir = ROOT / ("mature/refresh/scripts" if (ROOT / "mature/refresh/scripts").is_dir() else "scripts")
        saved_path = list(sys.path)
        saved_mods = {k: sys.modules.pop(k, None) for k in ("_common", "no_window", "detail_patch_update", "patch_detail", "verify")}
        sys.path.insert(0, str(scripts_dir))
        try:
            def _load(name):
                spec = importlib.util.spec_from_file_location(name, scripts_dir / f"{name}.py")
                mod = importlib.util.module_from_spec(spec)
                sys.modules[name] = mod
                spec.loader.exec_module(mod)
                return mod
            _load("_common")
            _load("detail_patch_update")
            patch_detail = _load("patch_detail")
            verify_mod = _load("verify")

            live = {
                "productInfo": {
                    "productId": 7001,
                    "productDetailDesc": {
                        "desc": '<p><img src="https://img30.360buyimg.com/imgzone/jfs/t1/old1.jpg"/></p>',
                        "mobileDesc": '<p><img src="https://img30.360buyimg.com/imgzone/jfs/t1/old1.jpg"/></p>',
                    },
                }
            }
            product = {"detailImages": [{"key": "d1", "currentUrl": "jfs/t1/old1.jpg"}]}
            uploads = {"d1": {"status": "succeeded", "imgUrl": "jfs/t1/new1.jpg"}}

            url_map, missing = patch_detail.detail_url_map(product, uploads, live=live)
            self.assertEqual(missing, [])
            self.assertEqual(url_map, {"jfs/t1/old1.jpg": "https://img30.360buyimg.com/imgzone/jfs/t1/new1.jpg"})

            # Without live host, falls back to canonical imgzone absolute URL (never bare jfs/ key)
            fallback_map, _ = patch_detail.detail_url_map(product, uploads)
            self.assertEqual(fallback_map, {"jfs/t1/old1.jpg": "https://img10.360buyimg.com/imgzone/jfs/t1/new1.jpg"})

            # verify.evaluate_detail rejects a bare relative jfs/ src in after HTML
            bad_after = {
                "productInfo": {
                    "productId": 7001,
                    "productDetailDesc": {
                        "desc": '<p><img src="jfs/t1/new1.jpg"/></p>',
                        "mobileDesc": '<p><img src="jfs/t1/new1.jpg"/></p>',
                    },
                }
            }
            res = verify_mod.evaluate_detail(live, bad_after, product["detailImages"], uploads)
            self.assertFalse(res["ok"])
            self.assertTrue(any("non-absolute" in p for p in res["problems"]), res["problems"])
            self.assertTrue(patch_detail.non_absolute_detail_srcs(bad_after, url_map))

            # Untouched legacy protocol-relative img does not trigger false failure when replaced target is absolute
            good_after = {
                "productInfo": {
                    "productId": 7001,
                    "productDetailDesc": {
                        "desc": '<p><img src="https://img30.360buyimg.com/imgzone/jfs/t1/new1.jpg"/><img src="//img10.360buyimg.com/img/jfs/t1/keep.jpg"/></p>',
                        "mobileDesc": '<p><img src="https://img30.360buyimg.com/imgzone/jfs/t1/new1.jpg"/></p>',
                    },
                }
            }
            self.assertEqual(patch_detail.non_absolute_detail_srcs(good_after, url_map), [])
        finally:
            sys.path[:] = saved_path
            for k, v in saved_mods.items():
                sys.modules.pop(k, None)
                if v is not None:
                    sys.modules[k] = v


if __name__=="__main__":
    main()
