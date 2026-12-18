import io
import json
import socket
import unittest
from urllib.error import HTTPError, URLError

from sources import Sources


class Reply(io.BytesIO):
    status=200


class CloudDiagnostics(unittest.TestCase):
    def diagnose(self, response=None, error=None):
        source=Sources()
        requests=[]
        class Opener:
            def open(self, request, timeout):
                requests.append(request)
                if error: raise error
                return Reply(json.dumps(response).encode())
        source._opener=Opener()
        result=source.cloud_test({'account_id':'a'*32,'token':'test_secret_token'},details=True)
        self.assertEqual(len(requests),1)
        self.assertEqual(requests[0].host,'api.cloudflare.com')
        payload=json.loads(requests[0].data)
        self.assertEqual(payload['messages'],[{'role':'user','content':'Reply with the one English word OK. This is a connectivity test.'}])
        self.assertEqual(payload['max_tokens'],32)
        self.assertNotIn('private',repr(result))
        self.assertNotIn('test_secret_token',repr(result))
        return result

    def test_sanitizes_http_rejection(self):
        body=io.BytesIO(b'{"errors":[{"code":10000,"message":"private"}],"private":true}')
        err=HTTPError('https://api.cloudflare.com/private',401,'private',{},body)
        self.assertEqual(self.diagnose(error=err),{'category':'http_error','http_status':401,'error_codes':[10000]})

    def test_detects_empty_reasoning_only(self):
        report=self.diagnose({'success':True,'result':{'choices':[{
            'message':{'content':'','reasoning_content':'private'},'finish_reason':'length'}]}})
        self.assertEqual(report,{'category':'empty_or_unexpected_output','http_status':200,'has_response':False,
            'has_content':False,'has_reasoning':True,'finish_reason':'length'})

    def test_does_not_echo_success_body(self):
        report=self.diagnose({'result':{'response':'private'}})
        self.assertEqual(report,{'category':'success','http_status':200,'has_response':True,
            'has_content':False,'has_reasoning':False})

    def test_reports_dns_failures(self):
        self.assertEqual(self.diagnose(error=URLError(socket.gaierror(-2,'private'))),{'category':'dns'})

    def test_reports_timeouts(self):
        self.assertEqual(self.diagnose(error=URLError(TimeoutError('private'))),{'category':'timeout'})
