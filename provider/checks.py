"""Validate the supported, named independent test commands."""
import json, os, re, sys
from pathlib import Path

PYTHON_TEST = """import os, sys, unittest
sys.path.insert(0, os.getcwd())
suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:])
result = unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(0 if result.wasSuccessful() and result.testsRun > len(result.skipped) else 1)
"""


def test_command(row, argv):
    if (not isinstance(argv,list) or not 2<=len(argv)<=20 or any(not isinstance(arg,str)
            or not 0<len(arg)<=256 or "\x00" in arg for arg in argv)):
        raise ValueError("Provide a bounded, reviewed test argv")
    readonly = set(json.loads(row["original"])) - set(json.loads(row["writable"]))
    if argv[:4] == ["python3","-B","-m","unittest"]:
        modules = argv[4:]
        if modules[:1] in (["-q"],["-v"]):
            modules = modules[1:]
        if not modules or any(not re.fullmatch(r"(?:[A-Za-z_]\w*\.)*test_[A-Za-z0-9_]+", name, re.ASCII)
                              for name in modules):
            raise ValueError("Use explicit reviewed unittest modules")
        targets = [name.replace(".","/") + ".py" for name in modules]
        command = [sys.executable,"-I","-B","-c",PYTHON_TEST,*modules]
    elif argv[:2] == ["node","--test"]:
        targets = argv[2:]
        if not targets or any(not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:test|spec)\.js", t)
                              for t in targets):
            raise ValueError("Use explicit reviewed Node test files")
        from site_config import required_program
        command = [required_program("node"),"--test","--test-isolation=none",*targets]
    elif argv[:2] == ["flutter","test"]:
        targets = argv[3:] if argv[2:3] == ["--no-pub"] else argv[2:]
        if not targets or any(not re.fullmatch(r"test/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+_test\.dart", t)
                              for t in targets):
            raise ValueError("Use explicit reviewed Flutter tests under test/")
        command = [str(Path.home()/"Flutter/flutter/bin/flutter"),"test","--no-pub",*targets]
    else:
        raise ValueError("Unsupported native host test. Use the reviewed local workflow for other runners.")
    if any(t not in readonly for t in targets):
        raise ValueError("The independent host test must be a pre-existing, reviewed read-only selection file")
    if not os.access(command[0],os.X_OK):
        raise ValueError("The approved project test runner is unavailable")
    return command
