import json
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import fitz
import httpx
from fastapi.testclient import TestClient
from PIL import Image

from billapp.core import (DEFAULT_MODEL, FIELDS, Extraction, Problem, cost,
    extract, form_values, payload, validate_document)
from billapp.main import app
from billapp.benchmark import compare

EXAMPLE = {"full_name":"ΔΟΚΙΜΗ ΑΝΝΑ","address":"ΟΔΟΣ 12","postal_code":"012 34","city":"ΑΘΗΝΑ","supply_number":"0-12345678-03 9"}
def fake_extraction():
    return {**{k:{"value":v,"page":1,"evidence":"Ετικέτα: "+v} for k,v in EXAMPLE.items()},"notes":[]}
def pdf():
    d=fitz.open()
    d.new_page().insert_text((20,20),"Synthetic test document")
    data=d.tobytes()
    d.close()
    return data
def jpg():
    im=Image.new("RGB",(32,32),"white")
    b=io.BytesIO();im.save(b,"JPEG")
    return b.getvalue()
def png():
    im=Image.new("RGBA",(32,32),(0,0,0,0))
    b=io.BytesIO();im.save(b,"PNG")
    return b.getvalue()
def ok_body(model=DEFAULT_MODEL):
    return {"status":"completed","model":model,"id":"mock-response","usage":{"input_tokens":4000,"output_tokens":300,"input_tokens_details":{"cached_tokens":1000}},"output":[{"type":"message","content":[{"type":"output_text","text":json.dumps(fake_extraction(),ensure_ascii=False)}]}]}

class CoreTests(unittest.TestCase):
    def test_file_types_and_mime(self):
        for name,data,mt in [("a.pdf",pdf(),"application/pdf"),("a.JPG",jpg(),"image/jpeg"),("a.png",png(),"image/jpeg")]:
            d=validate_document(name,data)
            self.assertEqual(d.mime,mt)
            self.assertEqual(d.pages,1)
            p=payload(d,DEFAULT_MODEL)
            self.assertFalse(p["store"])
            self.assertTrue(p["text"]["format"]["strict"])
            self.assertEqual(p["input"][0]["content"][0]["type"],"input_file" if mt=="application/pdf" else "input_image")
    def test_bad_file(self):
        for name,data in [("a.png",jpg()),("a.exe",pdf()),("a.pdf",b"%PDF- bad"),("a.pdf",b"")]:
            with self.assertRaises(Problem):validate_document(name,data)
    def test_missing_values_not_guessed(self):
        d=fake_extraction()
        d["supply_number"]={"value":"X123","page":1,"evidence":"x"}
        d["city"]={"value":"ΑΘΗΝΑ","page":99,"evidence":"x"}
        d["address"]={"value":None,"page":None,"evidence":None}
        f=form_values(Extraction.model_validate(d),1)
        self.assertEqual(f["fields"]["supply_number"],"")
        self.assertEqual(f["fields"]["city"],"")
        self.assertEqual(f["fields"]["address"],"")
        self.assertTrue(f["requires_review"])
    def test_real_protocol_with_mock_http(self):
        for model,pin,pcache,pout in [("gpt-5.4-mini-2026-03-17",.75,.075,4.5),("gpt-6.1-terra",1,.05,5)]:
            with self.subTest(model=model):
                def handler(req):
                    body=json.loads(req.content)
                    self.assertEqual(req.url.path,"/v1/responses")
                    self.assertEqual(req.headers["Authorization"],"Bearer fake-test-key")
                    self.assertFalse(body["store"])
                    self.assertEqual(body["model"],model)
                    return httpx.Response(200,json=ok_body(model),headers={"x-request-id":"mock"})
                with patch.dict(os.environ,{"OPENAI_API_KEY":"fake-test-key","USD_PER_EUR":"1.0820"}):
                    r=extract(validate_document("a.pdf",pdf()),model,transport=httpx.MockTransport(handler))
                self.assertEqual(r["fields"]["postal_code"],"01234")
                self.assertEqual(r["fields"]["supply_number"],"012345678039")
                self.assertEqual(r["metrics"]["input_tokens"],4000)
                self.assertAlmostEqual(r["metrics"]["cost"]["eur"],(3000*pin+1000*pcache+300*pout)/1e6/1.082)
    def test_default_model_matches_benchmark_selection(self):
        def handler(req):
            self.assertEqual(json.loads(req.content)["model"],"gpt-6.1-terra")
            return httpx.Response(200,json=ok_body("gpt-6.1-terra"))
        with patch.dict(os.environ,{"OPENAI_API_KEY":"fake-test-key","USD_PER_EUR":"1.0820"}):
            os.environ.pop("OPENAI_MODEL",None)
            r=extract(validate_document("a.pdf",pdf()),transport=httpx.MockTransport(handler))
        self.assertEqual(r["metrics"]["model_requested"],"gpt-6.1-terra")
    def test_no_key(self):
        with patch.dict(os.environ,{"OPENAI_API_KEY":""}):
            with self.assertRaises(Problem) as e:extract(validate_document("a.pdf",pdf()))
            self.assertEqual(e.exception.status,503)
    def test_429_and_timeout(self):
        def timeout(req):raise httpx.ReadTimeout("timeout",request=req)
        with patch.dict(os.environ,{"OPENAI_API_KEY":"fake"}):
            for handler,expected in [(lambda req:httpx.Response(429),503),(timeout,504)]:
                with self.assertRaises(Problem) as e:extract(validate_document("x.pdf",pdf()),transport=httpx.MockTransport(handler))
                self.assertEqual(e.exception.status,expected)
                self.assertIsNone(e.exception.metrics["input_tokens"])
    def test_invalid_response_and_refusal(self):
        bodies=[]
        b=ok_body();b["output"][0]["content"]=[{"type":"refusal","refusal":"x"}];bodies.append(b)
        b=ok_body();b["output"][0]["content"][0]["text"]="bad json";bodies.append(b)
        b=ok_body();b["status"]="incomplete";bodies.append(b)
        with patch.dict(os.environ,{"OPENAI_API_KEY":"fake"}):
            for body in bodies:
                with self.assertRaises(Problem) as e:extract(validate_document("x.pdf",pdf()),transport=httpx.MockTransport(lambda req:httpx.Response(200,json=body)))
                self.assertEqual(e.exception.status,502)
                self.assertEqual(e.exception.metrics["input_tokens"],4000)
    def test_compare_normalization(self):
        expected=dict(EXAMPLE,city="ΑΘΗΝΑ")
        actual=dict(EXAMPLE,city="Αθήνα",supply_number="012345678039",postal_code="01234")
        self.assertTrue(all(compare(actual,expected).values()))
        actual["supply_number"]="112345678039"
        self.assertFalse(compare(actual,expected)["supply_number"])

