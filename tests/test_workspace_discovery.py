import json
from pathlib import Path
import unittest
from unittest import mock
import uuid

import tempfile
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "provider")]
from site_config import volume_of

import domain as d
import scope
import workspace_discovery as discovery

class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory(prefix="carbon-source-check.")
        self.addCleanup(fixture.cleanup)
        root = Path(fixture.name).resolve()
        config = {"scratch": str(root), "scratch_mount": str(volume_of(root))}
        self.enterContext(mock.patch.object(scope, "settings", return_value=config))

    def test_read_only_intents(self):
        for text in ["Explain why the last change broke the preview.","How would you fix this?","Check why the fix failed.","Don’t make any changes. Fix ideas only.","Review this change.",
                     "Can you review the change?","Tell me how to implement it.","What capacity does it support?",
                     "Fix ideas only, without changing source.","Plan only: add a preview."]:
            with self.subTest(text=text):self.assertFalse(discovery.requests_edit(text))
    def test_edit_intents(self):
        for text in ["Can you fix the preview?","Find and fix the camera crash.","Please implement the guard.","Go ahead.","Please update it.",
                     "Fix the negative capacity and run its tests.","Explain the reason. Then please fix it."]:
            with self.subTest(text=text):self.assertTrue(discovery.requests_edit(text))
    def test_private_and_unsafe_paths(self):
        for name in ["private/design.py","node_modules/pkg/index.js","secret.py","../../outside.py",".env",
                     "client-data/work.py","exports/dump.sql"]:
            self.assertFalse(discovery.safe_name(name))
    def test_relative_imports(self):
        result=discovery.dependency_names("src/feature/controller.py",b"from .budget import ceil\nfrom .. import limits\n")
        self.assertTrue({"src/feature/budget.py","src/limits.py","src/__init__.py"}<=result)
    def test_nested_boundary(self):
        root=scope.private_directory("carbon-project-boundary")
        for path in ["components/media/controller","components/media/catalog","private/internal"]:
            p=root/path;p.mkdir(parents=True);scope.git(p,"init","-q")
        self.assertEqual(discovery.locate(root,"Update the controller",set()),root/"components/media/controller")
        self.assertIsNone(discovery.locate(root,"Update media",set()))
        self.assertIsNone(discovery.locate(root,"Change the controller",{root/"components/media/controller"}))


    def test_large_source_search_preimage_and_native_verify_dependencies(self):
        root=scope.private_directory("carbon-project-regressions")
        repo=root/"repo";repo.mkdir()
        scope.git(repo,"init","-q")
        (repo/".gitignore").write_text("force_included.py\n")
        long_source=("# normal source line\n"*18000)+"def apply_decoder_budget():\n    return 4\n"
        for name,content in {"component.py":long_source,"untouched.py":"CLEAN = True\n","force_included.py":"NEVER = 1\n",
            "repository_key.py":"api_key = 'EXAMPLE'\n","test_component.py":"from helper import LIMIT\n","helper.py":"LIMIT = 7\n"}.items():
            (repo/name).write_text(content)
        scope.git(repo,"add",".")
        scope.git(repo,"add","-f","force_included.py")
        scope.git(repo,"-c","user.email=local@tests.invalid","-c","user.name=Test","commit","-qm","fixture")
        (repo/"untouched.py").write_text("LOCAL = True\n")
        tid=str(uuid.uuid4())
        d.bind(root,tid,None,None,[],[],None)
        folder=root/"chats"/tid
        b=d.load(folder/"binding.json")
        b.update(discover=True,repo=str(repo),identity=scope.identity(repo,exact=True),
                 revision=scope.git(repo,"rev-parse","HEAD").decode().strip())
        d.dump(folder/"binding.json",b)
        with mock.patch.object(discovery,"rooted",return_value=(repo,set())):
            ranked=discovery.rank(b,folder,"decoder budget")
            self.assertEqual(ranked["matches"][0],"component.py")
            self.assertNotIn("force_included.py",ranked["matches"])
            for name in ["force_included.py","untouched.py","repository_key.py"]:
                with self.assertRaises(ValueError):discovery.enroll(folder,b,name)
            first=discovery.source(folder,b,"component.py")
            self.assertTrue(first["more"])
            found=discovery.source(folder,b,"component.py","apply_decoder_budget")
            self.assertIn("return 4",found["source"])
            discovery.choose_test(folder,b,["component.py"])
            self.assertEqual(b["test"][-1],"test_component")
            mirror=root/"mirror";mirror.mkdir()
            (mirror/"test_component.py").write_text((repo/"test_component.py").read_text())
            found=discovery.test_dependencies(folder,b,mirror)
            self.assertIn("helper.py",found)
            self.assertNotIn("helper.py",b["original"])
            self.assertEqual((mirror/"helper.py").read_text(),"LIMIT = 7\n")

    def test_unverified_native_integration_and_conflict(self):
        root=scope.private_directory("carbon-unverified-test")
        repo=root/"repo";repo.mkdir()
        source=repo/"example.swift"
        source.write_text("let cap = 1\n")
        scope.git(repo,"init","-q");scope.git(repo,"add",".")
        scope.git(repo,"-c","user.email=local@tests.invalid","-c","user.name=Test","commit","-qm","fixture")
        tid=str(uuid.uuid4());rev=scope.git(repo,"rev-parse","HEAD").decode().strip()
        d.bind(root,tid,str(repo),rev,[],["example.swift"],None)
        folder=root/"chats"/tid
        b=d.load(folder/"binding.json");b["discover"]=True;d.dump(folder/"binding.json",b)
        staged=Path(b["workspace"])/source.name
        staged.write_text("let cap = 2\n")
        row=d.row_for(b);current=scope.contents(row);patch=scope.make_patch(row,current)
        with mock.patch.object(discovery,"rooted",return_value=(repo,set())):
            source.write_text("let local = 9\n")
            with self.assertRaises(ValueError):d.apply_test(folder,b,current,patch,scope.digest(patch))
            self.assertEqual(source.read_text(),"let local = 9\n")
            source.write_text("let cap = 1\n")
            result=d.apply_test(folder,b,current,patch,scope.digest(patch))
        self.assertEqual(result["status"],"applied_unverified")
        self.assertFalse(result["verified"]);self.assertIsNone(result["test"])
        self.assertEqual(source.read_text(),staged.read_text())

    def test_native_access_profiles(self):
        import auto_admit,sqlite3
        root=scope.private_directory("carbon-file-policy")
        repo=root/"repo";repo.mkdir()
        (root/"require-saved-project").touch()
        d.dump(root/"host.json",{"sqlite_home":str(root)})
        tid=str(uuid.uuid4())
        with sqlite3.connect(root/"state_5.sqlite") as db:
            db.execute("create table threads(id,sandbox_policy,archived,cwd)")
            db.execute("insert into threads values (?,?,0,?)",(tid,json.dumps({"type":"disabled"}),str(repo)))
        self.assertTrue(auto_admit.file_checker(root,tid,writing=True)(repo/"source.py"))
        policy={"type":"managed","file_system":{"type":"restricted","entries":[
            {"path":{"type":"special","value":{"kind":"root"}},"access":"read"},
            {"path":{"type":"path","path":str(repo)},"access":"write"},
            {"path":{"type":"glob_pattern","pattern":"**/restricted/**"},"access":"deny"},
            {"path":{"type":"path","path":str(repo/"reviews")},"access":"read"}]}}
        with sqlite3.connect(root/"state_5.sqlite") as db:
            db.execute("update threads set sandbox_policy=?",(json.dumps(policy),))
        self.assertTrue(auto_admit.file_checker(root,tid,writing=True)(repo/"source.py"))
        self.assertFalse(auto_admit.file_checker(root,tid,writing=False)(repo/"restricted"/"source.py"))
        self.assertTrue(auto_admit.file_checker(root,tid,writing=False)(repo/"reviews"/"source.py"))
        self.assertFalse(auto_admit.file_checker(root,tid,writing=True)(repo/"reviews"/"source.py"))
if __name__=="__main__":unittest.main()
