"""
AgentRouter Proxy — minimal reverse proxy for Railway.
Bypasses Alibaba Cloud WAF via codex_cli_rs User-Agent + acw_tc cookie refresh.
"""
import json, logging, os, threading, time
from http.server import HTTPServer, BaseHTTPRequestHandler
import httpx

HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))
UPSTREAM = os.getenv("UPSTREAM", "https://agentrouter.org")
UA = "codex_cli_rs/0.101.0"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("agentrouter-proxy")

acw_tc = ""
cookie_lock = threading.Lock()

def refresh_cookie():
    global acw_tc
    try:
        resp = httpx.get(UPSTREAM + "/", headers={"User-Agent": UA}, follow_redirects=True, timeout=15)
        for key, val in resp.cookies.items():
            if key == "acw_tc":
                with cookie_lock:
                    acw_tc = f"{key}={val}"
                log.info("cookie refreshed: %s", acw_tc[:20])
                return
        log.warning("acw_tc cookie not found")
    except Exception as e:
        log.error("cookie refresh failed: %s", e)

def cookie_worker():
    while True:
        refresh_cookie()
        time.sleep(900)

class ProxyHandler(BaseHTTPRequestHandler):
    def do_GET(self): self._proxy("GET")
    def do_POST(self): self._proxy("POST")
    def do_PUT(self): self._proxy("PUT")
    def do_DELETE(self): self._proxy("DELETE")
    def do_PATCH(self): self._proxy("PATCH")
    def do_OPTIONS(self): self._proxy("OPTIONS")
    def do_HEAD(self): self._proxy("HEAD")

    def _proxy(self, method):
        global acw_tc, cookie_lock
        path = self.path
        body = None
        content_len = int(self.headers.get("Content-Length", 0))
        if content_len > 0:
            body = self.rfile.read(content_len)

        headers = {"User-Agent": UA, "Origin": UPSTREAM, "Referer": UPSTREAM + "/"}
        for key, val in self.headers.items():
            lkey = key.lower()
            if lkey not in ("host", "content-length", "connection", "transfer-encoding", "user-agent"):
                headers[key] = val
        with cookie_lock:
            if acw_tc:
                headers["Cookie"] = acw_tc
        log.info("PROXY %s %s", method, self.path)
        
        try:
            with httpx.Client(timeout=300) as c:
                resp = c.request(method, UPSTREAM + path, headers=headers, content=body, follow_redirects=True)
            if resp.status_code == 401 and acw_tc:
                log.info("401, refreshing cookie...")
                refresh_cookie()
                with cookie_lock:
                    if acw_tc:
                        headers["Cookie"] = acw_tc
                with httpx.Client(timeout=300) as c2:
                    resp = c2.request(method, UPSTREAM + path, headers=headers, content=body, follow_redirects=True)
            for key, val in resp.cookies.items():
                if key == "acw_tc":
                    with cookie_lock:
                        acw_tc = f"{key}={val}"
            self.send_response(resp.status_code)
            for key, val in resp.headers.items():
                lkey = key.lower()
                if lkey not in ("content-encoding", "transfer-encoding", "connection", "set-cookie"):
                    self.send_header(key, val)
            if resp.content:
                self.send_header("Content-Length", str(len(resp.content)))
            self.end_headers()
            if resp.content:
                self.wfile.write(resp.content)
        except httpx.TimeoutException:
            self._error(504, "upstream timeout")
        except Exception as e:
            log.error("proxy error: %s", e, exc_info=True)
            self._error(502, f"proxy error: {e}")

    def _error(self, code, msg):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"error": msg}).encode())

    def log_message(self, fmt, *args):
        log.info("%s - %s", self.client_address[0], fmt % args)

if __name__ == "__main__":
    refresh_cookie()
    t = threading.Thread(target=cookie_worker, daemon=True)
    t.start()
    server = HTTPServer((HOST, PORT), ProxyHandler)
    log.info("Proxy running on http://%s:%s -> %s", HOST, PORT, UPSTREAM)
    server.serve_forever()
