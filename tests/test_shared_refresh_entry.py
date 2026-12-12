"""Synthetic contract for the real refresh CLI stages in both installed layouts."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


def upload_boundaries():
    from PIL import Image, PngImagePlugin
    import upload

    limit = 3 * 1024 * 1024
    pixels = Image.new("RGB", (24, 16), "teal")

    def png(padding):
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("fixture", "x" * padding)
        stream = BytesIO()
        pixels.save(stream, format="PNG", pnginfo=metadata)
        return stream.getvalue()

    overhead = len(png(0))
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "approved.png"
        for size in (limit - 1, limit, limit + 1):
            raw = png(size - overhead)
            assert len(raw) == size
            source.write_bytes(raw)
            digest, asset = upload.prepare_image(source)
            assert source.read_bytes() == raw and digest == sha256(raw).hexdigest()
            sent = asset.read_bytes()
            assert len(sent) < limit, (size, len(sent))
            if size < limit:
                assert sent == raw and asset.name == digest + ".png"
            else:
                assert asset.name == digest + ".upload.jpg"
                with Image.open(BytesIO(sent)) as image:
                    image.load()
                    assert image.format == "JPEG" and image.size == pixels.size

        # An encoded candidate at the exact boundary must also be retried.
        qualities = []
        save = Image.Image.save

        def encode(image, stream, fmt, quality):
            qualities.append(quality)
            if quality == 70:
                return save(image, stream, fmt, quality=quality)
            stream.write(b"x" * (limit + 1 if quality == 90 else limit))

        with patch.object(Image.Image, "save", encode):
            _, asset = upload.prepare_image(source)
        assert qualities == [90, 80, 70] and len(asset.read_bytes()) < limit
        assert source.read_bytes() == raw


def listing_statuses():
    import _common as common
    import list_products
    from refresh_runtime import refresh_selection

    rows = [
        {"productId": 41, "productStatus": 104, "productStatusNew": "103"},
        {"productId": 42, "productStatus": {"productStatus": 104, "productStatusNew": 103}},
        {"productId": 43, "productStatus": {"productStatus": "103"}},
        {"productId": 44, "productStatus": "104"},
        {"productId": 45, "productStatus": 103, "productStatusNew": "unknown"},
        {"productId": 46, "productStatus": {"productStatus": 103, "productStatusNew": False}},
        {"productId": 47},
    ]
    expected = {41: 103, 42: 103, 43: 103, 44: 104, 45: None, 46: None, 47: None}
    cli = Mock()
    cli.get.side_effect = lambda service, path, query: {
        "data": rows if query["page"] == 1 else [], "paginationData": {"totalItems": len(rows)}}
    assert refresh_selection.listed_products(cli, expected) == expected
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "job.json"
        common.save_json(path, {"profile": "fixture", "venderId": 1, "shopName": "fixture"})
        with patch.object(common, "connect", return_value=cli), patch.object(common, "verify_identity"):
            list_products.main(["list_products.py", temp, "--status", "103"])
        assert common.load_json(path)["productIds"] == [41, 42, 43]
    for call in cli.get.call_args_list:
        assert {"productStatus", "productStatusNew"} <= set(call.args[2]["scopeSet"].split(","))


def detail(blue, red):
    return {
        "productInfo": {"productId": 41, "productName": "Fixture product", "productStatus": 103,
                        "categoryDetail": {"lastCategoryId": 7}},
        "skuList": [{"skuId": sku, "saleAttrs": [{"dim": 1, "attrValues": group}],
                     "priceInfo": {"jdPrice": 10}} for sku, group in [(71, "blue"), (72, "red")]],
        "material": {"mainImages": [{"uuid": group, "imageInfoList": [{"orderSort": 1, "imgUrl": url}]}
                                    for group, url in [("blue", blue), ("red", red)]]},
    }


def repair_statuses():
    import _common as common
    import repair_one

    with tempfile.TemporaryDirectory() as temp:
        run = Path(temp)
        common.save_json(run / "job.json", {"profile": "fixture", "venderId": 1, "shopName": "fixture"})
        other = {"productId": 42, "listStatus": 104}
        common.save_json(run / "plan-batch.json", {"products": [other], "tasks": {}, "capped": []})
        for fields, expected in [
            ({"productStatus": 104, "productStatusNew": "103"}, 103),
            ({"productStatus": {"productStatusNew": "104"}}, 104),
            ({"productStatus": 103, "productStatusNew": "unknown"}, None),
        ]:
            common.save_json(run / "patch-results.json", {"41": {"stale": True}, "42": {"ok": True}})
            cli = Mock()
            cli.get.side_effect = [{"data": [{"productId": 42, "productStatus": 103}]},
                                   {"data": [{"productId": 41, **fields}]}]
            with patch.object(common, "connect", return_value=cli), patch.object(common, "verify_identity"), \
                    patch.object(common, "apply_detail", return_value=detail("blue-old", "red-old")) as fetch:
                repair_one.main(["repair_one.py", temp, "41"])
            fetch.assert_called_once_with(cli, 41)
            products = common.load_json(run / "plan-batch.json")["products"]
            assert [p for p in products if p["productId"] == 42] == [other]
            assert [p["listStatus"] for p in products if p["productId"] == 41] == [expected]
            assert common.load_json(run / "patch-results.json") == {"42": {"ok": True}}
            queries = [call.args[2] for call in cli.get.call_args_list]
            assert [q["page"] for q in queries] == [1, 2]
            assert all({"productStatus", "productStatusNew"} <= set(q["scopeSet"].split(",")) for q in queries)


def contract(scripts):
    sys.path.insert(0, str(scripts))
    import _common as common
    import build_plan
    import generate
    from PIL import Image
    import new_job
    import upload
    import verify

    def expect_failure(fn, *args):
        try:
            fn(*args)
        except SystemExit as exc:
            assert exc.code == 1, exc.code
        else:
            raise AssertionError("an unresolved operation was reported as complete")

    shop = {"profile": "fixture", "venderId": 1, "shopName": "fixture"}
    with tempfile.TemporaryDirectory() as temp:
        run = Path(temp)
        before = detail("blue-old", "red-old")
        report = {"status": "batch-status", "targetShop": shop,
                  "rows": [{"sourceProductId": "8", "targetProductId": t,
                            "comparison": {"readbackView": "product"}} for t in ["41", "42"]]}
        common.save_json(run / "batch.json", report)
        new_job.main(["new_job.py", str(run / "two"), "--profile", "fixture", "--vender-id", "1",
                      "--shop-name", "fixture", "--main-selection", "per-link", "--copy-batch-report",
                      str(run / "batch.json")])
        assert common.load_job(run / "two")["mainSelection"]["sourceByProduct"] == {"41": "8", "42": "8"}

        common.save_json(run / "job.json", {**shop, "productIds": [41]})
        common.save_json(run / "products/41/before-apply.json", before)
        cli = Mock()
        cli.get.return_value = {"data": [{"productId": 41, "productStatus": 104, "productStatusNew": "103"}],
                                "paginationData": {"totalItems": 32000}}
        with patch.object(common, "connect", return_value=cli), patch.object(common, "verify_identity", return_value=shop):
            build_plan.main(["build_plan.py", str(run), "--cache"])
        plan = common.load_json(run / "plan-batch.json")
        assert plan["products"][0]["listStatus"] == 103
        assert "productStatusNew" in cli.get.call_args.args[2]["scopeSet"].split(",")
        # A pending plan saved by an older host may still carry the nested object.
        plan["products"][0]["listStatus"] = {"productStatusNew": "103"}
        common.save_json(run / "plan-batch.json", plan)
        keys = list(plan["tasks"])
        common.save_json(run / "uploads.json", {k: {"status": "succeeded", "imgUrl": url}
                                                for k, url in zip(keys, ["blue-new", "red-new"])})
        cli.get.reset_mock()
        row = {"productId": 41, "productStatus": {"productStatusNew": "103"}}
        cli.get.return_value = {"data": [row], "paginationData": {"totalItems": 32000}}
        with patch.object(common, "connect", return_value=cli), patch.object(common, "verify_identity"), \
                patch.object(common, "apply_detail", return_value=detail("red-new", "blue-new")):
            expect_failure(verify.main, ["verify.py", str(run)])
            assert cli.get.call_count == 1
        assert common.load_json(run / "final-verification.json")["41"]["fieldDifferences"]["gallerySlot"]["count"] == 2
        with patch.object(common, "connect", return_value=cli), patch.object(common, "verify_identity"), \
                patch.object(common, "apply_detail", return_value=detail("blue-new", "red-new")):
            verify.main(["verify.py", str(run)])
        assert common.load_json(run / "final-verification.json")["41"]["ok"]
        with patch.object(common, "connect", return_value=cli), patch.object(common, "verify_identity"), \
                patch.object(common, "apply_detail", return_value=detail("blue-new", "red-new")):
            for changed in (104, "unknown"):
                row["productStatusNew"] = changed
                expect_failure(verify.main, ["verify.py", str(run)])
                result = common.load_json(run / "final-verification.json")["41"]
                assert not result["ok"] and any("list status changed" in p for p in result["problems"])
            del row["productStatusNew"]

        # The original reviewed output stays byte-identical; neither host needs a gateway key.
        old = run / "pilot"
        old_task = plan["tasks"][keys[0]]
        for directory in ("sources", "generated"):
            (old / directory).mkdir(parents=True, exist_ok=True)
        source_file = old_task["sourceKey"] + ".img"
        reference_file = old / "sources" / source_file
        Image.new("RGB", (72, 48), "lightblue").save(reference_file, format="PNG")
        reference = reference_file.read_bytes()
        sample = old / "generated" / (keys[0] + ".png")
        Image.new("RGB", (1024, 1024), "blue").save(sample)
        old_hash = sha256(sample.read_bytes()).hexdigest()
        common.save_json(old / "identity.json", shop)
        common.save_json(old / "plan-batch.json", plan)
        common.save_json(old / "internal-generation.json", {keys[0]: {
            "status": "succeeded", "sourceSha256": sha256(reference).hexdigest(), "productId": 41,
            "prompt": "User approved design", "role": "main", "url": old_task["currentUrl"],
            "size": "1024x1024", "outputSha256": old_hash}})
        bulk = run / "bulk"
        new_job.main(["new_job", str(bulk), "--products", "41", "--profile", "fixture", "--shop-name",
                      "fixture", "--vender-id", "1", "--main-selection", "sku", "--sku-id", "71",
                      "--approved-sample", str(sample)])
        with patch.object(common, "connect", return_value=cli), patch.object(common, "verify_identity", return_value=shop), \
                patch.object(common, "apply_detail", return_value=before):
            build_plan.main(["build_plan", str(bulk)])
        (bulk / "sources" / source_file).write_bytes(reference)
        with patch.object(common, "resolve_api_key", side_effect=AssertionError("unnecessary gateway request")):
            generate.main(["generate", str(bulk)])
        reused = common.load_json(bulk / "internal-generation.json")[keys[0]]
        assert reused["attempts"] == 0 and reused["outputSha256"] == old_hash

        original = b"synthetic PNG payload used by the fixture transport"
        (run / "generated").mkdir()
        (run / "generated" / (keys[0] + ".png")).write_bytes(original)
        common.save_json(run / "uploads.json", {})
        common.save_json(run / "internal-generation.json", {keys[0]: {"status": "succeeded"},
                                                            keys[1]: {"status": "rejected"}})
        cli.upload.side_effect = TimeoutError("lost accepted upload receipt")
        with patch.object(common, "connect", return_value=cli), patch.object(common, "verify_identity"), \
                patch.object(upload, "media_space", return_value=("zone", 6)):
            from refresh_runtime import refresh_selection
            expect_failure(upload.main, ["upload.py", str(run), "--publish-plan", refresh_selection.digest(plan)])
            old = common.load_json(run / "uploads.json")[keys[0]]
            assert old["status"] == "unknown" and cli.upload.call_count == 1
            cli.get.return_value = {"data": [{"imgId": "1", "imgName": old["platformName"], "imgSize": len(original),
                                              "categoryId": 6, "imgUrl": "jfs/test/received"}]}
            module = sys.modules[upload.reconcile_image.__module__]
            with patch.object(module, "matching_original", return_value=True):
                upload.main(["upload.py", str(run), "--reconcile-uploads"])
            recovered = common.load_json(run / "uploads.json")[keys[0]]
            assert recovered["reconciled"] and recovered["uploadSha256"] == sha256(original).hexdigest()
            assert cli.upload.call_count == 1


class SharedRefreshEntry(unittest.TestCase):
    def test_cli_scope_and_unfinished_receipt(self):
        subprocess.run([sys.executable, "-X", "utf8", str(Path(__file__).with_name("pop_refresh_cli_contract.py"))],
                       check=True)

    def run_stage(self, stage):
        root = Path(__file__).resolve().parents[1]
        scripts = root / "mature/refresh/scripts" if (root / "mature/refresh").is_dir() else root / "scripts"
        subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), str(scripts), str(root), stage],
                       check=True)

    def test_normal_refresh_entry(self):
        self.run_stage("normal")

    def test_upload_boundaries(self):
        self.run_stage("upload")

    def test_listing_statuses(self):
        self.run_stage("listing")

    def test_repair_statuses(self):
        self.run_stage("repair")


if __name__ == "__main__":
    if len(sys.argv) in (3, 4) and Path(sys.argv[1]).is_dir():
        def offline(event, args):
            if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system"}:
                raise AssertionError("unexpected external action: " + event)

        sys.addaudithook(offline)
        sys.path[:0] = sys.argv[1:3]
        stage = sys.argv[3] if len(sys.argv) == 4 else "normal"
        if stage == "normal":
            contract(Path(sys.argv[1]))
        else:
            {"listing": listing_statuses, "upload": upload_boundaries, "repair": repair_statuses}[stage]()
    else:
        unittest.main()
