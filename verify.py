"""Budget-free post-install readback. Never starts a chat, model call, or project-wide hook."""
from pathlib import Path
import json,os,sys
from urllib.parse import urlparse
from http.client import HTTPConnection
from contextlib import closing
sys.path.insert(0,str(Path(__file__).resolve().parent/"host"))
from catalog import desktop_projects,native_id_for
from launcher import DEFAULT_STATE,ENGINE
from mac_native import Native
from stock import endpoint_ready
from registration import tables
state=DEFAULT_STATE; settings=json.loads((state/"host.json").read_text());home=Path(settings["codex_home"]);code=Path(settings["provider_code"])
os.environ.update(CODEX_HOME=str(home),CODEX_SQLITE_HOME=settings["sqlite_home"])
projects=desktop_projects(home)
with closing(Native(code)) as native:
    cfg=native.call("config/read",{"includeLayers":False})["config"]
    endpoint_ready(state,cfg,code)
    prior=json.loads((state/"native-registration.json").read_text())["default_before"]
    from default_switch import LOCAL
    rec=LOCAL/"defaults-recovery.json"
    active=rec.is_file() and json.loads(rec.read_text()).get("phase")=="active"
    expected="carbon_mac" if active else prior
    assert (cfg.get("model_provider") or "openai")==expected
    if active: assert cfg.get("model")==ENGINE
    provider_models=native.call("model/list",{"modelProvider":"carbon_mac","limit":100})["data"]
    assert {m["model"] for m in provider_models}=={ENGINE}
    standard_models=native.call("model/list",{"modelProvider":"openai","limit":100})["data"]
    assert standard_models
    local=json.loads((state/"registration.json").read_text());addr=urlparse(local["base_url"])
    with closing(HTTPConnection("127.0.0.1",addr.port,timeout=4)) as cn:
        cn.request("GET","/v1/models",headers=local["http_headers"]);reply=cn.getresponse()
        assert reply.status==200 and json.loads(reply.read())["data"][0]["id"]==ENGINE

    ids=[native_id_for(native,v["roots"]) for v in projects.values()]
    resp=native.call("app/installed",{"forceRefresh":False})
    app_count=sum(x.get("callable") is True for x in resp["apps"])
    before=json.loads((state/"continuity.json").read_text()) if (state/"continuity.json").exists() else {}
    legacy=True
    if before.get("old_chat"):
        old=native.call("thread/read",{"threadId":before["old_chat"],"includeTurns":False})["thread"]
        legacy=(old["modelProvider"],old["model"])==(before["provider"],before["model"])
    data={"prior_provider":prior,"effective_provider":expected,"standard_model_choices":len(standard_models),"carbon_model_choices":len(provider_models),"old_chat_same_provider_and_model":legacy if before.get("old_chat") else "no baseline",
          "saved_local_projects":len(projects),"native_project_matches":sum(i is not None for i in ids),
          "issuer_authenticated_apps_callable":app_count,"native_mcp_allowed_tools":sorted(tables(cfg)[1]["enabled_tools"]),
          "configured_coordinator_model":ENGINE,"service_reports_model":json.loads((state/"registration.json").read_text())["model"],
          "fallback":"disabled by provider protocol; no inference in this verification"}
    assert data["native_mcp_allowed_tools"]==["apply_and_test","review_changes"]
    print(json.dumps(data,indent=2))
