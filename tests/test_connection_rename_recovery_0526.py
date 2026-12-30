"""Synthetic TDD regression tests for POP official shop rename & lost-job recovery (v0.5.26)."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from tests.test_mature_connection import SOURCE as CONN_SOURCE


def load_connection_modules(test_case):
    tmp = Path(test_case.enterContext(tempfile.TemporaryDirectory())).resolve()
    test_case.enterContext(patch.dict(os.environ, {
        "HEIDENG_MERCHANT_HOME": str(tmp),
        "JDO_HOME": str(tmp / "official"),
        "JINGMAI_LINKER_HOME": str(tmp / "connector"),
    }))
    test_case.enterContext(patch.object(
        sys, "path", [str(CONN_SOURCE / "app"), str(CONN_SOURCE / "scripts"), *sys.path]
    ))
    test_case.enterContext(patch.dict(sys.modules, {}))
    for mod_name in (
        "profile_registry", "shoplib", "browser_auth", "browser_adapters",
        "server", "linker", "pop_connection", "redaction",
    ):
        sys.modules.pop(mod_name, None)
    import browser_auth, linker, pop_connection, profile_registry, server, shoplib
    return tmp, shoplib, pop_connection, browser_auth, server, linker, profile_registry


class ConnectionRenameRecovery0526Tests(unittest.TestCase):
    def test_same_shop_official_rename_updates_registry_aliases_and_proof_without_credential_isolation(self):
        _, sl, *_ = load_connection_modules(self)
        sl.profiles_dir().mkdir(parents=True, exist_ok=True)
        profile = "hm-pop-88001122"
        (sl.profiles_dir() / f"{profile}.json").write_text('{"shop_name":"旧官方旗舰店"}', encoding="utf-8")

        old_ident = {
            "venderId": "88001122",
            "shopId": "88001122",
            "shopName": "旧官方旗舰店",
            "companyName": "测试商贸有限公司",
        }
        sl.mark_auth_pending(profile, "job-init-1", "88001122", "旧官方旗舰店", exact_shop_name=True)
        sl.mark_auth_slot(
            profile, "88001122", job_id="job-init-1",
            shop_id="88001122", official_name="旧官方旗舰店",
        )
        sl.update_registry(profile, old_ident)

        proof_before = sl._proof_data()
        reg_before = sl.registry_path().read_bytes()
        self.assertEqual(proof_before["profiles"][profile]["status"], "verified")
        self.assertEqual(proof_before["profiles"][profile]["officialShopName"], "旧官方旗舰店")

        renamed_ident = {
            "venderId": "88001122",
            "shopId": "88001122",
            "shopName": "全新品牌官方旗舰店",
            "companyName": "测试商贸有限公司",
        }

        # 1. audit --no-write (apply_aliases=False): zero credential_isolation AND strictly read-only on disk
        ro_audit = sl.audit(verify=lambda name: dict(renamed_ident), apply_aliases=False)
        self.assertTrue(ro_audit["ok"])
        self.assertEqual(ro_audit["usable"], 1, ro_audit)
        self.assertEqual(ro_audit["unusable"], 0, ro_audit)
        self.assertEqual(ro_audit["profiles"][0]["shopName"], "全新品牌官方旗舰店")
        self.assertEqual(sl.registry_path().read_bytes(), reg_before)
        self.assertEqual(sl._proof_data(), proof_before)

        # 2. resolve by NEW official shopName refreshes proof.officialShopName and shops.json + aliases
        by_new = sl.resolve("全新品牌官方旗舰店", verify=lambda name: dict(renamed_ident))
        self.assertEqual(by_new["status"], "ready", by_new)
        self.assertEqual(by_new["profile"], profile)
        self.assertEqual(by_new["shopName"], "全新品牌官方旗舰店")

        entry = sl.load_registry()["profiles"][profile]
        self.assertEqual(entry["shopName"], "全新品牌官方旗舰店")
        self.assertIn("旧官方旗舰店", entry.get("aliases") or [])

        proof_after = sl._proof_data()["profiles"][profile]
        self.assertEqual(proof_after["officialShopName"], "全新品牌官方旗舰店")
        self.assertIn("旧官方旗舰店", proof_after.get("previousOfficialShopNames") or [])

        # 3. resolve by OLD shopName seamlessly hits the renamed profile via aliases
        by_old = sl.resolve("旧官方旗舰店", verify=lambda name: dict(renamed_ident))
        self.assertEqual(by_old["status"], "ready", by_old)
        self.assertEqual(by_old["profile"], profile)
        self.assertEqual(by_old["shopName"], "全新品牌官方旗舰店")

    def test_cross_shop_id_mismatch_still_raises_credential_isolation(self):
        _, sl, *_ = load_connection_modules(self)
        sl.profiles_dir().mkdir(parents=True, exist_ok=True)
        profile = "hm-pop-isolated"
        (sl.profiles_dir() / f"{profile}.json").write_text("{}", encoding="utf-8")
        base_ident = {"venderId": "88001122", "shopId": "88001122", "shopName": "原核验店铺"}
        sl.mark_auth_pending(profile, "job-iso-1", "88001122", "原核验店铺")
        sl.mark_auth_slot(profile, "88001122", job_id="job-iso-1", shop_id="88001122", official_name="原核验店铺")
        sl.update_registry(profile, base_ident)

        for drift in (
            {**base_ident, "venderId": "88001123", "shopName": "串号店铺A"},
            {**base_ident, "shopId": "88001199", "shopName": "串号店铺B"},
            {**base_ident, "venderId": "88001123"},
            {**base_ident, "shopId": "88001199"},
        ):
            with self.subTest(drift=drift), self.assertRaises(sl.VerifyError) as ctx:
                sl.assert_profile_proof(profile, drift)
            self.assertEqual(ctx.exception.kind, "credential_isolation")

    def test_lost_job_with_valid_oauth_claims_profile_ready_and_clears_intent_lock(self):
        _, sl, pop, _, _, cli, _ = load_connection_modules(self)
        sl.profiles_dir().mkdir(parents=True, exist_ok=True)
        query = "全新品牌官方旗舰店"
        task_profile = "hm-newbrand-task1"

        def fake_api(route, payload=None):
            if route == "/api/connect":
                return 200, {
                    "ok": True,
                    "profile": task_profile,
                    "authorizationRequestedProfile": payload["profile"],
                    "jobId": "job-lost-valid-1",
                    "authorizationRequestId": payload["authorizationRequestId"],
                }
            raise AssertionError(route)

        dispatched = pop.dispatch(
            sl, fake_api,
            {"profile": "hm-newbrand", "shopName": query, "venderId": ""},
            {"query": query, "shopName": query, "venderId": ""},
        )
        self.assertTrue(dispatched["ok"])
        (sl.profiles_dir() / f"{task_profile}.json").write_text("{}", encoding="utf-8")
        sl.mark_auth_pending(task_profile, "job-lost-valid-1", "", query)
        sl.mark_auth_slot(
            task_profile, "88001122", job_id="job-lost-valid-1",
            shop_id="88001122", official_name=query,
        )
        intent_file = pop._client(sl.linker_home(), "lookup/" + sl.norm(query))
        self.assertTrue(intent_file.is_file())

        live_ident = {"venderId": "88001122", "shopId": "88001122", "shopName": query}
        args = NS(
            shop=query, profile=None, no_auth=False, no_open=False, no_wait=True,
            resume=True, fresh=False, browser_config=None, timeout=60,
        )
        # Simulate resolve returning needs_auth (e.g. before registry claim) while task_profile
        # already holds valid OAuth credentials (so _prove_empty is False!).
        with patch.object(cli, "_env_blockers", return_value=None), \
             patch.object(cli, "_lost_job", return_value=True), \
             patch.object(sl, "resolve", return_value={"status": "needs_auth", "shopName": query}), \
             patch.object(sl, "verify_profile", return_value=live_ident):
            recovered = cli._cmd_ensure_shop(args)

        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(recovered["status"], "ready", recovered)
        self.assertEqual(recovered["profile"], task_profile)
        self.assertEqual(recovered["venderId"], "88001122")
        self.assertFalse(intent_file.exists(), "connect-requests intent lock must be cleaned up")
        self.assertEqual(pop.pending_for_query(sl, query), {})
        self.assertEqual(sl.load_registry()["profiles"][task_profile]["shopName"], query)

    def test_lost_job_resolved_via_renamed_old_profile_also_cleans_up_empty_reconnect_lock(self):
        _, sl, pop, _, _, cli, _ = load_connection_modules(self)
        sl.profiles_dir().mkdir(parents=True, exist_ok=True)
        old_profile = "hm-pop-old-88001122"
        (sl.profiles_dir() / f"{old_profile}.json").write_text("{}", encoding="utf-8")
        sl.mark_auth_pending(old_profile, "job-old-0", "88001122", "旧店名")
        sl.mark_auth_slot(old_profile, "88001122", job_id="job-old-0", shop_id="88001122", official_name="旧店名")
        sl.update_registry(old_profile, {"venderId": "88001122", "shopId": "88001122", "shopName": "旧店名"})

        new_name = "更名后官方旗舰店"
        new_task_profile = "hm-pop-new-task1"
        (sl.profiles_dir() / f"{new_task_profile}.json").write_text("{}", encoding="utf-8")

        def fake_api(route, payload=None):
            return 200, {
                "ok": True,
                "profile": new_task_profile,
                "authorizationRequestedProfile": payload["profile"],
                "jobId": "job-reconnect-2",
                "authorizationRequestId": payload["authorizationRequestId"],
            }

        pop.dispatch(
            sl, fake_api,
            {"profile": "hm-pop-new", "shopName": new_name, "venderId": ""},
            {"query": new_name, "shopName": new_name, "venderId": ""},
        )
        sl.mark_auth_pending(new_task_profile, "job-reconnect-2", "", new_name)
        intent_file = pop._client(sl.linker_home(), "lookup/" + sl.norm(new_name))
        self.assertTrue(intent_file.is_file())

        def verify_dispatch(prof):
            if prof == old_profile:
                return {"venderId": "88001122", "shopId": "88001122", "shopName": new_name}
            raise sl.VerifyError("auth_missing", "本 Profile 尚无可用授权。")

        fresh_args = NS(
            shop=new_name, profile=None, no_auth=False, no_open=False, no_wait=True,
            resume=False, fresh=True, browser_config=None, timeout=60,
        )
        with patch.object(cli, "_env_blockers", return_value=None), \
             patch.object(cli, "_lost_job", return_value=True), \
             patch.object(cli, "_cli_idle", return_value=True), \
             patch.object(sl, "verify_profile", side_effect=verify_dispatch):
            res = cli._cmd_ensure_shop(fresh_args)

        self.assertEqual(res["status"], "ready", res)
        self.assertEqual(res["profile"], old_profile)
        self.assertFalse(intent_file.exists(), "stale reconnect intent lock must be released")
        self.assertEqual(pop.pending_for_query(sl, new_name), {})
        self.assertIn("旧店名", sl.load_registry()["profiles"][old_profile].get("aliases") or [])

    def test_lost_job_with_foreign_shop_or_network_error_preserves_result_unknown_guard(self):
        _, sl, pop, _, _, cli, _ = load_connection_modules(self)
        sl.profiles_dir().mkdir(parents=True, exist_ok=True)
        query = "目标旗舰店"
        task_profile = "hm-target-task1"
        (sl.profiles_dir() / f"{task_profile}.json").write_text("{}", encoding="utf-8")

        def fake_api(route, payload=None):
            return 200, {
                "ok": True,
                "profile": task_profile,
                "authorizationRequestedProfile": payload["profile"],
                "jobId": "job-foreign-1",
                "authorizationRequestId": payload["authorizationRequestId"],
            }

        pop.dispatch(
            sl, fake_api,
            {"profile": "hm-target", "shopName": query, "venderId": "88001122"},
            {"query": query, "shopName": query, "venderId": "88001122"},
        )
        intent_file = pop._client(sl.linker_home(), "lookup/" + sl.norm(query))
        args = NS(
            shop=query, profile=None, no_auth=False, no_open=False, no_wait=True,
            resume=True, fresh=False, browser_config=None, timeout=60,
        )

        # Foreign shop credential must NOT be claimed and must NOT unlock intent
        with patch.object(cli, "_env_blockers", return_value=None), \
             patch.object(cli, "_lost_job", return_value=True), \
             patch.object(cli, "_cli_idle", return_value=True), \
             patch.object(sl, "resolve", return_value={"status": "needs_auth", "shopName": query}), \
             patch.object(sl, "verify_profile", return_value={"venderId": "11111111", "shopId": "22222222", "shopName": "别的串号店铺"}):
            blocked_foreign = cli._cmd_ensure_shop(args)
        self.assertEqual(blocked_foreign["errorKind"], "result_unknown")
        self.assertFalse(blocked_foreign["retryAllowed"])
        self.assertTrue(intent_file.is_file())

        # Network error must NOT unlock intent
        with patch.object(cli, "_env_blockers", return_value=None), \
             patch.object(cli, "_lost_job", return_value=True), \
             patch.object(cli, "_cli_idle", return_value=True), \
             patch.object(sl, "resolve", return_value={"status": "needs_auth", "shopName": query}), \
             patch.object(sl, "verify_profile", side_effect=sl.VerifyError("network", "timeout")):
            blocked_net = cli._cmd_ensure_shop(args)
        self.assertEqual(blocked_net["errorKind"], "result_unknown")
        self.assertFalse(blocked_net["retryAllowed"])
        self.assertTrue(intent_file.is_file())


if __name__ == "__main__":
    unittest.main()