class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{"BILL_DB":str(Path(self.tmp.name)/"db.sqlite3"),"OPENAI_API_KEY":""})
        self.env.start()
        self.client=TestClient(app).__enter__()
    def tearDown(self):
        self.client.__exit__(None,None,None)
        self.env.stop()
        self.tmp.cleanup()
    def test_home_and_upload(self):
        self.assertEqual(self.client.get("/").status_code,200)
        self.assertEqual(self.client.post("/api/extract",files={"file":("a.pdf",pdf(),"application/pdf")}).status_code,503)
        self.assertEqual(self.client.post("/api/extract",files={"file":("a.jpg",pdf(),"application/pdf")}).status_code,415)
    def test_extraction_route(self):
        f=form_values(Extraction.model_validate(fake_extraction()),1)
        with patch("billapp.main.extract",return_value={**f,"metrics":None,"pages":1}):
            for name,data,mime in [("x.pdf",pdf(),"application/pdf"),("x.jpg",jpg(),"image/jpeg"),("x.png",png(),"image/png")]:
                r=self.client.post("/api/extract",files={"file":(name,data,mime)})
                self.assertEqual(r.status_code,200)
                self.assertEqual(r.json()["fields"]["supply_number"],"012345678039")
    def test_confirm_and_idempotency(self):
        body={"submission_id":str(uuid4()),"reviewed":True,"fields":EXAMPLE}
        self.assertEqual(self.client.post("/api/submit",json=dict(body,reviewed=False)).status_code,422)
        self.assertEqual(self.client.post("/api/submit",json={**body,"fields":dict(EXAMPLE,postal_code="0000")}).status_code,422)
        a=self.client.post("/api/submit",json=body)
        self.assertEqual(a.status_code,200)
        self.assertFalse(a.json()["duplicate"])
        self.assertTrue(self.client.post("/api/submit",json=body).json()["duplicate"])
        changed={**body,"fields":dict(EXAMPLE,address="ΟΔΟΣ 14")}
        self.assertEqual(self.client.post("/api/submit",json=changed).status_code,409)
    def test_cross_origin(self):
        self.assertEqual(self.client.post("/api/submit",headers={"Origin":"https://example.org"},json={}).status_code,403)
if __name__=="__main__":
    unittest.main()
