"""Execute only a sealed native tool call for its actual Mac chat ID."""
import argparse, json, os, sys
import domain as d

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser()
    p.add_argument("--state",required=True)
    p.add_argument("--thread")
    p.add_argument("mode",choices=["invoke","mcp"])
    p.add_argument("name",nargs="?")
    a=p.parse_args()
    root=d.state_root(a.state)
    if a.mode=="invoke":
        print(d.native_action(root,a.name,json.load(sys.stdin),a.thread))
        return
    tid=a.thread or os.environ.get("CODEX_THREAD_ID")
    if tid:
        d.uuid_name(tid)
    for line in sys.stdin:
        obj=json.loads(line)
        if "id" not in obj:
            continue
        try:
            method=obj.get("method")
            if method=="initialize":
                result={"protocolVersion":obj["params"]["protocolVersion"],"capabilities":{"tools":{}},"serverInfo":{"name":"carbon_workspace","version":"1.0.0"}}
            elif method=="tools/list":
                result={"tools":[{**t,"annotations":{"readOnlyHint":t["name"]=="review_changes","destructiveHint":False,"openWorldHint":False}} for t in d.REGISTRY["tools"]]}
            elif method=="tools/call":
                params=obj["params"]
                actual=(params.get("_meta") or {}).get("threadId")
                if tid and actual:
                    d.guard(actual==tid,"Native MCP chat mismatch")
                text=d.native_action(root,params["name"],params["arguments"],actual or tid)
                result={"content":[{"type":"text","text":text}]}
            elif method=="ping":
                result={}
            else:
                raise ValueError("Unknown method")
            reply={"id":obj["id"],"result":result,"jsonrpc":"2.0"}
        except (KeyError,TypeError,ValueError,OSError) as exc:
            reply={"id":obj["id"],"jsonrpc":"2.0","error":{"code":-32602,"message":str(exc)[:200]}}
        print(json.dumps(reply),flush=True)
if __name__=="__main__":
    main()
