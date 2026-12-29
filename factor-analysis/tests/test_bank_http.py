from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from service import bank_archive, server


class BankHttpTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(server, "DATA", self.root))
        self.app = server.SpectrumHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.app.serve_forever, daemon=True).start()
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)

    def send(self, path, body=b"x", headers=None):
        with self.connection() as conn:
            conn.request("POST", "/api/portfolio" + path, body, headers or {"Content-Type":"text/csv"})
            result = conn.getresponse()
            return result.status, json.load(result)

    def connection(self):
        return closing(http.client.HTTPConnection(*self.app.server_address, timeout=5))

    @unittest.skipUnless(os.name == "posix", "Advisory directory cleanup requires POSIX locks")
    def test_cleanup_respects_live_lease_and_unrelated_paths(self):
        stale = self.root / (".cf-import-" + "a"*32 + "-abcdefgh")
        stale.mkdir()
        (stale / ".lease").touch()
        (stale / ".active").touch()
        saved = self.root / ("portfolio-" + "c"*32)
        saved.mkdir()
        with bank_archive.staging(self.root) as (active, leases):
            self.assertTrue(leases)
            bank_archive.clean_interrupted(self.root)
            self.assertTrue(active.exists())
            self.assertTrue(saved.exists())
            self.assertFalse(stale.exists())
        self.assertFalse(active.exists())

    def test_invalid_uploads_never_publish(self):
        for size, status in (("x",400), ("-1",400), ("0",413), ("1073741825",413)):
            response, _ = self.send("", headers={"Content-Type":"text/csv", "Content-Length":size})
            self.assertEqual(response,status)
        with patch.object(bank_archive, "MIN_FREE", 10**20):
            status, data = self.send("")
            self.assertEqual(status,400)
            self.assertIn("места",data["error"])
        self.assertFalse(server.WORKSPACE_WRITE.locked())
        self.assertFalse(list(self.root.iterdir()))

    def test_interrupted_upload_blocks_competing_write_and_cleans_up(self):
        with self.connection() as conn:
            conn.request("POST", "/api/portfolio", b"x", {"Content-Type":"text/csv", "Content-Length":"512"})
            for _ in range(100):
                if server.WORKSPACE_WRITE.locked():
                    break
                time.sleep(.01)
            self.assertEqual(self.send("")[0],409)
            token = "a"*32
            self.assertEqual(self.send(f"/{token}/delete", json.dumps({"confirm":token}),
                                       {"Content-Type":"application/json"})[0],409)
            conn.sock.shutdown(socket.SHUT_WR)
            self.assertEqual(conn.getresponse().status,400)
        self.assertFalse(server.WORKSPACE_WRITE.locked())
        self.assertFalse(list(self.root.iterdir()))

    def test_legacy_errors_and_confirmed_removal(self):
        token = "b"*32
        folder = self.root / ("portfolio-" + token)
        folder.mkdir()
        (folder / "portfolio.json").write_text('{"flowsOnly":true}')
        (folder / "errors.csv").write_bytes(b"deal_id,stage,error_code\n")
        with self.connection() as conn:
            conn.request("GET", f"/api/portfolio/{token}/errors.csv")
            self.assertEqual(conn.getresponse().read(),(folder / "errors.csv").read_bytes())
        headers = {"Content-Type":"application/json"}
        path = f"/{token}/delete"
        body = json.dumps({"confirm":token})
        self.assertEqual(self.send(path,"{}",headers)[0],400)
        with bank_archive.reading(self.root, token, export=True):
            self.assertEqual(self.send(path,body,headers)[0],409)
        self.assertEqual(self.send(path,body,headers)[0],200)
        self.assertEqual(self.send(path,body,headers)[0],404)
