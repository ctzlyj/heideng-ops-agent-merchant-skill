"""All reports use a synthetic fixture. No external traffic or customer material."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from heideng_merchant import cli, feedback, defect_report as reports
from heideng_merchant.feedback_protocol import validate, InvalidReport
from heideng_merchant.safety import atomic_json


def example():
    return dict(goal='模拟连接多家测试店',observedVersion='0.5.3',
                expected='逐店报告连接结果和具体原因',actual='中途停止，未处理的店铺无提示',
                steps=['使用合成的店铺列表','在第二项模拟超时','检查后续项是否有结果'],
                findings=[dict(cause='模拟逐店状态被覆盖',confidence='suspected',
                               evidence=f'第 {i} 项未回显独立状态',fix='检查原任务状态后续办',
                               file='heideng_merchant/cli.py',line=20,function='build_parser')
                          for i in range(1,5)])


class Reports(unittest.TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(TemporaryDirectory())).resolve()
        atomic_json(self.state/'updates/settings.json',dict(host='workbuddy',target=str(feedback.ROOT)))
        feedback.enable(self.state)
        self.report=example()
        self.https=self.enterContext(patch.object(reports.http.client,'HTTPSConnection'))
        self.send=self.https.return_value
        self.response=self.send.getresponse.return_value
        self.response.status=201
        self.response.getheader.return_value='application/json'

    def invoke(self,*args):
        path=self.state/'test.json'
        atomic_json(path,self.report)
        buf=StringIO()
        with redirect_stdout(buf):
            result=cli.main(['--state',str(self.state),'feedback','report','--area','connection','--input',str(path),*args])
        return result,json.loads(buf.getvalue())

    def test_preview_or_absent_flag_is_local_with_four_findings(self):
        for args in ([],['--preview']):
            code,result=self.invoke(*args)
            self.assertEqual(code,0)
            self.assertEqual(result['payload']['report'],self.report)
            self.assertNotIn('id',result['payload'])
            self.assertFalse(result['sent'])
        self.https.assert_not_called()

    def test_ambiguous_outcome_and_repeat_are_idempotent(self):
        self.response.read.side_effect=TimeoutError
        code,result=self.invoke('--send')
        self.assertEqual((code,result['status'],result['sent']),(2,'unconfirmed',None))
        payload=self.send.request.call_args.args[2]
        first=json.loads(payload)
        self.assertEqual(first['report'],self.report)
        self.assertEqual(self.send.request.call_args.args[:2],('POST','/heideng-feedback/v1/reports'))
        self.assertEqual(self.send.request.call_count,1)
        self.assertEqual(feedback.pending(self.state),[])
        self.assertNotIn('findings',(self.state/'feedback/choice.json').read_text())
        self.response.read.side_effect=None
        self.response.status=200
        self.response.read.return_value=json.dumps(dict(ok=True,schema=3,reference=result['reference'])).encode()
        code,duplicate=self.invoke('--send')
        self.assertEqual((code,duplicate['status'],duplicate['sent']),(0,'duplicate',True))
        self.assertEqual(self.send.request.call_args.args[2],payload)
        self.response.status=201
        self.assertEqual(self.invoke('--send')[1]['status'],'accepted')
        self.response.read.return_value=b'{"ok":true,"schema":1}'
        self.assertEqual(self.invoke('--send')[1]['status'],'unconfirmed')
        self.response.status=400
        self.assertEqual(self.invoke('--send')[1]['status'],'rejected')

    def test_decline_and_foreign_install_block_transmission(self):
        feedback.disable(self.state)
        self.assertEqual(self.invoke('--send')[1]['status'],'disabled')
        atomic_json(self.state/'updates/settings.json',dict(host='workbuddy',target='foreign'))
        self.assertEqual(self.invoke('--send')[1]['status'],'not-installed')
        self.https.assert_not_called()

    def test_closed_automatic_protocol_and_no_background_report(self):
        valid=reports.prepare(self.report,'connection','1'*32)
        self.assertEqual(validate(valid),valid)
        self.assertFalse(feedback.post(valid))
        original=feedback._event('connection','login','command-error',1,{})
        with self.assertRaises(ValueError):validate(dict(original,report=self.report))
        self.https.assert_not_called()

    def test_confidential_fields_never_echo_even_in_errors(self):
        for private in ['Bearer fake-auth-test','cookie: fixture','手机号：１３８００００００００',
                        'dummy@example.invalid','Z:\\fixture\\sample.txt','/tmp/fixture/account',
                        'https://example.invalid','sk-fixture-only','token=fixture','密码：样例口令',
                        '收货地址：样例路','venderId=1234567','一行\n二行','合成\u200b样本']:
            self.report['findings'][0]['evidence']=private
            code,value=self.invoke('--send')
            self.assertEqual(code,2,private)
            self.assertEqual(value['field'],'findings[0].evidence')
            self.assertNotIn(private,str(value))
        self.https.assert_not_called()

    def test_invalid_structure_location_and_size_fail_before_network(self):
        for change in [dict(file='../app.py'),dict(file='scripts/missing.py'),dict(line=True),dict(line=900000),
                       dict(function='test()'),dict(confidence='certain'),dict(log='raw')]:
            detail=deepcopy(self.report)
            detail.pop('observedVersion')
            detail['findings'][0].update(change)
            with self.assertRaises(InvalidReport):reports.prepare(detail,'connection','2'*32)
        for delta in [dict(steps=[]),dict(findings=[]),dict(unexpected='x'),dict(observedVersion='v1'),
                      dict(steps=['例'*400]*16),dict(goal='例'*801)]:
            with self.assertRaises(InvalidReport):reports.prepare(dict(self.report,**delta),'connection','2'*32)
        self.https.assert_not_called()
