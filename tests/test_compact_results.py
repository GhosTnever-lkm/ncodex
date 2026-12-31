"""Opt-in catalogue/receipt tests; local synthetic responses only."""
from __future__ import annotations
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from core import compact_results as cr

SID1="0123456789abcdef0123456789abcdef"
SID2="abcdef0123456789abcdef0123456789"
CTX={"sid":SID1}
OPT={"ncodex_dedup":True}
ARG={"path":"src/example.py","limit":15}
TOOL={"name":"read_file",
      "description":"Read a precise bounded source range. "+("Extra optional explanation. "*50),
      "inputSchema":{"type":"object","properties":{
          "description":{"type":"string","description":"Actual argument named description"},
          "path":{"type":"string","description":"File path"},
          "nested":{"type":"array","items":{"oneOf":[{"type":"object","properties":{
               "title":{"const":{"description":"actual value","title":"value"},"title":"Explain"}},"required":["title"]},
               {"type":"integer","minimum":1,"maximum":3}]}},
          "mode":{"enum":["exact","summary"],"default":"exact","description":"Mode of operation"}},
          "required":["path"],"additionalProperties":False},
      "annotations":{"readOnlyHint":True,"destructiveHint":False,"title":"Read file"}}
def result(text="source example\n"*120):
    return {"content":[{"type":"text","text":text}],
            "structuredContent":{"ok":True,"error_code":None,"message":"completed","retryable":False,
                "outcome_unknown":False,"result_id":None},"isError":False}


class Compact(unittest.TestCase):
    def test_legacy_catalogue_unchanged(self):
        original=copy.deepcopy([TOOL])
        self.assertEqual(cr.catalogue([TOOL]),{"tools":original})
        self.assertEqual(cr.catalogue([TOOL],{"_meta":{"ncodex_compact":False}},compact_default=True),{"tools":original})
        self.assertEqual([TOOL],original)
    def test_schema_annotations_only(self):
        out=cr.catalogue([TOOL],{"_meta":{"ncodex_compact":True}})["tools"][0]
        schema=out["inputSchema"]
        self.assertIn("description", schema["properties"])
        self.assertEqual(schema["required"],["path"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["mode"]["enum"],["exact","summary"])
        self.assertEqual(schema["properties"]["mode"]["default"],"exact")
        nested=schema["properties"]["nested"]["items"]["oneOf"]
        self.assertEqual(nested[0]["properties"]["title"]["const"],{"description":"actual value","title":"value"})
        self.assertEqual(nested[1]["maximum"],3)
        self.assertTrue(out["annotations"]["readOnlyHint"])
        self.assertFalse(out["annotations"]["destructiveHint"])
        self.assertLess(len(json.dumps(out)),len(json.dumps(TOOL)))
        self.assertIn("description",TOOL["inputSchema"]["properties"]["path"])
    def test_full_active_schema_only(self):
        self.assertEqual(cr.full_schema([TOOL],"read_file"),TOOL)
        self.assertIsNone(cr.full_schema([TOOL],"run_command"))
    def test_opt_in_required(self):
        r=result()
        self.assertIs(cr.maybe_compact("read_file",ARG,CTX,r),r)
        self.assertIs(cr.maybe_compact("read_file",ARG,CTX,r,{"ncodex_dedup":"true"}),r)
    def test_same_fresh_result_receipt(self):
        r=result()
        first=cr.maybe_compact("read_file",ARG,CTX,r,OPT)
        receipt=first["structuredContent"]["result_receipt"]
        self.assertFalse(first["structuredContent"]["unchanged"])
        same=cr.maybe_compact("read_file",ARG,CTX,result(),dict(OPT,ncodex_previous_receipt=receipt))
        self.assertTrue(same["structuredContent"]["unchanged"])
        self.assertLess(len(json.dumps(same)),len(json.dumps(first))//2)
        full=cr.maybe_compact("read_file",ARG,CTX,result(),OPT)
        self.assertEqual(full["content"],r["content"])
        self.assertNotIn("result_receipt",r["structuredContent"])
    def test_changed_result_argument_identity_or_status(self):
        receipt=cr.maybe_compact("read_file",ARG,CTX,result(),OPT)["structuredContent"]["result_receipt"]
        meta=dict(OPT,ncodex_previous_receipt=receipt)
        changed_status=result();changed_status["structuredContent"]["message"]="new"
        for args,ctx,actual in [(ARG,CTX,result("new")),({**ARG,"limit":8},CTX,result()),(ARG,{"sid":SID2},result()),(ARG,CTX,changed_status)]:
            out=cr.maybe_compact("read_file",args,ctx,actual,meta)
            self.assertFalse(out["structuredContent"]["unchanged"])
            self.assertEqual(out["content"],actual["content"])
    def test_never_dedup_errors_images_notices_mutations_or_internal(self):
        r=result()
        err=result();err["isError"]=True
        unknown=result();unknown["structuredContent"]["outcome_unknown"]=True
        image=result();image["content"].append({"type":"image","data":"abc"})
        clipped=result();clipped["structuredContent"]["output_clipped"]=True
        for name,ctx,actual in [
            ("edit_file",CTX,r),("run_command",CTX,r),("read_file",{"sid":SID1,"no_result_dedup":True},r),
            ("read_file",{"internal":True,"sid":SID1},r),("read_file",{"sid":"invalid"},r),
            ("read_file",CTX,err),("read_file",CTX,unknown),("read_file",CTX,image),
            ("read_file",CTX,clipped),("read_file",CTX,result("[ncodex] URGENT LIVE MESSAGE")),
        ]:
            self.assertIs(cr.maybe_compact(name,ARG,ctx,actual,OPT),actual)

if __name__=="__main__":unittest.main()
