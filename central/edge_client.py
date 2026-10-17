"""Central talking to an edge server: health probes for the admin lights, and forwarding
portal requests. The API key is added here, server-side, so it never reaches a browser.

Each call has its own short timeout, so one slow or dead server only affects requests
for that server.
"""

import requests

API_PORT = 5000          # edge control_api
WHEP_PORT = 8889         # mediamtx WebRTC
RTMP_PORT = 1935         # mediamtx RTMP ingest (OBS)


class EdgeUnreachable(Exception):
    pass


def default_url_for(ip, port):
    return f"http://{ip}:{port}"


class EdgeHttp:
    def __init__(self, session=None, url_for=default_url_for):
        self.session = session or requests.Session()
        self.url_for = url_for           # tests point this at local servers

    def status(self, ip, api_key, timeout=2.0):
        """The edge's /status (per-camera video/worker/remote lights), or None."""
        try:
            r = self.session.get(f"{self.url_for(ip, API_PORT)}/status",
                                 headers={"X-Api-Key": api_key}, timeout=timeout)
            return r.json() if r.status_code == 200 else None
        except (requests.RequestException, ValueError):
            return None

    def forward(self, method, ip, port, path, query, body, content_type, api_key, timeout):
        """Returns (status_code, content_type, body_bytes). Raises EdgeUnreachable."""
        params = [(k, v) for k, v in query if k.lower() != "apikey"]   # never pass a browser's key on
        headers = {"X-Api-Key": api_key}
        if content_type:
            headers["Content-Type"] = content_type
        try:
            r = self.session.request(method, f"{self.url_for(ip, port)}/{path}", params=params,
                                     data=body if method != "GET" else None, headers=headers,
                                     timeout=timeout)
        except requests.RequestException as e:
            raise EdgeUnreachable(str(e)) from e
        return r.status_code, r.headers.get("Content-Type", "application/json"), r.content
