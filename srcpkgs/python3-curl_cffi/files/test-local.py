from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from curl_cffi import Curl, requests


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")


curl = Curl()
try:
    assert b"BoringSSL" in curl.version(), curl.version()
    assert curl.impersonate("chrome154") == 0
finally:
    curl.close()

with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    worker = Thread(target=server.serve_forever)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/"
        with requests.Session(trust_env=False) as session:
            for profile in (None, "chrome154"):
                response = session.get(url, impersonate=profile, timeout=5)
                assert response.status_code == 200
                assert response.content == b"ok"
    finally:
        server.shutdown()
        worker.join()
