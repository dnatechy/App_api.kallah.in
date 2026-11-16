import argparse
import contextlib
import io
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from maintenance import check_staging_target as tool


class StagingTargetTests(unittest.TestCase):
    def test_production_credential_placeholder_query_and_redirect_targets_rejected(self):
        for url in ('https://api.kallah.in/api/v1','https://api.kallah.in./api/v1',
                    'https://x.api.kallah.in/api/v1','http://stage.kallah.in/api/v1',
                    'https://secret@stage.kallah.in/api/v1','https://stage.kallah.in/api/v1?token=secret',
                    'https://staging.invalid/api/v1','https://stage.kallah.in:444/api/v1'):
            with self.assertRaises(ValueError): tool.validate_url(url)
        self.assertEqual(tool.validate_url('https://qa.kallah.in/api/v1'),'https://qa.kallah.in/api/v1')
        self.assertIsNone(tool.NoRedirect().redirect_request(None,None,None,None,None,None))

    def test_exact_http_contract_and_get_route_order(self):
        calls=[]
        def read(url):
            calls.append(url)
            if url.endswith('/health'): return 200,{'success':True,'data':{'service':'kallah-api','status':'ok'}}
            return 401,{'success':False,'error':{'code':'AUTH_REQUIRED','message':'PRIVATE_CANARY'}}
        output=io.StringIO()
        with patch.object(tool,'read_response',side_effect=read),contextlib.redirect_stdout(output):
            tool.check_http('https://qa.kallah.in/api/v1')
        self.assertEqual(calls,['https://qa.kallah.in/api/v1/'+endpoint for endpoint in tool.ENDPOINTS])
        self.assertNotIn('PRIVATE_CANARY',output.getvalue())

    def test_http_404_login_html_false_success_and_wrong_auth_code_fail(self):
        for response in [(404,{}),(200,'<html>private</html>'),(200,{'success':False}),
                         (401,{'success':False,'error':{'code':'DEVICE_TEST_DISABLED'}})]:
            with patch.object(tool,'read_response',return_value=response),self.assertRaises(ValueError):
                tool.check_http('https://qa.kallah.in/api/v1')

    def test_wrong_virtualenv_rejected_before_git_or_configuration(self):
        root=Path(tool.__file__).resolve().parents[3]
        args=argparse.Namespace(expected_root=str(root),expected_venv=str(root/'not-this-venv'))
        with patch.object(Path,'cwd',return_value=root),patch.object(tool.subprocess,'run') as git, \
             patch.object(tool,'load_settings') as settings,self.assertRaises(ValueError):
            tool.validate_local(args)
        git.assert_not_called();settings.assert_not_called()

    def test_private_errors_redacted_and_production_blocked_before_local_or_http(self):
        argv=['--expected-root','x','--expected-venv','x','--expected-sha','x',
              '--expected-database','x','--expected-r2-bucket','x','--url','https://api.kallah.in/api/v1']
        output=io.StringIO()
        with patch.object(tool,'validate_local') as local,patch.object(tool,'read_response') as network,contextlib.redirect_stdout(output):
            self.assertEqual(tool.main(argv),2)
        local.assert_not_called();network.assert_not_called()
        argv[-1]='https://qa.kallah.in/api/v1'
        with patch.object(tool,'validate_local',side_effect=RuntimeError('PRIVATE_CONNECTION_STRING')),contextlib.redirect_stdout(output):
            self.assertEqual(tool.main(argv),2)
        self.assertNotIn('PRIVATE_CONNECTION_STRING',output.getvalue())
        self.assertIn('category=ISOLATED_HTTPS_TARGET_REQUIRED stage=TARGET',output.getvalue())
        self.assertIn('category=LOCAL_CHECK_UNAVAILABLE stage=LOCAL',output.getvalue())

    def test_matching_checkout_prefix_and_private_settings(self):
        root=Path(tool.__file__).resolve().parents[3]
        venv=root/'.testvenv'
        args=argparse.Namespace(expected_root=str(root),expected_venv=str(venv),expected_sha='a'*40,
            expected_database='operator_kallah_qa',expected_r2_bucket='kallah-stage-qa')
        environment={flag:'true' for flag in tool.FLAGS}
        environment.update(APP_ENV='staging',DB_TIMEZONE='+00:00',DB_NAME=args.expected_database,R2_BUCKET=args.expected_r2_bucket)
        result=lambda value:type('Result',(),{'stdout':value})()
        with patch.object(Path,'cwd',return_value=root),patch.object(tool.sys,'prefix',str(venv)), \
             patch.object(tool.subprocess,'run',side_effect=[result('phase1-stock-ledger-api'),result('a'*40),result('')]), \
             patch.object(tool,'load_settings'),patch.dict(os.environ,environment,clear=True):
            tool.validate_local(args)
            os.environ['R2_BUCKET']='kallah'
            with patch.object(tool.subprocess,'run',side_effect=[result('phase1-stock-ledger-api'),result('a'*40),result('')]),self.assertRaises(ValueError):
                tool.validate_local(args)
