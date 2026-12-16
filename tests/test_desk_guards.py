"""Synthetic read failures and history only. No CLI, shop, or file access."""
import copy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from heideng_merchant import desk, desk_client
from heideng_merchant.safety import SafetyError


def new_client():
    reader = desk_client.ReadClient.__new__(desk_client.ReadClient)
    reader.stopped, reader.checked, reader.calls = False, True, 1
    reader.exe, reader.profile, reader.env = "fake", "merchant-example", {}
    return reader


def read(reader):
    return reader.get("jdo-order-manage", "/rest/sp-order/v0/orders", {})


def response(text="", err="", code=0):
    return SimpleNamespace(returncode=code, stdout=text, stderr=err)


def record(action, result):
    with patch.object(desk, "safe_join"), patch.object(desk, "atomic_json") as write:
        desk.record(None, action, result, "2026-01-01T00:00:00+00:00")
        return write.call_args.args[1]


def history(data):
    with patch.object(desk, "safe_join"), patch.object(desk, "read_json", return_value=data):
        return desk._history(None, data["runId"])


class DeskGuards(unittest.TestCase):
    def test_stops_without_reusing_profile_after_rate_or_auth(self):
        for item in [response("", '{"code":429,"message":"PRIVATE"}', 1),
                     response("401 Unauthorized PRIVATE", "", 1),
                     response('{"success":false,"code":401}'),
                     response('{"success":false,"data":{"statusCode":429}}'),
                     response('{"success":true,"errorList":[{"code":429}]}'),
                     response('{"error":{"message":"登录失效"}}'),
                     response('{"success":false,"message":"too many requests"}')]:
            reader = new_client()
            with patch.object(desk_client.subprocess, "run", return_value=item) as invoke:
                with self.assertRaises(SafetyError) as err:
                    read(reader)
                self.assertNotIn("PRIVATE", str(err.exception))
                self.assertTrue(reader.stopped)
                self.assertFalse(reader.checked)
                with self.assertRaises(SafetyError):
                    reader.verify()
                self.assertEqual(invoke.call_count, 1)

    def test_non_auth_failure_never_echoes_receipt(self):
        for item in [response("PRIVATE"), response("", "PRIVATE", 1),
                     response('{"success":true,"errorList":["PRIVATE"]}'),
                     response('{"success":true,"code":500,"msg":"PRIVATE"}')]:
            reader = new_client()
            with patch.object(desk_client.subprocess, "run", return_value=item):
                with self.assertRaises(ValueError) as err:
                    read(reader)
                self.assertNotIn("PRIVATE", str(err.exception))
                self.assertFalse(reader.stopped)

    def test_does_not_classify_order_data_as_auth(self):
        obj = {"success": True, "errorCode":"0", "data":[{"value":429, "orderId":"401", "code":429}]}
        with patch.object(desk_client.subprocess, "run", return_value=response(json.dumps(obj))):
            self.assertEqual(read(new_client()), obj)

    def test_history_valid_actions(self):
        for action, status in [("routes","matched"), ("routes","unmatched"), ("changes","partial"),
                               ("orders","empty"), ("review-desk","review"), ("quality","blocked"),
                               ("service", "checked"), ("copy-check","ok")]:
            obj = record(action, {"status":status})
            self.assertEqual(history(obj), obj)

    def test_history_rejects_extra_untrusted_fields_and_values(self):
        obj = record("daily", {"status":"checked"})
        for changes in [dict(raw="PRIVATE"), dict(action="PRIVATE"), dict(version="PRIVATE"),
                        dict(status="PRIVATE"), dict(resultSha256="PRIVATE"), dict(started="PRIVATE"),
                        dict(readOnly=1), dict(writeAllowed=True), dict(stores=[])]:
            with self.assertRaises(ValueError) as err:
                history(dict(obj, **changes))
            self.assertNotIn("PRIVATE", str(err.exception))

    def test_workflow_history_nested_schema(self):
        obj = record("workflow", {"status":"partial", "steps":["orders"],
                                 "stores":[{"shop":"0"*16, "status":"partial",
                                            "results":{"orders":{"status":"empty"}}},
                                           {"status":"blocked"}]})
        self.assertEqual(history(obj), obj)
        for changes in [dict(shop="PRIVATE"), dict(status="checked"), dict(extra="PRIVATE"),
                        dict(outcomes={"orders":"PRIVATE"}), dict(outcomes={"other":"checked"})]:
            bad = copy.deepcopy(obj)
            bad["stores"][0].update(changes)
            with self.assertRaises(ValueError):
                history(bad)


if __name__ == "__main__":
    unittest.main()
