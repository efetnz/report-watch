"""A local stand-in for the MicroStrategy, Power BI and Tableau APIs.

It answers with the same paths, headers and response shapes as the real services,
so the real connectors can run against it.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse
from xml.sax.saxutils import quoteattr

import pandas as pd

USER, PASSWORD, TOKEN = "demo", "demo-password", "demo-token"


@dataclass
class FakeReport:
    data: pd.DataFrame
    info: dict = field(default_factory=dict)  # refresh details, in the API's own format


class FakeBI:
    """Use as a context manager. `url` is the base address of all three services."""

    def __init__(self, reports: dict[str, FakeReport]):
        self.reports = reports
        self.requests: list[tuple[str, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.handle(self, "GET")

            def do_POST(self):
                outer.handle(self, "POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def handle(self, h: BaseHTTPRequestHandler, method: str) -> None:
        url = urlparse(h.path)
        path = [unquote(p) for p in url.path.strip("/").split("/")]
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = h.rfile.read(int(h.headers.get("Content-Length") or 0)).decode()
        self.requests.append((method, url.path))
        route = {"mstr": self._mstr, "pbi": self._pbi, "tableau": self._tableau}.get(path[0])
        try:
            status, headers, content = route(method, path[1:], query, body, h.headers)
        except KeyError:
            status, headers, content = 404, {}, '{"message": "Not found"}'
        data = content.encode("utf-8")
        h.send_response(status)
        for k, v in headers.items():
            h.send_header(k, v)
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    # MicroStrategy: /mstr/api/...
    def _mstr(self, method, path, query, body, headers):
        if path[:2] == ["api", "auth"]:
            if path[2] == "logout":
                return 204, {}, ""
            login = json.loads(body)
            if (login["username"], login["password"]) != (USER, PASSWORD):
                return 401, {}, '{"code": "ERR003", "message": "Login failure"}'
            return 204, {"X-MSTR-AuthToken": TOKEN, "Set-Cookie": "JSESSIONID=abc; Path=/"}, ""
        if headers.get("X-MSTR-AuthToken") != TOKEN or "JSESSIONID" not in (headers.get("Cookie") or ""):
            return 401, {}, '{"message": "Session expired"}'
        if path == ["api", "cubes"]:
            return 200, {}, json.dumps({"cubesInfos": [{"id": query["id"], **self.reports[query["id"]].info}]})
        report = self.reports[path[3]]
        if report.info.get("prompted"):
            return 200, {}, json.dumps({"instanceId": "i1", "status": 2})
        if method == "POST" and report.info.get("slow"):
            return 200, {}, json.dumps({"instanceId": "i1", "status": 3})
        return 200, {}, json.dumps(grid(report.data, int(query["offset"]), int(query["limit"])))

    # Power BI: /pbi/{tenant}/oauth2/... and /pbi/v1.0/myorg/groups/{g}/datasets/{d}/...
    def _pbi(self, method, path, query, body, headers):
        if path[1] == "oauth2":
            form = parse_qs(body)
            if form["client_secret"] != [PASSWORD] or form["grant_type"] != ["client_credentials"]:
                return 401, {}, '{"error": "invalid_client"}'
            return 200, {}, json.dumps({"token_type": "Bearer", "expires_in": 3599, "access_token": TOKEN})
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, {}, ""
        report = self.reports[path[5]]
        if path[6] == "refreshes":
            return 200, {}, json.dumps({"value": report.info["refreshes"]})
        frame = report.data.rename(columns=lambda c: f"Satis[{c}]")
        table = {"rows": json.loads(frame.to_json(orient="records", date_format="iso"))}
        if report.info.get("truncated"):
            table["error"] = {"code": "TooManyRows", "message": "More than 100000 rows in a query result"}
        return 200, {}, json.dumps({"results": [{"tables": [table]}]})

    # Tableau: /tableau/api/{version}/...
    def _tableau(self, method, path, query, body, headers):
        def xml(inner):
            return f'<?xml version="1.0" encoding="UTF-8"?><tsResponse xmlns="http://tableau.com/api">{inner}</tsResponse>'

        if path[2:] == ["auth", "signin"]:
            if f'personalAccessTokenSecret="{PASSWORD}"' not in body:
                return 401, {}, xml('<error code="401001"><summary>Signin Error</summary></error>')
            return 200, {}, xml(f'<credentials token="{TOKEN}"><site id="s1" contentUrl=""/><user id="u1"/></credentials>')
        if headers.get("X-Tableau-Auth") != TOKEN:
            return 401, {}, ""
        if path[2:] == ["auth", "signout"]:
            return 204, {}, ""
        if path[4] == "jobs":
            filters = dict(f.split(":eq:") for f in query["filter"].split(",") if ":eq:" in f)
            jobs = [j for r in self.reports.values() for j in r.info.get("jobs", ()) if j["title"] == filters["title"]]
            # The real list response has no title attribute either.
            tags = "".join(
                "<backgroundJob " + " ".join(f"{k}={quoteattr(v)}" for k, v in j.items() if k != "title") + "/>"
                for j in jobs)
            return 200, {}, xml(f"<backgroundJobs>{tags}</backgroundJobs>")
        return 200, {}, tableau_csv(self.reports[path[5]].data)


def _text_columns(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if not pd.api.types.is_numeric_dtype(df[c])]


def _as_text(series: pd.Series, fmt: str) -> pd.Series:
    return series.dt.strftime(fmt) if pd.api.types.is_datetime64_any_dtype(series) else series.astype(str)


def grid(df: pd.DataFrame, offset: int = 0, limit: int = 1000) -> dict:
    """The v2 grid format: rows point to positions in each attribute's element list."""
    attributes, headers = [], []
    for c in _text_columns(df):
        codes, labels = pd.factorize(_as_text(df[c], "%m/%d/%Y"))
        attributes.append({
            "name": c, "type": "attribute", "forms": [{"name": "ID"}],
            "elements": [{"id": f"h{i}", "formValues": [v]} for i, v in enumerate(labels)],
        })
        headers.append(codes[offset : offset + limit].tolist())
    metrics = [c for c in df.columns if c not in _text_columns(df)]
    page = df[metrics].iloc[offset : offset + limit]
    raw = [[None if pd.isna(v) else float(v) for v in row] for row in page.itertuples(index=False)]
    return {
        "instanceId": "i1",
        "status": 1,
        "definition": {"grid": {
            "crossTab": False,
            "metricsPosition": {"axis": "columns", "index": 0},
            "rows": attributes,
            "columns": [{"name": "Metrics", "type": "templateMetrics",
                         "elements": [{"name": m, "type": "metric"} for m in metrics]}],
        }},
        "data": {
            "paging": {"total": len(df), "current": len(page), "offset": offset, "limit": limit},
            "headers": {"rows": [list(r) for r in zip(*headers)], "columns": [list(range(len(metrics)))]},
            "metricValues": {"raw": raw},
        },
    }


def tableau_csv(df: pd.DataFrame) -> str:
    """Several measures come out in long form, with thousands separators."""
    keys = _text_columns(df)
    out = df.copy()
    for c in keys:
        out[c] = _as_text(out[c], "%m/%d/%Y")
    out = out.melt(id_vars=keys, var_name="Measure Names", value_name="Measure Values")
    out["Measure Values"] = out["Measure Values"].map(lambda v: "" if pd.isna(v) else f"{v:,.2f}")
    return out.to_csv(index=False)
