"""Small internal-SSD launchd entry. An unmounted development volume returns 503 without reading the request."""
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import os
import sys
from site_config import mounted, runtime_python, settings
from launch_socket import server

def ready(code,state):
    return (mounted(state, settings()["storage_mount"]) and code.is_file() and state.is_dir()
            and (state/"registration.json").is_file() and os.access(runtime_python(),os.X_OK))

class Unavailable(BaseHTTPRequestHandler):
    def log_message(self,*_):pass
    def reject(self):
        data=b'{"error":{"message":"Carbon is unavailable. Reconnect the storage selected at setup. You can use an existing Standard Codex chat in the meantime."}}'
        self.send_response(503);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(data)));self.send_header("Connection","close");self.end_headers();self.wfile.write(data)
    do_GET=do_POST=do_DELETE=reject

def main():
    code=Path(sys.argv[1]);state=Path(sys.argv[2]);port=int(sys.argv[3]);python=runtime_python()
    if ready(code,state):
        os.chdir(code.parent)
        # launchd has not handed the fd to this process yet.
        os.execv(python,[python,"-E","-s","-B",str(code),"serve","--state",str(state),"--require-saved-project","--launchd-socket","CarbonResponses"])
    with server(Unavailable,port,"CarbonResponses") as fallback:
        fallback.timeout=.5
        while not ready(code,state):fallback.handle_request()
    # Clean exit lets launchd supply the same listener to a new worker on demand.
if __name__=="__main__":main()
