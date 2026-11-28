"""Exercise one ordinary, anonymous consultation on the approved public synthetic stand."""
import json
from http.cookiejar import CookieJar
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4

ORIGIN = "https://theology-landlady-crazed.ngrok-free.dev"
REVISION = "synthetic-r610-evidence-v1-a"


def main():
    client = build_opener(HTTPCookieProcessor(CookieJar()))

    def request(path, *, data=None, method=None):
        raw = None if data is None else json.dumps(data).encode("utf-8")
        headers = {"Accept": "application/json,text/html", "User-Agent": "Softline-Jury-Check/1.0"}
        if raw is not None:
            headers.update({"Content-Type": "application/json", "Origin": ORIGIN})
        req = Request(ORIGIN + path, data=raw, headers=headers, method=method)
        with client.open(req, timeout=30) as response:
            assert response.status == 200, (path, response.status)
            return response.read(2_000_000)

    health = json.loads(request("/api/health"))
    assert health["catalog"]["revision"] == REVISION
    assert health["catalog"]["count"] == 5 and health["features"]["model"] is False
    assert b"<html" in request("/softline").lower()
    request("/api/softline/journal/bootstrap")
    session = str(uuid4())
    result = json.loads(request("/api/softline/consult", data={
        "session_id": session, "request_id": str(uuid4()), "message": "Какая версия у артикула DEMO-ORBIT?",
    }))
    assert "7.14" in str(result.get("answer", "")), "the visible answer must state the verified version"
    assert REVISION in json.dumps(result.get("sources", [])), "a source from the active revision is required"
    request("/api/softline/journal/sessions/" + session, method="DELETE")
    print("PASS. Public page, five synthetic offers, zero model access, version 7.14, source and private session erasure.")


if __name__ == "__main__":
    main()
