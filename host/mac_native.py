"""Small app-server client for the installed Mac binary. Never log raw inputs or credentials."""
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

from site_config import codex_cli


class Native:
    def __init__(self, cwd, env=None, overrides=()):
        environ = dict(os.environ if env is None else env)
        for key in ("CODEX_THREAD_ID", "CODEX_TURN_ID", "CODEX_CONVERSATION_ID", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE"):
            environ.pop(key, None)
        self.proc = subprocess.Popen([str(codex_cli()), "app-server", "--listen", "stdio://", *overrides], cwd=cwd, env=environ,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.inbox = queue.Queue()
        self.seq = 0
        self.queued = []
        self.on_request = self.refuse
        threading.Thread(target=self._reader, daemon=True).start()
        try:
            self.call("initialize", {"clientInfo":{"name":"carbon_mac_projects","version":"1"},
                                     "capabilities":{"experimentalApi": True}})
            self.send({"method":"initialized","params":{}})
        except BaseException:
            self.close()
            raise

    def _reader(self):
        try:
            for line in self.proc.stdout:
                self.inbox.put(json.loads(line))
        finally:
            self.inbox.put(None)

    def send(self, message):
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def refuse(self, item):
        self.send({"id":item["id"],"error":{"code":-32601,"message":"This client only handles scoped Carbon workspace tools."}})

    def read(self, timeout):
        item = self.inbox.get(timeout=timeout)
        if item is None:
            raise RuntimeError("The native Codex host disconnected.")
        return item

    def call(self, method, params, timeout=60):
        self.seq += 1
        seq = self.seq
        self.send({"id":seq,"method":method,"params":params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = self.read(max(.1, deadline - time.monotonic()))
            if "id" in message and "method" in message:
                self.on_request(message)
            elif message.get("id") == seq:
                if "error" in message:
                    error = message["error"]
                    # Named errors are useful; config writes can quote secret data.
                    detail = "Configuration update failed" if method.startswith("config/") else error.get("message", "Request failed")[:220]
                    raise RuntimeError(f"{method}: {detail}")
                return message["result"]
            elif "method" in message:
                self.queued.append(message)
        raise TimeoutError(method)

    def next_event(self, timeout=30):
        return self.queued.pop(0) if self.queued else self.read(timeout)

    def close(self):
        for stream in (self.proc.stdin,):
            if stream:
                try: stream.close()
                except OSError: pass
        try: self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try: self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired: self.proc.kill(); self.proc.wait()
