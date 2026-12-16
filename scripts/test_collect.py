#!/usr/bin/env python3
"""Offline tests for collect.py (BUILD-SPEC.md, "Tests"). Standard library only.

    python3 scripts/test_collect.py          (Python 3.12 or newer)

A local server plays the three store sites (Shufersal's list and file links, the shared portal
with its sign-in, Carrefour's page) from trimmed copies of the 15 December 2026 files in
fixtures/2026-12-15/, so the real download code runs. Nothing leaves this computer, and nothing
is written outside temporary folders. Test names carry the spec's test numbers.
"""
import gzip
import http.server
import warnings
import importlib
import io
import json
import os
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import zipfile
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(HERE, "collect.py")
FIX = os.path.join(HERE, "fixtures", "2026-12-15")
TODAY = "2026-12-15"
CHAIN_USER = {"7290873255550": "TivTaam", "7290492000005": "doralon", "7290058140886": "RamiLevi"}
NAME_RE = re.compile(r"(?i)^(pricefull|price|promofull|promo)(\d{13})-(.*)$")


def fixture_names():
    return sorted(f[:-len(".xml.gz")] for f in os.listdir(FIX) if f.endswith(".xml.gz"))


def fixture_text(base):
    return gzip.open(os.path.join(FIX, base + ".xml.gz")).read().decode("utf-8")


def parts(base):
    m = NAME_RE.match(base)
    p = m.group(3).split("-")
    store = p[1] if len(p) == 4 else p[0]
    return m.group(1).lower(), m.group(2), int(store), re.sub(r"\D", "", "".join(p[2:] if len(p) == 4 else p[1:]))


# ---------------------------------------------------------------- the fake store sites
class State:
    scenario = set()
    expired = set()
    sessions = {}
    hits = Counter()


def gz(data):
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as g:
        g.write(data)
    return buf.getvalue()


def served_bytes(base):
    with open(os.path.join(FIX, base + ".xml.gz"), "rb") as fh:
        raw = fh.read()
    if "no_desc_tt" in State.scenario and base.startswith("PriceFull7290873255550"):
        t = gzip.decompress(raw).decode()
        raw = gz(re.sub(r"<ManufactureItemDescription>.*?</ManufactureItemDescription>|<ManufactureItemDescription\s*/>", "", t).encode())
    if base.startswith("pricefull7290058140886"):            # Rami Levy: a ZIP archive named .gz (rule 24)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("../../outside-the-folder.xml", gzip.decompress(raw))   # a hostile member name
        raw = buf.getvalue()
    return raw


def portal_names(user):
    chain = next(c for c, u in CHAIN_USER.items() if u == user)
    names = []
    for b in fixture_names():
        typ, ch, store, ts = parts(b)
        if ch != chain:
            continue
        if "ampm_until_09" in State.scenario and user == "doralon" and typ == "price" and ts > "20261215090016":
            continue
        if "branch732" in State.scenario and user == "RamiLevi":
            m = re.match(r"(?i)(pricefull|price|promofull|promo)7290058140886-039-(\d{8})(\d{4})", b)
            b = f"{m.group(1)}7290058140886-001-732-{m.group(2)}-{m.group(3)}00"
        names.append(b + ".gz")
    if user == "RamiLevi" and "branch732" not in State.scenario:
        names.append("pricefull7290058140886-039-202612140521.gz")     # an older day, listed last
    return list(reversed(names))


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body=b"", ctype="text/html; charset=utf-8", headers=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def form(self):
        n = int(self.headers.get("Content-Length") or 0)
        return dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))

    def session(self):
        m = re.search(r"sess=(\w+)", self.headers.get("Cookie", ""))
        return State.sessions.get(m.group(1)) if m else None

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        State.hits[u.path] += 1
        if u.path == "/shufersal/FileObject/UpdateCategory":
            typ = {"1": "price", "2": "pricefull", "3": "promo", "4": "promofull"}[q["catID"]]
            rows = [b for b in fixture_names() if parts(b)[0] == typ and parts(b)[1] == "7290027600007" and parts(b)[2] == int(q["storeId"])]
            rows = sorted(rows, key=lambda b: parts(b)[3])[-1:]
            State.hits["token"] += 1
            tr = "".join(f'<tr class="webgrid-row-style"><td><a href="https://pricesprodpublic.blob.core.windows.net/{typ}/{b}.gz?sig=T{State.hits["token"]}&amp;sp=r" target="_blank">download</a></td>'
                         f"<td>12/15/2026 3:00:00 AM</td><td>1 KB</td><td>GZ</td><td>{typ}</td><td>{q['storeId']} - branch</td><td>{b}</td><td>1</td></tr>" for b in rows)
            return self.send(200, f"<html><table><tbody>{tr}</tbody></table></html>".encode())
        if u.path.startswith("/blob/"):
            base = u.path.rsplit("/", 1)[-1][:-3]
            if "expire_first" in State.scenario and base not in State.expired:
                State.expired.add(base)
                return self.send(403, b"AuthenticationFailed: Signed expiry time has passed")
            return self.send(200, served_bytes(base), "application/octet-stream")
        if u.path == "/portal/login":
            meta = "" if "no_token" in State.scenario else '<meta name="csrftoken" content="LOGIN-TOKEN">'
            return self.send(200, f"<html><head>{meta}</head><body>sign in</body></html>".encode(), headers=[("Set-Cookie", "sess=anon; Path=/")])
        if u.path == "/portal/file":
            user = self.session()
            if not user:
                return self.send(302, headers=[("Location", "/portal/login")])
            return self.send(200, b'<html><head><meta name="csrftoken" content="FILE-TOKEN"></head></html>')
        if u.path.startswith("/portal/file/d/"):
            user = self.session()
            name = urllib.parse.unquote(u.path.rsplit("/", 1)[-1])
            if not user:
                return self.send(302, headers=[("Location", "/portal/login")])
            if "refuse_doralon" in State.scenario and user == "doralon":
                return self.send(500, b"Internal Server Error")
            if "refuse_tivtaam_403" in State.scenario and user == "TivTaam":
                return self.send(403, b"Forbidden")
            base = name[:-3]
            if not os.path.exists(os.path.join(FIX, base + ".xml.gz")):
                return self.send(404, b"not found")
            return self.send(200, served_bytes(base), "application/octet-stream")
        if u.path in ("/carrefour", "/carrefour/"):
            names = [b + ".gz" for b in fixture_names() if parts(b)[1] == "7290055700007"] + ["PriceFull7290055700007-001-470-20261215-121011.gz"]
            files = json.dumps([dict(name=n, size=1, modified="12:00 15-12-2026") for n in names])
            return self.send(200, f"<script>const path = '20261215'; const files = {files};</script>".encode())
        if u.path.startswith("/carrefour/20261215/"):
            base = u.path.rsplit("/", 1)[-1][:-3]
            if not os.path.exists(os.path.join(FIX, base + ".xml.gz")):
                return self.send(404, b"not found")
            return self.send(200, served_bytes(base), "application/octet-stream")
        return self.send(404, b"not found")

    def do_POST(self):
        u = urllib.parse.urlsplit(self.path)
        f = self.form()
        if u.path == "/portal/login/user":
            if "reject_signin" in State.scenario or f.get("csrftoken") != "LOGIN-TOKEN" or f.get("username") not in CHAIN_USER.values():
                return self.send(200, b"<html>sign in again</html>")
            sid = f"s{len(State.sessions) + 1}"
            State.sessions[sid] = f["username"]
            return self.send(302, headers=[("Location", "/portal/file"), ("Set-Cookie", f"sess={sid}; Path=/")])
        if u.path == "/portal/file/json/dir":
            user = self.session()
            if not user or f.get("csrftoken") != "FILE-TOKEN":
                return self.send(302, headers=[("Location", "/portal/login")])
            rows = [dict(fname=n, typeLabel="gz", size=1, ftime="12/15/2026 00:48") for n in portal_names(user)]
            return self.send(200, json.dumps(dict(sEcho=1, aaData=rows)).encode(), "application/json")
        return self.send(404, b"not found")


class Proxy(socketserver.BaseRequestHandler):
    """An allowlist proxy that refuses every tunnel."""

    def handle(self):
        self.request.recv(65536)
        self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")


class TServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class TProxy(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True


# ---------------------------------------------------------------- running the script
G = {}


def env(extra=None, data=None, products=None, stores=None):
    e = {k: v for k, v in os.environ.items() if not re.match(r"(?i)^(https?|all|no)_proxy$", k) and not k.startswith("GROCERY_COMPARE")}
    base = f"http://127.0.0.1:{G['port']}"
    e.update(GROCERY_COMPARE_TODAY=TODAY, GROCERY_COMPARE_RETRY_WAIT="0", GROCERY_COMPARE_STORES=stores or G["stores"],
             GROCERY_COMPARE_PRODUCTS=products or G["products"], NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost",
             GROCERY_COMPARE_URL_MAP=json.dumps({"https://prices.shufersal.co.il": base + "/shufersal",
                                                 "https://pricesprodpublic.blob.core.windows.net": base + "/blob",
                                                 "https://url.publishedprices.co.il": base + "/portal",
                                                 "https://prices.carrefour.co.il": base + "/carrefour"}))
    if data:
        e["GROCERY_COMPARE_WORK"] = data
    e.update(extra or {})
    return e


def run(*args, data=None, extra=None, products=None, stores=None, script=SCRIPT):
    p = subprocess.run([sys.executable, "-I", script, *args], capture_output=True, text=True, timeout=600,
                       env=env(extra, data or G["data"], products, stores))
    try:
        j = json.loads(p.stdout)
    except ValueError:
        j = None
    return p.returncode, p.stdout, p.stderr, j


def jrun(*args, **kw):
    code, out, err, j = run(*args, **kw)
    if j is None:
        raise AssertionError(f"no JSON from {args}: exit {code}\n{out[:800]}\n{err[-1500:]}")
    return code, j, err


def tmpdir(name):
    d = os.path.join(G["tmp"], name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    return d


def jload(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def jdump(obj, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)


def setUpModule():
    warnings.simplefilter("ignore", ResourceWarning)
    G["tmp"] = tempfile.mkdtemp(prefix="gc-test-")
    srv = TServer(("127.0.0.1", 0), Handler)
    G["port"] = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    prx = TProxy(("127.0.0.1", 0), Proxy)
    G["proxy"] = prx.server_address[1]
    threading.Thread(target=prx.serve_forever, daemon=True).start()
    G["srv"], G["prx"] = srv, prx
    cfg = jload(os.path.join(ROOT, "stores.json"))
    for s in cfg["stores"]:      # the fixtures are trimmed: expected counts follow them
        s["expected_products"] = None
    G["stores"] = os.path.join(G["tmp"], "stores.json")
    jdump(cfg, G["stores"])
    G["products"] = os.path.join(G["tmp"], "products.json")
    shutil.copy(os.path.join(ROOT, "products.json"), G["products"])
    G["data"] = tmpdir("data")
    G["snapshot"] = snapshot_repo()
    code, out, err, j = run("update")
    G["update"] = (code, j, err)
    os.environ.update(GROCERY_COMPARE_STORES=G["stores"], GROCERY_COMPARE_PRODUCTS=G["products"], GROCERY_COMPARE_TODAY=TODAY)
    sys.path.insert(0, HERE)
    G["mod"] = importlib.import_module("collect")


def tearDownModule():
    G["srv"].shutdown()
    G["prx"].shutdown()
    shutil.rmtree(G["tmp"], ignore_errors=True)


def snapshot_repo():
    snap = {}
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in (".git", "__pycache__")]
        for f in files:
            p = os.path.join(d, f)
            snap[p] = os.path.getmtime(p)
    return snap


def basket_text(*args, full=True, **kw):
    """basket's text; full=True adds --full (the table and every upkeep row), as the older tests read them."""
    code, out, err, _ = run("basket", *args, *(["--full"] if full else []), **kw)
    if code != 0:
        raise AssertionError(f"basket failed: {code}\n{out[:500]}\n{err[-1500:]}")
    G["basket_err"] = err                      # the count line is on standard error only
    return out


def line_block(text, line):
    m = re.search(rf"^== {re.escape(line)} = .*?(?=^== |^DOUBTS|^DEALS)", text, re.S | re.M)
    return m.group(0)


# ---------------------------------------------------------------- tests
class Update(unittest.TestCase):
    def st(self, sid):
        return G["update"][1]["stores"][sid]

    def test_00_update_ran(self):
        code, j, err = G["update"]
        self.assertEqual(code, 0, err[-2000:])          # Shufersal 11 is PARTIAL: usable, so exit 0 with the status printed
        self.assertEqual(set(j["stores"]), {"shufersal", "shufersal_online", "tivtaam", "ampm", "ramilevy_online"})
        for sid, s in j["stores"].items():
            self.assertIn(s["status"], ("OK", "PARTIAL"), (sid, s["reasons"]))
            self.assertGreater(s["product_count"], 500)
        lines = err.strip().splitlines()
        self.assertRegex(lines[-1], r"^count: 5 stores")
        for short in ("SH", "SO", "TT", "AM", "RL"):                   # one summary line per store
            self.assertEqual(len([x for x in lines if x.startswith(short + " ")]), 1, short)

    def test_01_ampm_cucumber_change_files(self):
        _, j, _ = jrun("barcode", "40363", "--store", "AM")
        self.assertEqual(j["products"][0]["shelf_price"], 15.9)
        self.assertGreaterEqual(self.st("ampm")["as_of"], "2026-12-15T10:09")

    def test_02_rami_levy_change_files(self):
        self.assertEqual(self.st("ramilevy_online")["changed_products"], 439)
        self.assertEqual(len(self.st("ramilevy_online")["change_files"]), 10)

    def test_03_shufersal_change_files_may_be_missing(self):
        s = self.st("shufersal")
        self.assertEqual(s["status"], "PARTIAL")
        self.assertTrue(any("change files may be missing" in r for r in s["reasons"]), s["reasons"])

    def test_04_shufersal_link_expired(self):
        State.scenario = {"expire_first"}
        State.expired = set()
        try:
            code, j, err = jrun("update", "--store", "SH", data=tmpdir("expired"))
        finally:
            State.scenario = set()
        s = j["stores"]["shufersal"]
        self.assertNotEqual(s["status"], "FAILED", s["reasons"])
        self.assertTrue(any("trying again" in x for x in s["log"]), s["log"])
        self.assertEqual(s["product_count"], self.st("shufersal")["product_count"])

    def test_05_coupon_deals(self):
        for sid, base_re in (("shufersal", "PromoFull7290027600007-001-011"), ("tivtaam", "PromoFull7290873255550"), ("ampm", "PromoFull7290492000005")):
            base = next(b for b in fixture_names() if b.startswith(base_re))
            raw = re.findall(r"<Promotion>.*?</Promotion>", fixture_text(base), re.S)
            want = sum(1 for b in raw if "<AdditionalIsCoupon>1<" in b or re.search(r"<PromotionDescription>[^<]*(קופון|קופ\.)", b))
            changes = [b for b in fixture_names() if b.startswith(base_re.replace("PromoFull", "Promo"))]
            self.assertEqual(self.st(sid)["deal_counts"]["coupon"], want, sid) if not changes else self.assertGreaterEqual(self.st(sid)["deal_counts"]["coupon"], want)
        _, j, _ = jrun("deals", "--id", "4046692", "--store", "SH")
        self.assertTrue(j["deals"][0]["coupon"])
        self.assertIn("field", j["deals"][0]["coupon_reason"])

    def test_06_big_deal_whole(self):
        _, j, _ = jrun("deals", "--id", "4334943", "--store", "SO")
        self.assertEqual(j["deals"][0]["product_count"], 14893)
        self.assertEqual(self.st("shufersal_online")["deal_counts"]["over_1500_products"], 1)

    def test_07_two_group_deal(self):
        _, j, _ = jrun("deals", "--id", "4046692", "--store", "SH")
        d = j["deals"][0]
        self.assertEqual(d["group_count"], 2)
        self.assertTrue(all(g["items"] for g in d["groups"]))

    def test_08_short_names_and_description(self):
        for sid, prefix in (("SH", "PriceFull7290027600007-001-011"), ("SO", "PriceFull7290027600007-002"), ("TT", "PriceFull7290873255550"), ("AM", "PriceFull7290492000005")):
            t = fixture_text(next(b for b in fixture_names() if b.startswith(prefix)))
            pick = None
            for blk in re.findall(r"<Item>.*?</Item>", t, re.S):
                name = re.search(r"<ItemName>([^<]*)", blk).group(1)
                desc = (re.search(r"<ManufactureItemDescription>([^<]*)", blk) or [None, ""])[1] if "<ManufactureItemDescription>" in blk else ""
                words = [w for w in re.findall(r"[א-ת]{5,}", desc) if w not in name]
                if words:
                    pick = (re.search(r"<ItemCode>([^<]*)", blk).group(1), words[0])
                    break
            self.assertIsNotNone(pick, sid)
            _, j, _ = jrun("search", pick[1], "--store", sid)
            self.assertIn(pick[0], [p["barcode"] for p in j["products"]], (sid, pick))
        _, j, _ = jrun("barcode", "7290019712176", "--store", "RL")
        self.assertTrue(j["products"][0]["description"])

    def test_09_newer_file_rebuilds(self):
        d = tmpdir("cache")
        State.scenario = {"ampm_until_09"}
        try:
            jrun("update", "--store", "AM", data=d)
            _, j1, _ = jrun("barcode", "40363", "--store", "AM", data=d)
        finally:
            State.scenario = set()
        jrun("update", "--store", "AM", data=d)
        _, j2, _ = jrun("barcode", "40363", "--store", "AM", data=d)
        self.assertEqual(j1["products"][0]["shelf_price"], 13.9)
        self.assertEqual(j2["products"][0]["shelf_price"], 15.9)

    def test_10_reward_meaning(self):
        _, j, _ = jrun("deals", "--id", "910371525", "910371250", "--store", "RL")
        by = {d["id"]: d for d in j["deals"]}
        row = by["910371525"]["groups"][0]["items"][0]
        self.assertEqual((row["discounted_price"], row["discounted_unit_price"]), ("45", "22.5"))
        self.assertTrue(row["reward_meaning"].startswith("price for the minimum quantity"))
        row = by["910371250"]["groups"][0]["items"][0]
        self.assertEqual(row["discounted_price"], "0")
        self.assertEqual(num(row["discount_rate"]), 20)
        self.assertTrue(row["reward_meaning"].startswith("percent off"))

    def test_11_12_text_against_fields_and_shelf(self):
        _, j, _ = jrun("deals", "--id", "4720421", "--store", "SH")
        d = j["deals"][0]
        self.assertIn("120", d["text"])
        row = d["groups"][0]["items"][0]
        self.assertEqual((num(row["min_qty"]), num(row["discounted_price"])), (1.5, 90.0))
        _, j, _ = jrun("deals", "--id", "4720461", "--store", "SO")
        rows = {r["barcode"]: r for r in j["deals"][0]["groups"][0]["items"]}
        self.assertEqual(rows["7290000971230"]["shelf_price"], 59.9)

    def test_13_header_mismatch_carrefour(self):
        code, j, _ = jrun("update", "--store", "carrefour", data=tmpdir("carrefour"))
        s = j["stores"]["carrefour"]
        self.assertEqual(s["status"], "PARTIAL")
        self.assertTrue(any("530" in r and "471" in r for r in s["reasons"]), s["reasons"])
        d = os.path.join(G["tmp"], "carrefour")          # a later update of another store keeps Carrefour's status
        code, j, err = jrun("update", "--store", "TT", data=d)
        self.assertEqual(set(j["stores"]), {"tivtaam", "carrefour"})
        self.assertIn("(earlier today)", err)
        _, j, _ = jrun("barcode", "7290000041445", data=d)
        self.assertIn("carrefour", j["stores"])

    def test_14_56_file_names_zip_newest(self):
        s = self.st("ramilevy_online")
        self.assertEqual(s["full_files"][0], "pricefull7290058140886-039-202612150521.gz")
        self.assertEqual(s["status"], "OK")
        self.assertFalse(os.path.exists(os.path.join(G["data"], "outside-the-folder.xml")))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(G["data"]), "outside-the-folder.xml")))

    def test_15_units(self):
        m = G["mod"]
        t = fixture_text(next(b for b in fixture_names() if b.startswith("pricefull7290058140886")))
        code = next(re.search(r"<ItemCode>([^<]*)", b).group(1) for b in re.findall(r"<Item>.*?</Item>", t, re.S)
                    if "<UnitQty>גרם</UnitQty>" in b and re.search(r"<Quantity>500(\.0+)?</Quantity>", b) and "<bIsWeighted>0" in b)
        _, j, _ = jrun("barcode", code, "--store", "RL")
        p = j["products"][0]
        self.assertAlmostEqual(p["price_per"], p["shelf_price"] * 2, places=2)
        self.assertEqual(p["price_per_basis"], "per kilo")
        self.assertIn("file_unit_price_differs", p["unit_flags"])
        r = m.unit_calc(dict(unit="גרם", quantity="0", shelf_price=5.0, sold_by_weight=False, file_unit_of_measure="", file_unit_price=""))
        self.assertIn("zero_quantity", r["unit_flags"])

    def test_16_unknown_values_counted(self):
        s = self.st("tivtaam")
        self.assertEqual(s["status"], "OK")
        self.assertGreater(s["unknown_value_count"], 0)
        m = G["mod"]
        deals = {"1": dict(club_ids=[], groups=[dict(discount_type="", items=[dict(reward_type="99")])])}
        unk, n = m.unknowns(m.SID["tivtaam"], {}, deals)
        self.assertEqual((unk["reward_type"], n), ({"99": 1}, 1))

    def test_17_one_store_refused(self):
        State.scenario = {"refuse_doralon"}
        try:
            code, j, _ = jrun("update", "--store", "TT", "AM", data=tmpdir("refused"))
        finally:
            State.scenario = set()
        self.assertEqual(code, 1)
        self.assertEqual(j["stores"]["ampm"]["status"], "FAILED")
        self.assertIn("HTTP 500", j["stores"]["ampm"]["reasons"][0])
        self.assertEqual(j["stores"]["tivtaam"]["status"], "OK")

    def test_18_count_drop(self):
        cfg = jload(G["stores"])
        n = self.st("tivtaam")["product_count"]
        for s in cfg["stores"]:
            if s["id"] == "tivtaam":
                s["expected_products"] = int(n / 0.8)
        p = os.path.join(G["tmp"], "stores-drop.json")
        jdump(cfg, p)
        _, j, _ = jrun("update", "--store", "TT", data=tmpdir("drop"), stores=p)
        s = j["stores"]["tivtaam"]
        self.assertEqual(s["status"], "PARTIAL")
        self.assertTrue(any(str(n) in r and str(int(n / 0.8)) in r for r in s["reasons"]), s["reasons"])

    def test_23_empty_field(self):
        State.scenario = {"no_desc_tt"}
        try:
            _, j, _ = jrun("update", "--store", "TT", data=tmpdir("nodesc"))
        finally:
            State.scenario = set()
        s = j["stores"]["tivtaam"]
        self.assertEqual(s["status"], "PARTIAL")
        self.assertIn("field empty for the whole store: description", s["reasons"])

    def test_41_branch_not_subchain(self):
        m = G["mod"]
        p = m.parse_name("PriceFull7290058140886-001-732-20261215-052100.gz")
        self.assertEqual((p["sub"], p["store"]), ("001", "732"))
        State.scenario = {"branch732"}
        try:
            code, j, _ = jrun("update", "--store", "RL", data=tmpdir("b732"))
        finally:
            State.scenario = set()
        self.assertEqual(j["stores"]["ramilevy_online"]["status"], "FAILED")

    def test_54_blocked_host(self):
        code, out, err, j = run("update", "--store", "TT", "SH", data=tmpdir("blocked"),
                                extra={"https_proxy": f"http://127.0.0.1:{G['proxy']}", "GROCERY_COMPARE_URL_MAP": json.dumps(
                                    {"https://prices.shufersal.co.il": f"http://127.0.0.1:{G['port']}/shufersal",
                                     "https://pricesprodpublic.blob.core.windows.net": f"http://127.0.0.1:{G['port']}/blob"})})
        self.assertEqual(code, 4, err)
        self.assertEqual(j["blocked"]["hosts"], ["url.publishedprices.co.il"])
        for h in ("prices.shufersal.co.il", "pricesprodpublic.blob.core.windows.net", "url.publishedprices.co.il"):
            self.assertIn(h, j["blocked"]["message"])
        self.assertEqual(j["stores"]["tivtaam"]["status"], "BLOCKED")
        self.assertNotEqual(j["stores"]["shufersal"]["status"], "FAILED")
        State.scenario = {"refuse_tivtaam_403"}      # a store's own 403 stays a store failure
        try:
            code, j, _ = jrun("update", "--store", "TT", data=tmpdir("store403"))
        finally:
            State.scenario = set()
        self.assertEqual((code, j["stores"]["tivtaam"]["status"]), (1, "FAILED"))
        self.assertIn("HTTP 403", j["stores"]["tivtaam"]["reasons"][0])

    def test_55_portal_sign_in(self):
        for sc in ("reject_signin", "no_token"):
            State.scenario = {sc}
            try:
                _, j, _ = jrun("update", "--store", "AM", data=tmpdir("signin"))
            finally:
                State.scenario = set()
            s = j["stores"]["ampm"]
            self.assertEqual(s["status"], "FAILED")
            self.assertIn("not signed in", s["reasons"][0])

    def test_53_empty_disk_and_fresh_copy(self):
        skill = tmpdir("fresh-skill")
        os.makedirs(os.path.join(skill, "scripts"))
        shutil.copy(SCRIPT, os.path.join(skill, "scripts", "collect.py"))
        shutil.copy(os.path.join(ROOT, "products.json"), skill)
        shutil.copy(G["stores"], os.path.join(skill, "stores.json"))
        tmp = tmpdir("system-tmp")
        e = {"TMPDIR": tmp}
        script = os.path.join(skill, "scripts", "collect.py")
        p = subprocess.run([sys.executable, "-I", script, "update", "--store", "TT"], capture_output=True, text=True,
                           env={k: v for k, v in env(e).items() if k not in ("GROCERY_COMPARE_STORES", "GROCERY_COMPARE_PRODUCTS", "GROCERY_COMPARE_WORK")})
        self.assertEqual(p.returncode, 0, p.stderr[-1500:])
        made = os.listdir(tmp)
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0].startswith("grocery-compare-"))
        self.assertEqual(sorted(os.listdir(os.path.join(tmp, made[0]))), ["cache", "files", "status.json", "update.lock"])
        self.assertEqual(sorted(os.listdir(skill)), ["products.json", "scripts", "stores.json"])


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


class Lookups(unittest.TestCase):
    def test_19_search_completeness(self):
        doc = jload(G["products"])
        lost, total = [], 0
        m = G["mod"]
        w = m.World(m.Paths(type("A", (), {"data": G["data"]})()), list(m.DEFAULT_IDS))
        texts = {sid: {code: m.text_of(r) for code, r in c["products"].items()} for sid, c in w.c.items()}
        for f in sorted(os.listdir(os.path.join(ROOT, "tests"))):
            t = jload(os.path.join(ROOT, "tests", f))
            for line, L in t["lines"].items():
                words = [m.norm(x) for x in doc["lists"][line]["words"]]
                for sid, rows in L["confirmed"].items():
                    for code, name in rows:
                        if code not in texts.get(sid, {}):
                            continue        # gone from the files: reported as gone, not as a miss
                        total += 1
                        if not m.match(texts[sid][code], words):
                            lost.append((line, sid, code, name))
        # The blind searches' own words are not kept in the repo, so this runs each saved list's upkeep
        # words instead. Those find almost all confirmed products; the basket itself reads saved codes.
        self.assertGreater(total, 4000)
        self.assertGreaterEqual(1 - len(lost) / total, 0.98, lost[:10])
        sys.stderr.write(f"\n    [19] list words find {total - len(lost)} of {total} confirmed products ")

    def test_20_same_barcode(self):
        _, j, _ = jrun("search", "סלמון")
        hits = [p for p in j["products"] if p["barcode"] == "7290000644783" and p["store"] != "ampm"]
        self.assertTrue(hits)
        self.assertIn("8457", [s["name"] for s in hits[0]["same_barcode"] if s["store"] == "ampm"])
        _, j, _ = jrun("barcode", "7290110114794", "--store", "TT")
        self.assertTrue(any("אפרסק" in s["name"] for s in j["products"][0]["same_barcode"]))

    def test_21_shared_barcodes_only(self):
        m = G["mod"]
        self.assertIsNone(m.shared_key("7290000000091"))
        self.assertIsNone(m.shared_key("2000123456786"))
        self.assertIsNone(m.shared_key("101"))
        self.assertIsNone(m.shared_key("40363"))
        c11 = "11182170603"
        self.assertTrue(m.gtin_ok(c11.zfill(14)))
        self.assertEqual(m.shared_key(c11), m.shared_key("00" + c11))
        _, j, _ = jrun("barcode", "7290000000091")
        sh = next(p for p in j["products"] if p["store"] == "shufersal")
        self.assertEqual(sh["same_barcode"], [])
        self.assertIn("ramilevy_online", [p["store"] for p in j["products"]])      # the delivery fee row is still returned

    def test_22_no_cross_store_removal(self):
        _, j, _ = jrun("barcode", "7290000041445")
        self.assertEqual(sorted(p["store"] for p in j["products"]), sorted(["shufersal", "shufersal_online", "tivtaam", "ampm", "ramilevy_online"]))

    def test_24_filters(self):
        _, j, _ = jrun("deals", "--id", "4720421", "--store", "SH", "SO")
        self.assertEqual(j["count_per_store"], {"SH": 1, "SO": 1})
        for args in (("deals", "--id", "1", "--store", "XX"), ("search", "חלב", "--store", "nowhere"), ("barcode", "1", "--store", "999")):
            code, _, _, j = run(*args)
            self.assertEqual(code, 2, args)
            self.assertIn("unknown store", j["error"])
        code, _, err, _ = run("search", "חלב", "--bogus")
        self.assertEqual(code, 2)

    def test_25_search_words(self):
        _, a, _ = jrun("search", "קוטג", "--store", "SH")
        _, b, _ = jrun("search", "קוטג", "5%", "--all", "--store", "SH")
        _, c, _ = jrun("search", "קוטג", "--not", "5%", "--store", "SH")
        self.assertTrue(all("5%" in (p["name"] + p["description"]) for p in b["products"]))
        self.assertTrue(all("5%" not in (p["name"] + p["description"]) for p in c["products"]))
        self.assertEqual(b["count"] + c["count"], a["count"])
        _, d, _ = jrun("search", "מלפפו", "--store", "TT")
        self.assertTrue(any("מלפפונים" in p["name"] for p in d["products"]))

    def test_26_deals_in_results(self):
        _, j, _ = jrun("search", "פלפל אדום", "--store", "SH")
        p = next(p for p in j["products"] if p["barcode"] == "7290000000091")
        self.assertGreater(p["deal_count"], 0)
        self.assertTrue(p["deals"][0]["groups"][0]["rows_for_this_product"])

    def test_32_saved_lists_resolve(self):
        doc = jload(G["products"])
        m = G["mod"]
        w = m.World(m.Paths(type("A", (), {"data": G["data"]})()), list(m.DEFAULT_IDS))
        # a list made after the fixtures' day (laundry_powder, 16 December) was checked against that day's live files
        rows = [(s, it["code"]) for L in doc["lists"].values() if L.get("made", "") <= TODAY for it in L["items"] for s in it["stores"]]
        missing = [(s, c) for s, c in rows if c not in w.c[s]["products"]]
        self.assertGreater(len(rows), 5000)
        self.assertEqual(missing, [])

    def test_33_list_words(self):
        doc = jload(G["products"])
        m = G["mod"]
        w = m.World(m.Paths(type("A", (), {"data": G["data"]})()), list(m.DEFAULT_IDS))
        weak = []
        for lid, L in doc["lists"].items():
            if L.get("made", "") > TODAY:
                continue                        # made after the fixtures' day
            mt = m.list_matcher(L)
            rows = [(s, it["code"]) for it in L["items"] if not it.get("unsure") for s in it["stores"]]
            found = sum(1 for s, c in rows if m.match(m.text_of(w.c[s]["products"][c]), mt["words"], False, mt["with_"], mt["not_"]))
            if rows and found < 0.9 * len(rows):
                weak.append((lid, found, len(rows)))
        self.assertEqual(weak, [])


class Basket(unittest.TestCase):
    TRIAL = ["cottage:2", "chicken_breast:1kg", "ground_beef:0.5kg", "milk:2l", "cucumber:6", "tomato:1kg", "red_pepper:2",
             "green_tea:large", "olive_oil:1", "tuna_water:4u", "toilet_paper:1", "spelt_bread:1"]

    @classmethod
    def setUpClass(cls):
        cls.text = basket_text("trial", *cls.TRIAL, data=G["data"])
        cls.err = G["basket_err"]
        code, out, err, cls.j = run("basket", "trialjson", *cls.TRIAL, "--json")

    def test_34_basket_rows_and_deals(self):
        doc = jload(G["products"])
        m = G["mod"]
        w = m.World(m.Paths(type("A", (), {"data": G["data"]})()), list(m.DEFAULT_IDS))
        short = {v: k for k, v in m.SHORT.items()}
        for L in self.j["lines"]:
            listed = doc["lists"][L["list"]]["items"]
            rows = {r["code"]: r for r in L["rows"]}
            gone = " ".join(L["gone"])
            for it in listed:
                for s in it["stores"]:
                    if it["code"] in w.c[s]["products"]:
                        cell = rows[it["code"]]["cells"][m.SHORT[s]]
                        self.assertEqual(cell["shelf"], w.c[s]["products"][it["code"]]["shelf_price"])
                        self.assertEqual(sorted(cell["deals"]), sorted(w.deals_for(s, it["code"])))
                    else:
                        self.assertIn(it["code"], gone)
        refs = {r for st in self.j["deals"].values() for r in st}
        for L in self.j["lines"]:
            for r in L["rows"]:
                for st, cell in r["cells"].items():
                    named = set(re.findall(rf"\b{st}\d+\b", cell["text"]))
                    self.assertTrue(named <= refs)
                    for did in cell["deals"]:     # every deal is a usable ref, a store note or a not-usable entry
                        kind = (did in self.j["notes"][st]) or (did in self.j["not_usable"][st]) or any(did in e["ids"] for e in self.j["deals"][st].values())
                        self.assertTrue(kind, (st, did))
        self.assertEqual(self.j["counts"]["lines"], 12)
        _ = short

    def test_35_basket_starts_list(self):
        _, out, _, _ = run("list", "show", "cottage", "--basket", "trial")
        rows = out.splitlines()[1:]
        self.assertTrue(rows)
        self.assertTrue(all(r.startswith(("ACCEPT", "UNSURE")) for r in rows), rows[:3])

    def test_36_37_upkeep_new_and_gone(self):
        doc = jload(G["products"])
        L = doc["lists"]["cottage"]
        removed = next(it for it in L["items"] if "ampm" in it["stores"])
        L["items"] = [it for it in L["items"] if it is not removed] + [dict(code="7290000999993", name="gone test", size="250 g", stores=["shufersal"])]
        p = os.path.join(G["tmp"], "products-upkeep.json")
        jdump(doc, p)
        out = basket_text("upkeep", "cottage:1", products=p)
        self.assertRegex(out, rf"NEW AM \| {removed['code']} ")
        self.assertIn("GONE SH 7290000999993", out)
        code, j, _ = jrun("list", "check", "--basket", "upkeep", products=p)
        self.assertEqual(code, 1)
        self.assertTrue(any(removed["code"] in f and "no outcome" in f for f in j["failures"]))

    def test_40_known_basket_worked_example(self):
        t = self.text
        for line, store, code in (("cottage", "SH", "7290000041445"), ("chicken_breast", "RL", "4194536"), ("chicken_breast", "RL", "2684213"),
                                  ("ground_beef", "TT", "7290118758235"), ("ground_beef", "RL", "1004746"), ("ground_beef", "SO", "7290000971230"),
                                  ("cucumber", "AM", "40363"), ("cucumber", "TT", "4412814")):
            blk = line_block(t, line)
            self.assertRegex(blk, rf"(?m)^{code} \|", (line, code))
        self.assertIn("SH", line_block(t, "ground_beef"))
        self.assertRegex(t, r'"ב2-ב 120 שח טחון בקר מעובד מופשר"')       # the beef deal's text, untouched
        self.assertRegex(line_block(t, "chicken_breast"), r"(?m)^2684213 \|.*RL\d+")     # whole breast: its deal ref

    def test_42_basket_output(self):
        t = self.text
        self.assertEqual(t.count("CELL: "), 1)
        self.assertIn("TAGS: F frozen", t)
        self.assertLess(len(t.encode()), 100 * 1024)
        self.assertNotRegex(t.split("DEALS (usable")[1], r"\d{13}(,\s*\d{13}){5,}")      # no code lists inside deals
        for ref in set(re.findall(r"\b((?:SH|SO|TT|AM|RL)\d+)\b", t.split("DEALS (usable")[0])):
            self.assertRegex(t, rf"(?m)^{ref} \(")
        self.assertRegex(self.err.strip().splitlines()[-1], r"^count: 12 lines, \d+ products, \d+ new, \d+ unlikely new, \d+ gone, \d+ deals, 5 stores$")
        self.assertNotRegex(t, r"(?m)^count: \d+ lines")                   # printed once, on standard error

    def test_43_ways_with_deals(self):
        blk = line_block(self.text, "green_tea")
        self.assertRegex(blk, r"ways SH: [\d.]+ = .*\(2 for [\d.]+\) \[SH\d+\].*per item")

    def test_44_63_large_pack_and_check_size(self):
        blk = line_block(self.text, "green_tea")
        m = re.search(r"amount: large pack = (\d+) items", blk)
        self.assertTrue(m)
        self.assertNotEqual(m.group(1), "100")              # Lipton "100 bags" (Z) never sets it alone
        self.assertRegex(blk, r"(?m)^5063270104224 \|.*\| Z\s*$")
        for st in ("SH", "SO", "TT", "AM", "RL"):
            self.assertEqual(len(re.findall(rf"(?m)^ways {st}: ", blk)), 1)

    def test_45_frozen_thawed(self):
        blk = line_block(self.text, "ground_beef")
        self.assertRegex(blk, r"(?m)^ways SH: none from counted products")

    def test_46_tuna_type(self):
        blk = line_block(self.text, "tuna_water")
        unsure = [ln.split(" | ")[0] for ln in blk.splitlines() if re.search(r"\bU\b", ln) and re.match(r"^\d", ln)]
        self.assertTrue(unsure)
        ways = "\n".join(ln for ln in blk.splitlines() if ln.startswith("ways"))
        for code in unsure:
            row = next(ln for ln in blk.splitlines() if ln.startswith(code + " |"))
            if all(c.endswith("U") or c == "-" for c in [x.strip() for x in row.split(" | ")[3:-1]]):
                self.assertNotIn(code, ways)

    def test_47_48_kebab_and_schnitzel(self):
        self.assertRegex(line_block(self.text, "ground_beef"), r"(?m)^7290118758235 \|.*\| K\s*$")
        blk = line_block(self.text, "chicken_breast")
        self.assertRegex(blk, r"ways RL: .*2684206 .*\[S\]")
        self.assertRegex(blk, r"(?m)^\d+ \|.*U \| C N S")

    def test_49_club_by_text(self):
        self.assertRegex(self.text, r'NOT USABLE SH: .*"תו זהב')

    def test_50_count_to_weight(self):
        self.assertIn("amount: 6 × ≈150 g = ≈0.9 kg", line_block(self.text, "cucumber"))

    def test_51_impossible_size(self):
        blk = line_block(self.text, "toilet_paper")
        self.assertIn("unknown/unit", blk)

    def test_59_60_counts_and_common_size(self):
        t = basket_text("counts", "tuna_water:4u", "tuna_oil:2", "spelt_bread:2")
        blk = line_block(t, "tuna_oil")
        self.assertIn("(4 items)", blk)
        self.assertRegex(blk, r"ways \(common size 560 g\) SH: ")
        sb = line_block(t, "spelt_bread")
        self.assertRegex(sb, r"other sizes \w\w: .*vs the cheapest common-size way")
        m = G["mod"]
        self.assertEqual(m.count_of(dict(name="טונה בהירה במים", description="")), None)
        self.assertEqual(m.count_of(dict(name="טונה 4*160 גרם", description="", quantity="640", unit="גרם")), 4)
        self.assertEqual(m.count_of(dict(name="רביעיית טונה", description="")), 4)

    def test_57_skip(self):
        basket_text("skipped", "cottage:1", "milk:1", "--skip", "RL")
        code, j, _ = jrun("list", "check", "--basket", "skipped")
        self.assertFalse(any(" RL " in f or f.endswith(" RL") for f in j["failures"]))
        self.assertEqual(j["left_out"], {"ramilevy_online": "skipped (--skip)"})

    def test_58_clubs_by_chain(self):
        code, out, err, j = run("basket", "c1", "cottage:1", "--clubs", "1")
        self.assertEqual(code, 2)
        code, out, err, _ = run("basket", "--help")
        self.assertEqual(code, 0)
        self.assertIn("AMOUNT", out)
        plain = basket_text("noclub", "salmon:1kg", "olive_oil:1")
        club = basket_text("club", "salmon:1kg", "olive_oil:1", "--clubs", "tivtaam:1")
        self.assertRegex(plain, r"NOT USABLE TT: [1-9]\d* club deals")
        self.assertNotRegex(club, r"NOT USABLE TT: [1-9]\d* club deals")
        self.assertEqual(re.findall(r"NOT USABLE AM: .*", plain), re.findall(r"NOT USABLE AM: .*", club))


class WorkingList(unittest.TestCase):
    def test_27_30_merge_and_blind(self):
        jrun("list", "start", "wl27", "salmon=סלמון")
        jrun("search", "8457", "--line", "salmon", "--by", "helper", "--store", "AM", "--basket", "wl27")
        _, out, err, _ = run("list", "show", "salmon", "--basket", "wl27")
        self.assertIn("1 helper rows hidden", err)
        self.assertNotIn("7290000644783", out)
        jrun("search", "סלמון", "--not", "נתחי", "--line", "salmon", "--by", "me", "--store", "AM", "--basket", "wl27")
        _, out, _, _ = run("list", "show", "salmon", "--basket", "wl27")
        self.assertIn("7290000644783", out)
        code, j, _ = jrun("list", "check", "--basket", "wl27")
        self.assertEqual(code, 1)
        self.assertTrue(any("7290000644783" in f and "no outcome" in f for f in j["failures"]))

    def test_28_bulk_mark(self):
        jrun("list", "start", "wl28", "milk=חלב 3%")
        jrun("search", "חלב", "--line", "milk", "--by", "me", "--store", "SH", "--basket", "wl28")
        code, out, err, _ = run("list", "mark", "milk", "reject", "--match", "1%", "--basket", "wl28")
        self.assertEqual(code, 2)
        code, out, err, _ = run("list", "mark", "milk", "reject", "--match", "1%", "--reason", "not 3%", "--basket", "wl28")
        self.assertEqual(code, 0)
        n = int(re.search(r"count: (\d+) marked reject", err).group(1))
        _, out, _, _ = run("list", "show", "milk", "--basket", "wl28")
        self.assertGreater(n, 0)
        self.assertEqual(n, sum(1 for ln in out.splitlines()[1:] if ln.startswith("REJECT (not 3%)")))

    def _tea_basket(self, name):
        basket_text(name, "tuna_water:4u", "--store", "SH", "RL")

    def test_29_31_61_62_check_and_total(self):
        self._tea_basket("wl29")
        code, j, _ = jrun("list", "check", "--basket", "wl29")
        self.assertEqual(code, 1)
        first = j["failures"]
        self.assertTrue(any("no choice" in f for f in first))
        code, j, _ = jrun("list", "total", "--basket", "wl29")
        self.assertEqual(code, 1)
        _, out, _, _ = run("list", "show", "tuna_water", "--basket", "wl29")
        rows = out.splitlines()[1:]
        for ln in rows:
            if ln.startswith("OPEN"):
                code_ = ln.split(" | ")[1].split()[1]
                run("list", "mark", "tuna_water", "reject", code_, "--reason", "not light tuna in water", "--basket", "wl29")
        acc = [ln for ln in rows if ln.startswith("ACCEPT")]
        uns = [ln for ln in rows if ln.startswith("UNSURE")]
        sh_acc = [ln for ln in acc if " SH " in f" {ln.split(' | ')[1]} "]
        rl_acc = [ln for ln in acc if ln.split(" | ")[1].startswith("RL ")]
        self.assertTrue(sh_acc and rl_acc and uns)
        sh_code = sh_acc[0].split(" | ")[1].split()[1]
        rl_code = rl_acc[0].split(" | ")[1].split()[1]
        code, out, err, j = run("list", "choose", "tuna_water", "SH", sh_code, "--qty", "1.5", "--basket", "wl29")
        self.assertEqual(code, 2)
        self.assertIn("whole number of packs", j["error"])
        code, j, _ = jrun("list", "choose", "tuna_water", "SH", sh_code, "--qty", "1", "--basket", "wl29")
        self.assertIn("× 1 packs", j["recorded"][0])
        # an unsure product chosen: fails until accepted
        u_code, u_store = uns[0].split(" | ")[1].split()[1], uns[0].split(" | ")[1].split()[0]
        if u_store == "RL":
            jrun("list", "choose", "tuna_water", "RL", u_code, "--qty", "1", "--basket", "wl29")
            code, j, _ = jrun("list", "check", "--basket", "wl29")
            self.assertTrue(any(u_code in f and "unsure" in f for f in j["failures"]), j["failures"])
        # a deliberately expensive choice makes a cheaper unsure product fail check until it is shown
        rl_rows = sorted([ln for ln in acc if ln.split(" | ")[1].startswith("RL ")], key=lambda ln: -float(ln.split(" | ")[3].split()[0]))
        expensive = rl_rows[0].split(" | ")[1].split()[1]
        jrun("list", "choose", "tuna_water", "RL", expensive, "--qty", "1", "--basket", "wl29")
        code, j, _ = jrun("list", "check", "--basket", "wl29")
        cheaper_unsure = [f for f in j["failures"] if "is unsure and costs" in f]
        if [ln for ln in uns if ln.split(" | ")[1].startswith("RL ")]:
            self.assertTrue(cheaper_unsure, j["failures"])
            for f in cheaper_unsure:
                c = re.search(r"RL (\S+) ", f).group(1)
                jrun("list", "mark", "tuna_water", "unsure", f"{c}@RL", "--show", "--basket", "wl29")
        jrun("list", "choose", "tuna_water", "RL", rl_code, "--qty", "1", "--basket", "wl29")
        code, j, _ = jrun("list", "check", "--basket", "wl29")
        self.assertEqual(code, 0, j["failures"])
        code, j, _ = jrun("list", "total", "--basket", "wl29")
        self.assertEqual(code, 0)
        _, out, _, _ = run("list", "show", "tuna_water", "--basket", "wl29")
        prices = {(ln.split(" | ")[1].split()[0], ln.split(" | ")[1].split()[1]): float(ln.split(" | ")[3].split()[0]) for ln in out.splitlines()[1:]}
        self.assertEqual(j["totals"]["SH"]["items"], prices[("SH", sh_code)])
        self.assertEqual(j["totals"]["RL"]["total"], round(prices[("RL", rl_code)] + 35.9, 2))
        self.assertIn("Walking: SH", j["without_delivery"]["line"])

    def test_31_52_offer_common_items_walk(self):
        basket_text("wl31", "cottage:1", "salmon:0.5kg", "--store", "SH", "TT", "AM")
        _, out, _, _ = run("list", "show", "cottage", "--basket", "wl31")
        for ln in out.splitlines()[1:]:
            if ln.startswith("OPEN"):
                c = ln.split(" | ")[1].split()
                run("list", "mark", "cottage", "reject", f"{c[1]}@{c[0]}", "--reason", "not cottage", "--basket", "wl31")
        _, out, _, _ = run("list", "show", "salmon", "--basket", "wl31")
        for ln in out.splitlines()[1:]:
            if ln.startswith("OPEN"):
                c = ln.split(" | ")[1].split()
                run("list", "mark", "salmon", "reject", f"{c[1]}@{c[0]}", "--reason", "not salmon", "--basket", "wl31")
        cot = {"SH": 6.4, "TT": 6.7, "AM": 6.7}
        lines = [json.dumps(dict(line="cottage", store=s, code="7290000041445", qty=1)) for s in cot]
        _, sal, _, _ = run("list", "show", "salmon", "--basket", "wl31", "--store", "SH", "TT")
        acc = [ln.split(" | ")[1].split() for ln in sal.splitlines()[1:] if ln.startswith("ACCEPT") and "by weight" not in ln and "/kg" in ln]
        pick = {}
        for ln in sal.splitlines()[1:]:
            st, code_ = ln.split(" | ")[1].split()[:2]
            if ln.startswith("ACCEPT") and "/kg" in ln and st not in pick:
                pick[st] = (code_, float(ln.split(" | ")[3].split("/")[0]))
        self.assertIn("SH", pick)
        self.assertIn("TT", pick)
        lines += [json.dumps(dict(line="salmon", store=s, code=pick[s][0], qty=0.5)) for s in ("SH", "TT")]
        off = next(ln.split(" | ")[1].split()[1] for ln in run("list", "show", "salmon", "--basket", "wl31", "--store", "AM")[1].splitlines()[1:])
        lines.append(json.dumps(dict(line="salmon", store="AM", missing=True, offer=off)))
        f = os.path.join(G["tmp"], "choices.jsonl")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        jrun("list", "choose", "--file", f, "--basket", "wl31")
        code, j, _ = jrun("list", "check", "--basket", "wl31")
        if code:
            for fl in j["failures"]:
                m = re.search(r"(\w\w) (\S+) .* is unsure and costs", fl)
                if m:
                    run("list", "mark", "salmon", "unsure", f"{m.group(2)}@{m.group(1)}", "--show", "--basket", "wl31")
        code, j, _ = jrun("list", "total", "--basket", "wl31")
        self.assertEqual(code, 0, j)
        t = j["totals"]
        self.assertEqual(t["SH"]["items"], round(6.4 + round(pick["SH"][1] * 0.5, 2), 2))
        self.assertEqual(t["AM"]["items"], 6.7)
        self.assertEqual(t["AM"]["missing"], ["salmon"])
        self.assertEqual(t["AM"]["offered_not_counted"], {"salmon": off})
        self.assertEqual(j["common_items"]["lines"], ["cottage"])
        self.assertEqual(j["common_items"]["items"], cot)
        wd = j["without_delivery"]
        self.assertEqual(wd["split"]["cottage"]["store"], "SH")
        self.assertTrue(wd["line"].startswith("Walking: SH"))
        self.assertIn("one store:", wd["line"])
        self.assertEqual(set(wd["each_local_store"]), {"SH", "TT", "AM"})

    def test_45_choose_unsure_by_tags_fails(self):
        basket_text("wl45", "chicken_breast:1kg", "--store", "RL")
        jrun("list", "choose", "chicken_breast", "RL", "2610182", "--qty", "1", "--basket", "wl45")      # frozen: unsure by tags
        code, j, _ = jrun("list", "check", "--basket", "wl45")
        self.assertTrue(any("2610182" in f and "unsure by the list's tags" in f for f in j["failures"]), j["failures"])

    def test_38_39_save(self):
        p = os.path.join(G["tmp"], "products-save.json")
        shutil.copy(G["products"], p)
        jrun("list", "start", "wl38", "kale=סלמון", products=p)
        jrun("search", "סלמון", "salmon", "--store", "AM", "--line", "kale", "--by", "me", products=p)
        _, out, _, _ = run("list", "show", "kale", products=p)
        rows = out.splitlines()[1:]
        self.assertTrue(rows)
        first = rows[0].split(" | ")[1].split()
        jrun("list", "mark", "kale", "accept", f"{first[1]}@{first[0]}", products=p)
        if len(rows) > 1:
            jrun("list", "mark", "kale", "reject", "--rest", "--reason", "not kale", products=p)
        code, j, _ = jrun("products", "save", "kale", "--line", "kale", "--name", "קייל", "--fits", "fresh kale", products=p)
        self.assertEqual(code, 0)
        saved = jload(p)["lists"]["kale"]
        self.assertIn(first[1], [it["code"] for it in saved["items"]])
        self.assertEqual(saved["words"], ["סלמון", "salmon"])
        self.assertEqual(len(saved["other_matches"]), len({r.split(" | ")[1].split()[1] for r in rows[1:]} - {first[1]}))
        # an accepted new code goes back into an existing list
        doc = jload(p)
        removed = doc["lists"]["cottage"]["items"].pop(0)
        jdump(doc, p)
        basket_text("wl38b", "cottage:1", products=p)
        jrun("list", "mark", "cottage", "accept", removed["code"], products=p)
        code, j, _ = jrun("products", "save", "cottage", "--line", "cottage", products=p)
        self.assertIn(removed["code"], [it["code"] for it in jload(p)["lists"]["cottage"]["items"]])
        # read-only file: exit 3 with the entry printed
        os.chmod(p, 0o444)
        try:
            code, j, err = jrun("products", "save", "cottage", "--line", "cottage", products=p)
        finally:
            os.chmod(p, 0o644)
        self.assertEqual(code, 3)
        self.assertIn("cottage", j["entry"])


class Review(unittest.TestCase):
    """Faults found in review on 16 December; each test fails without its fix."""

    def test_r3_broken_download_true_reason_and_retry(self):
        orig = globals()["served_bytes"]
        bomb = (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;">]>'
                b"<Root><Items><Item><ItemCode>1</ItemCode><ItemPrice>&b;</ItemPrice></Item></Items></Root>")
        served = Counter()

        def broken(base):
            served[base] += 1
            raw = orig(base)
            if base.startswith("PriceFull7290492000005"):
                return raw[:len(raw) // 2]                                  # cut short
            if base.startswith("PriceFull7290873255550"):
                return gz(bomb)                                              # declares entities
            if base.startswith("PriceFull7290027600007-002") and served[base] == 1:
                return raw[:len(raw) // 3]                                   # broken once, fine on the retry
            if base.startswith("PriceFull7290027600007-001") and served[base] <= 2:
                return gz(gzip.decompress(raw)[:5000])                       # a whole gzip of half an XML file, twice
            return raw
        d = tmpdir("broken")
        globals()["served_bytes"] = broken
        try:
            code, j, _ = jrun("update", "--store", "AM", "TT", "SO", "SH", data=d)
        finally:
            globals()["served_bytes"] = orig
        am, tt, so, sh = j["stores"]["ampm"], j["stores"]["tivtaam"], j["stores"]["shufersal_online"], j["stores"]["shufersal"]
        self.assertEqual(sh["status"], "FAILED")
        self.assertIn("unreadable XML", sh["reasons"][0])
        self.assertEqual(am["status"], "FAILED")
        self.assertIn("download incomplete", am["reasons"][0])
        self.assertEqual(tt["status"], "FAILED")
        self.assertIn("DTD or entities", tt["reasons"][0])
        self.assertEqual(so["status"], "OK", so["reasons"])
        self.assertTrue(any("trying again" in x for x in so["log"]), so["log"])
        code, j, _ = jrun("update", "--store", "AM", "SH", data=d)        # the same folder recovers once the file is whole
        self.assertEqual(j["stores"]["ampm"]["status"], "OK", j["stores"]["ampm"]["reasons"])
        self.assertIn(j["stores"]["shufersal"]["status"], ("OK", "PARTIAL"), j["stores"]["shufersal"]["reasons"])

    def test_r4_nothing_searched_is_not_success(self):
        d = tmpdir("nothing")
        State.scenario = {"refuse_doralon"}
        try:
            jrun("update", "--store", "AM", data=d)
        finally:
            State.scenario = set()
        code, j, err = jrun("barcode", "40363", "--store", "AM", data=d)
        self.assertEqual(code, 1)
        self.assertIn("NOT SEARCHED: AM", err)
        self.assertEqual(j["not_searched"], ["AM"])
        code, j, err = jrun("search", "מלפפון", data=d)
        self.assertEqual(code, 1)
        code, out, err, j = run("basket", "none", "cottage:1", data=d)
        self.assertEqual(code, 1, out)
        self.assertIn("no store could be used", j["error"])
        jrun("list", "start", "none2", "x=word", data=d)
        code, j, _ = jrun("list", "check", "--basket", "none2", data=d)
        self.assertEqual(code, 1)
        self.assertTrue(any("no store could be searched" in f for f in j["failures"]))
        code, j, _ = jrun("list", "total", "--basket", "none2", data=d)
        self.assertEqual(code, 1)
        # some stores searched: exit 0, and the missing one is named
        code, j, err = jrun("barcode", "7290000041445", "--store", "SH", "AM")
        self.assertEqual(code, 0)
        self.assertNotIn("NOT SEARCHED", err)

    def fake_book(self, sid, deal, products=()):
        m = G["mod"]
        w = type("W", (), {})()
        w.c = {sid: dict(deals={deal["id"]: deal}, products={r["barcode"]: r for r in products})}
        w.deals_for = lambda s, code: [deal["id"]]
        return m.DealBook(w, {}, False)

    @staticmethod
    def deal(did, text, groups, **kw):
        d = dict(id=did, text=text, remarks="", start_date="2026-12-01", end_date="2026-12-31", club_deal=False, coupon=False,
                 club_ids=["0"], club_names=[""], club_text=[], start_hour="", end_hour="", days="", redemption_limit="")
        d.update(kw)
        d["groups"] = [dict(group_id=str(n + 1), min_spend="", discount_type="",
                            items=[dict(dict(barcode="7290000000017", reward_type="1", min_qty="1", max_qty="", discount_rate="",
                                             discounted_price="", weighted="0"), **row) for row in g]) for n, g in enumerate(groups)]
        return d

    def test_r1_condition_and_reward_deals(self):
        m = G["mod"]
        # 1+1 at Shufersal Online (deal 4710909): two 100 g packs for 8.90, not 15.00
        blk = line_block(basket_text("coffee", "turkish_coffee:2"), "turkish_coffee")
        self.assertRegex(blk, r"(?m)^ways \(common size 100 g\) SO: 8\.90 = 1 × \(1\+1\) \[SO\d+\] = 2 packs \| 7290001648155 ")
        prod = dict(barcode="7290000000017", shelf_price=10.0, sold_by_weight=False, name="x", description="")
        # second at 50%
        d = self.deal("1", "גאודה השני ב 50%", [[dict(reward_type="0")], [dict(reward_type="10", discount_rate="50")]])
        b = self.fake_book("tivtaam", d, [prod])
        self.assertEqual(m.deal_sets(b, "tivtaam", prod, {})[0][:2], (2, 15.0))
        # text and fields disagree: not computed, with the reason
        d = self.deal("2", "1+1 שמפו", [[dict(reward_type="0")], [dict(reward_type="10", discount_rate="50")]])
        sk = {}
        self.assertEqual(m.deal_sets(self.fake_book("shufersal", d, [prod]), "shufersal", prod, sk), [])
        self.assertIn("disagree", sk["2"])
        # Rami Levy type 9: "2+1" with minimum 3 is three packs for the price of two; a text without A+B is not computed
        d = self.deal("3", "צלחות רטרו 2+1 מתנה", [[dict(reward_type="9", min_qty="3", discounted_price="0")]])
        self.assertEqual(m.deal_sets(self.fake_book("ramilevy_online", d, [prod]), "ramilevy_online", prod, {})[0][:2], (3, 20.0))
        d = self.deal("4", "מבצע צלחות", [[dict(reward_type="9", min_qty="3", discounted_price="0")]])
        sk = {}
        self.assertEqual(m.deal_sets(self.fake_book("ramilevy_online", d, [prod]), "ramilevy_online", prod, sk), [])
        self.assertIn("A+B", sk["4"])
        # a by-weight deal below its minimum is named under the ways
        blk = line_block(basket_text("breast", "chicken_breast:1kg"), "chicken_breast")
        self.assertRegex(blk, r'(?m)^deals not in the ways SH: \d+, read them: SH\d+ "[^"]+" \(needs at least 2\.5 kg\)')

    def test_r5_cheaper_size_beside_the_common_size_way(self):
        doc = jload(G["products"])
        self.assertEqual(doc["lists"]["vinegar"]["common_size"], "1 l")            # plain vinegar is sold in litres
        blk = line_block(basket_text("vinegar", "vinegar:1"), "vinegar")
        first = re.search(r"(?m)^ways \(common size 1 l\) SH: ([\d.]+) = .*?\| (\d+) ", blk)
        self.assertTrue(first, blk[-1500:])
        self.assertLess(float(first.group(1)), 10)                                 # plain vinegar leads, not rice vinegar
        # a cheaper pack per kilo in another size sits on the ways line itself, with both sizes
        doc["lists"]["vinegar"]["common_size"] = "500 ml"
        p = os.path.join(G["tmp"], "products-500.json")
        jdump(doc, p)
        blk = line_block(basket_text("vinegar5", "vinegar:1", products=p), "vinegar")
        line = re.search(r"(?m)^ways \(common size 500 ml\) SH: .*$", blk).group(0)
        self.assertRegex(line, r"^ways \(common size 500 ml\) SH: [\d.]+ = [^|]+\| \d+ [^|]+\|\| CHEAPER PER LITRE IN ANOTHER SIZE "
                               r"[\d.]+ = .*\(size 1 l, common size 500 ml;")

    def test_r6_unlikely_new_products_do_not_block(self):
        doc = jload(G["products"])
        L = doc["lists"]["cottage"]
        removed = next(it for it in L["items"] if "ampm" in it["stores"])
        L["items"] = [it for it in L["items"] if it is not removed]
        L["words"] = L["words"] + ["טונה"]                     # a word that also finds unrelated products
        p = os.path.join(G["tmp"], "products-noise.json")
        jdump(doc, p)
        out = basket_text("noise", "cottage:1", products=p)
        blk = line_block(out, "cottage")
        self.assertRegex(blk, rf"(?m)^NEW AM \| {removed['code']} ")                # a real cottage stays a plain NEW row
        unl = re.findall(r"(?m)^UNLIKELY NEW \w\w \| (\d+) \| (.*)$", blk)
        self.assertTrue(unl and all("טונה" in n for _, n in unl), unl[:3])
        m = re.search(r"upkeep: (\d+) new, (\d+) unlikely new", blk)
        self.assertEqual(int(m.group(2)), len(unl))
        self.assertRegex(G["basket_err"].strip().splitlines()[-1], rf"\b{len(unl)} unlikely new\b")
        code, j, _ = jrun("list", "check", "--basket", "noise", products=p)
        self.assertTrue(any(removed["code"] in f for f in j["failures"]))
        self.assertFalse([f for f in j["failures"] if any(c in f for c, _ in unl)], j["failures"][:5])

    def test_r9_rules_the_mutations_missed(self):
        m = G["mod"]
        prod = dict(barcode="7290000000017", shelf_price=10.0, sold_by_weight=False, name="x", description="")
        two_for = [[dict(reward_type="1", min_qty="2", discounted_price="15")]]
        # date filter: an ended or future deal is never in the ways, and is named with its dates
        for kw, why in ((dict(end_date="2026-12-14"), "ended 2026-12-14"), (dict(start_date="2026-12-16"), "starts 2026-12-16")):
            sk = {}
            d = self.deal("5", "2 ב 15", two_for, **kw)
            self.assertEqual(m.deal_sets(self.fake_book("shufersal", d, [prod]), "shufersal", prod, sk), [])
            self.assertEqual(sk["5"], why)
        self.assertEqual(m.deal_sets(self.fake_book("shufersal", self.deal("5", "2 ב 15", two_for), [prod]), "shufersal", prod, {})[0][:2], (2, 15.0))
        # a deal price above the shelf price is not a deal
        sk = {}
        d = self.deal("6", "ב 12", [[dict(reward_type="1", min_qty="1", discounted_price="12")]])
        self.assertEqual(m.deal_sets(self.fake_book("shufersal", d, [prod]), "shufersal", prod, sk), [])
        self.assertIn("not below the shelf price", sk["6"])
        # percent off once, not twice
        d = self.deal("7", "20% הנחה", [[dict(reward_type="2", min_qty="1", discount_rate="20")]])
        self.assertEqual(m.deal_sets(self.fake_book("shufersal", d, [prod]), "shufersal", prod, {})[0][:2], (1, 8.0))
        # clubs by chain: Tiv Taam's club 1 never opens Shufersal's club 1
        d = self.deal("8", "מועדון 2 ב 15", two_for, club_deal=True, club_ids=["1"])
        w = self.fake_book("shufersal", d, [prod]).w_
        self.assertEqual(m.DealBook(w, {"tivtaam": ["1"]}, False).kind("shufersal", "8")["kind"], "club")
        self.assertEqual(m.DealBook(w, {"shufersal": ["1"]}, False).kind("shufersal", "8")["kind"], "usable")
        # a coupon named only by "קופ." in the text
        base = next(b for b in fixture_names() if b.startswith("PromoFull7290027600007-001"))
        block = next(b for b in re.findall(r"<Promotion>.*?</Promotion>", fixture_text(base), re.S) if "<AdditionalIsCoupon>0<" in b)
        block = re.sub(r"<PromotionDescription>[^<]*<", "<PromotionDescription>קופ. 10 שח הנחה<", block)
        st = m.SID["shufersal"]
        row = m.deal_row(st, m.ET.fromstring(block), dict(name="x", ts="20261215030000"))
        self.assertTrue(row["coupon"])
        self.assertEqual(row["coupon_reason"], ["text"])

    def test_r7_deal_maximum_for_the_whole_deal(self):
        m = G["mod"]
        # a deal price for at most one pack: two packs cost the deal once plus the shelf price once
        self.assertEqual(m.cheapest_mix([(1, 5.0, "deal", "A", "a", 1), (1, 10.0, "shelf", "A", "a", None)], 2)[0], 15.0)
        pool = [(1, 5.0, "deal", "A", "a", 1, None, "D"), (1, 6.0, "deal", "B", "b", 1, None, "D"),
                (1, 10.0, "shelf", "A", "a", None, None, None), (1, 10.0, "shelf", "B", "b", None, None, None)]
        mixed = m.cheapest_mix([o[:6] for o in m.mix_pool(pool)], 2)
        self.assertEqual(mixed[0], 15.0)                   # not 11.00: the limit of 1 is for deal D as a whole

    def test_r2_pack_counts(self):
        m = G["mod"]
        for name, n in (("12 ביצי משק טריות L לסר", 12), ("30ביצי אומגה3 שופרסל", 30), ("ביצים אריזון 12 גדול", 12),
                        ("10פיתות כוסמין700ג תנעמי", 10), ("מארז פיתות עשירייה", 10), ("פיתות שמינייה אגמי 800 גר", 8),
                        ("פיתה קמח מלא מארז 100*5ג", 5), ("תה ירוק סיני קלאסי25*1.5", 25), ("חליטת שומר 20 * 2 גרם", 20),
                        ("תה ירוק לימונית+לואיזה20", 20), ("ש.אשפהXLחזקות 10*2 ניקול", 20), ("שקיות אשפהL+שרוך30י LU", 30),
                        ("שקיות אשפהSריחניותLU 50", 50), ("טונה ויליגר מי מלח 140ג*4", 4), ("טונה סטארקיסט רבעיות במים", 4),
                        ("טונה במי מלח4*160ג", 4)):
            self.assertEqual(m.count_in_text(name), n, name)
        for name in ("שקיות אשפה 90*75 רמי לוי", "פיתה 99  כוסמין 100%", "תה ירוק אורגני 40 גרם", "מגבות פלא סושי פרמיום 4 שכבות",
                     "טונה סטארקיסט במים 160 גרם"):
            self.assertIsNone(m.count_in_text(name), name)
        # the same barcode's count from another store's name, never for the stores' own short codes
        w = m.World(m.Paths(type("A", (), {"data": G["data"]})()), list(m.DEFAULT_IDS))
        r = dict(w.c["ampm"]["products"]["7290001201589"])
        self.assertEqual(m.count_of(r), 12, r["name"])
        saved = dict(m._SHARED)
        try:
            m._SHARED.clear()
            m._SHARED["07290001201589"] = [dict(store="shufersal", barcode="7290001201589", name="12 ביצי משק", description="")]
            self.assertEqual(m.count_of(dict(store="ampm", barcode="7290001201589", name="ביצים ארוזות L", description="")), 12)
        finally:
            m._SHARED.clear()
            m._SHARED.update(saved)
        self.assertIsNone(m.count_of(dict(barcode="7290000000046", store="x", name="מלפפון", description="")))
        blk = line_block(basket_text("eggs", "eggs_L:12u", "pita:10u"), "eggs_L")
        self.assertRegex(blk, r"(?m)^ways AM: 14\.\d\d = 1 × 14\.\d\d = 12 items.*7290001201589")
        pita = line_block(basket_text("pita", "pita:10u"), "pita")
        cu = re.search(r"(?m)^count unknown AM: (\d+) products.*$", pita)
        self.assertTrue(cu, pita[-2000:])
        self.assertIn("6900", cu.group(0))                       # one pita, no count in its name: never assumed to be one
        self.assertNotRegex(pita, r"(?m)^ways AM:.*\b6900\b")

    def test_r8_two_updates_at_once(self):
        def downloads():
            return sum(v for k, v in State.hits.items() if k.startswith(("/blob/", "/portal/file/d/")))
        before = downloads()
        jrun("update", "--store", "SH", "TT", data=tmpdir("alone"))
        one_run = downloads() - before
        d = tmpdir("together")
        res = {}
        before = downloads()

        def go(i):
            res[i] = run("update", "--store", "SH", "TT", data=d)
        th = [threading.Thread(target=go, args=(i,)) for i in range(3)]
        [t.start() for t in th]
        [t.join() for t in th]
        for i, (code, out, err, j) in res.items():
            self.assertIsNotNone(j, err[-800:])
            self.assertNotIn("Traceback", err)
            self.assertEqual(j["stores"]["tivtaam"]["status"], "OK")
        self.assertEqual(downloads() - before, one_run)          # the later updates wait, then find every file there


class Review3(unittest.TestCase):
    """Faults found in the second review on 16 December; each test fails without its fix."""

    fake_book = Review.fake_book
    deal = staticmethod(Review.deal)

    def weighed(self, shelf, **kw):
        return dict(dict(barcode="7290000000017", shelf_price=shelf, sold_by_weight=True, name="x", description=""), **kw)

    def test_s1_by_weight_deals_use_the_price_per_kilo(self):
        m = G["mod"]
        turkey = self.weighed(111.0)
        # "300 g for 22" is 73.33 a kilo: 1.5 kg costs 110.00, not 22 × 1.5 = 33.00
        d = self.deal("1", "300ב22 פסטרמה/חזה הודו במשקל", [[dict(reward_type="10", min_qty="0.30", discounted_price="22.00",
                                                                   discounted_unit_price="73.330", weighted="1")]])
        got = m.weight_deals(self.fake_book("shufersal", d, [turkey]), "shufersal", turkey, 1.5, {})
        self.assertEqual(got[0][0], 110.0)
        # the fields say 50 a kilo, the text 73.33: not computed, named with the reason
        d = self.deal("2", "300ב22 פסטרמה", [[dict(reward_type="10", min_qty="0.30", discounted_price="15.00",
                                                   discounted_unit_price="50.000", weighted="1")]])
        sk = {}
        self.assertEqual(m.weight_deals(self.fake_book("shufersal", d, [turkey]), "shufersal", turkey, 1.5, sk), [])
        self.assertIn("disagree", sk["2"])
        # a one-group packed deal: "2 for 24" in the text, 2 for 20 in the fields
        prod = dict(barcode="7290000000017", shelf_price=14.0, sold_by_weight=False, name="x", description="")
        d = self.deal("3", "משחת שיניים לילדים 2 יח' ב-24 ש\"ח", [[dict(reward_type="1", min_qty="2", discounted_price="20")]])
        sk = {}
        self.assertEqual(m.deal_sets(self.fake_book("ramilevy_online", d, [prod]), "ramilevy_online", prod, sk), [])
        self.assertIn("disagree", sk["3"])
        # the live turkey line: 1.5 kg at Shufersal is 110.00
        blk = line_block(basket_text("turkey", "sliced_turkey:1.5kg"), "sliced_turkey")
        self.assertRegex(blk, r"(?m)^ways SH: 110\.00 = 1\.5 kg × 73\.33 ")

    def test_s9_per_kilo_maximum_units_on_weighed_and_defaults(self):
        m = G["mod"]
        pepper = self.weighed(9.9)
        d = self.deal("4", "קטיף 4.90 פלפל אדום", [[dict(reward_type="3", min_qty="0.10", max_qty="2", discounted_price="4.90",
                                                         discounted_unit_price="4.900", weighted="1")]])
        got = m.weight_deals(self.fake_book("shufersal", d, [pepper]), "shufersal", pepper, 3.0, {})
        self.assertEqual(got[0][0], 19.7)                        # 2 kg at 4.90 and 1 kg at the shelf price, not 3 × 4.90
        liver = self.weighed(19.9)
        d = self.deal("5", "כבד עוף טרי 2 יח' ב-28 ש\"ח", [[dict(reward_type="1", min_qty="2", max_qty="6", discounted_price="28",
                                                                discounted_unit_price="14")]])
        sk = {}
        self.assertEqual(m.weight_deals(self.fake_book("ramilevy_online", d, [liver]), "ramilevy_online", liver, 2.0, sk), [])
        self.assertIn("counts units", sk["5"])                   # two units, not two kilos
        # no amount for a list sold by weight: its default_amount, never one pack
        doc = jload(G["products"])
        self.assertEqual(doc["lists"]["salmon"]["default_amount"], "0.5kg")
        out = basket_text("dflt", "salmon", "chicken_breast")
        self.assertIn("amount: 0.5 kg (no amount given", out)
        self.assertIn("amount: 1 kg (no amount given", line_block(out, "chicken_breast"))
        self.assertRegex(line_block(out, "salmon"), r"(?m)^ways TT: [\d.]+ = 0\.5 kg × ")

    def test_s2_counts_agree_with_the_file(self):
        m = G["mod"]
        row = lambda name, q, unit, pkg="1", desc="", store="x", code="": dict(name=name, description=desc, quantity=q, unit=unit,
                                                                               units_in_package=pkg, store=store, barcode=code)
        self.assertIsNone(m.count_of(row("כמון טחון 50 שקית רמילוי", "50", "גרם", "10")))         # 50 g, not 50 items
        self.assertIsNone(m.count_of(row("צבר חומוס עם חריף חדש 12*375גרם", "375", "גרם", "12")))  # one tub from a carton of 12
        self.assertIsNone(m.count_of(row("מי עדן 500 מ\"ל 24 יח' במגש פקק שטוח", "500", "מ\"ל", "24")))
        self.assertIsNone(m.count_of(row("רדיד אלומיניום 0.3 * 60מ", "60.00", "מטרים")))
        self.assertIsNone(m.count_of(row("בארכה טחינה עם שומשו", "500.00", "גרם", desc="בארכה טחינה עם שומשום מלא 12*5")))
        self.assertEqual(m.count_of(row("אל סבון שלישיה 3 * 5", "1.50", "ליטר")), 3)                  # not 15
        self.assertEqual(m.count_of(row("עין גדי מים מינרל. 6*2 ל", "12.00", "ליטר")), 6)            # six bottles of 2 l, not 12
        self.assertEqual(m.count_of(row("יוגורט ביו 1.5% תנובה 8 * 150 גרם", "1.2", "ליטר", "3")), 8)
        self.assertEqual(m.count_of(row("תה ירוק לימונית+לואיזה20", "30.00", "גרם")), 20)
        self.assertEqual(m.count_of(row("נייר טואלט פסטל 32ג XPO", "573.00", "מטרים")), 32)
        saved = dict(m._SHARED)
        try:                                                      # another store's "12*200" is a carton: no count here
            m._SHARED.clear()
            m._SHARED[m.shared_key("7290005201882")] = [row("טייסטרס צוייס", "200.00", "גרם", desc="טייסטרס צ'וייס 12*200גרם", store="ampm",
                                                code="7290005201882")]
            self.assertIsNone(m.count_of(row("קפה נמס טסטרס צ'ויס200ג", "200.00", "גרם", store="shufersal", code="7290005201882")))
        finally:
            m._SHARED.clear()
            m._SHARED.update(saved)
        # large: a list sold by weight or volume sets it in kilos or litres
        doc = jload(G["products"])
        self.assertEqual((doc["lists"]["cumin"]["large"], doc["lists"]["mineral_water"]["large"], doc["lists"]["pita"]["large"]),
                         ("kg", "l", "items"))
        out = basket_text("large", "cumin:large", "turmeric:large")
        self.assertRegex(line_block(out, "cumin"), r"amount: large pack = [\d.]+ kg")
        for b in ("cumin", "turmeric"):
            cost = float(re.search(rf"(?m)^ways SH: ([\d.]+) = ", line_block(out, b)).group(1))
            self.assertLess(cost, 60, b)                          # was 395.00 and 632.00: 50 and 80 "items" of 80 g

    def test_s13_sweep_findings_counts(self):
        """found by scripts/sweep.py on the 16 December files"""
        m = G["mod"]
        row = lambda name, q, unit, pkg="1", store="x", code="": dict(name=name, description="", quantity=q, unit=unit,
                                                                     units_in_package=pkg, store=store, barcode=code)
        self.assertIsNone(m.count_of(row("שקית אשפה 90*75 גליל רמי לוי", "1", "יח'", "25")))     # 90 by 75 cm, not 75 rolls
        self.assertEqual(m.count_of(row("XXLניקול שקיות אשפה לפח ענק 2*10 יחידות", "1.00", "יחידות")), 20)
        self.assertIsNone(m.count_of(row("זוג שקיות אשפה M", "1", "יח'", "12")))                 # two rolls
        self.assertIsNone(m.count_of(row("סופר מגבת ניקול 63 יחידות", "17.64", "מטרים")))          # sheets, not rolls
        self.assertEqual(m.count_of(row("מגבות נייר 6 גלילים", "6", "יח'")), 6)
        saved = dict(m._SHARED)
        try:                                                      # "500 גר 16 יח": Rami Levy's pack size 16 shows a carton
            m._SHARED.clear()
            m._SHARED[m.shared_key("7290000480442")] = [row("קוואקר שיבולת שועל שקית 500 גרם", "500", "גרם", "16.0000", "ramilevy_online",
                                                "7290000480442")]
            am = dict(row("שיבולת שועל קוואקר ש", "500.00", "גרם", "1", "ampm", "7290000480442"),
                      description="קוואקר שיבולת שועל שקית 500 גר 16 יח")
            self.assertIsNone(m.count_of(am))
        finally:
            m._SHARED.clear()
            m._SHARED.update(saved)

    def test_s15_packs_counted_in_grams(self):
        """found by scripts/sweep.py: 10 g steps counted a 125 g pack as 120 g, so 1.5 kg took 13 packs (201.50), not 12"""
        blk = line_block(basket_text("grams", "green_tea:1.5kg"), "green_tea")
        self.assertRegex(re.search(r"(?m)^ways RL: .*$", blk).group(0), r"^ways RL: 186\.00 = 12 × 15\.50 = 1\.5 kg, 124\.00 per kg \| 7290000345116 ")

    def test_s14_sweep_runs_on_any_day(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "sweep.py"), "--data", G["data"], "--amounts", "1", "large",
                            "--json"], capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        j = json.loads(p.stdout)
        self.assertEqual(j["combinations"], 2 * j["lists"] * 5)
        self.assertEqual(j["findings"], len(j["items"]))
        self.assertRegex(p.stderr, r"count: \d+ line, store and amount combinations, \d+ ways checked, \d+ findings")
        self.assertFalse([f for f in j["items"] if f["kind"] == "unread way"])

    def test_s3_short_forms_of_thawed_and_frozen(self):
        m = G["mod"]
        self.assertTrue(m.STATE_TAGS[1][1].search("בשר טחון מעובד מופ מוכשר"))
        self.assertTrue(m.STATE_TAGS[1][1].search("רוסטביף מוכשר מעובד מופש"))
        self.assertFalse(m.STATE_TAGS[1][1].search("גבינה מופ.שומן מופחת"))
        self.assertTrue(m.STATE_TAGS[0][1].search("בצק שמרים מרודד מוקפ"))
        doc = jload(G["products"])
        it = next(x for x in doc["lists"]["ground_beef"]["items"] if x["code"] == "7290009012866")
        self.assertIn("thawed", it["tags"])
        L = doc["lists"]["ground_beef"]
        it["tags"] = []                                           # the name alone tags it, without the saved tag
        p = os.path.join(G["tmp"], "products-mof.json")
        jdump(doc, p)
        blk = line_block(basket_text("mof", "ground_beef:1kg", products=p), "ground_beef")
        row = re.search(r"(?m)^7290009012866 \|.*$", blk).group(0)
        self.assertIn(" U", row)
        self.assertTrue(row.endswith("T"), row)
        self.assertEqual(L["unsure_tags"][:2], ["frozen", "thawed"])

    def test_s4_whole_piece_above_the_amount(self):
        m = G["mod"]
        self.assertEqual(m.piece_kg(dict(name="סלמון קוהו פילה 1.4-1.8", description="")), (1.4, 1.8))
        self.assertIsNone(m.piece_kg(dict(name="פילה אמנון קפוא 7-9", description="")))
        blk = line_block(basket_text("piece", "salmon:0.5kg"), "salmon")
        self.assertNotRegex(re.search(r"(?m)^ways TT: .*$", blk).group(0), "7290001918951")
        self.assertRegex(blk, r"(?m)^whole pieces TT: 1, .*118\.86 = 1 whole piece of 1\.4-1\.8 kg, priced at the smallest: "
                              r"1\.4 kg × 84\.90 \(\+0\.9 kg over 0\.5 kg\) \| 7290001918951 ")

    def test_s5_same_amount_in_one_bigger_pack(self):
        blk = line_block(basket_text("coffee2", "turkish_coffee:2"), "turkish_coffee")
        line = re.search(r"(?m)^ways \(common size 100 g\) RL: .*$", blk).group(0)
        self.assertRegex(line, r"^ways \(common size 100 g\) RL: 20\.00 = 2 × 10\.00 = 2 packs .*\|\| SAME AMOUNT IN BIGGER PACKS "
                               r"12\.90 = 1 × 12\.90 = 1 packs \| 7290005201882 .*\(1 × 200 g = 200 g; the first way: 2 × 100 g = 200 g for 20\.00\)")
        skill = open(os.path.join(ROOT, "SKILL.md"), encoding="utf-8").read()
        self.assertIn("same total amount", skill)

    def test_s6_choose_a_mix_for_one_line(self):
        out = basket_text("mixb", "cumin:large")
        rows = [ln for ln in run("list", "show", "cumin", "--store", "RL", "--basket", "mixb")[1].splitlines()[1:] if ln.startswith("ACCEPT")]
        a, b = (ln.split(" | ")[1].split()[1] for ln in rows[:2])
        jrun("list", "choose", "cumin", "RL", a, "--qty", "1", "--basket", "mixb")
        code, j, _ = jrun("list", "choose", "cumin", "RL", b, "--qty", "2", "--add", "--basket", "mixb")
        self.assertIn("the line's mix in RL: 2 products", j["recorded"][0])
        w = jload(os.path.join(G["data"], "work", "mixb.json"))
        ch = w["lines"]["cumin"]["choices"]["ramilevy_online"]
        self.assertEqual([p["code"] for p in ch["parts"]], [a, b])
        self.assertAlmostEqual(ch["cost"], sum(p["cost"] for p in ch["parts"]), 2)
        jrun("list", "choose", "cumin", "RL", a, "--qty", "1", "--basket", "mixb")      # without --add: replaced
        w = jload(os.path.join(G["data"], "work", "mixb.json"))
        self.assertNotIn("parts", w["lines"]["cumin"]["choices"]["ramilevy_online"])

    def test_s7_products_word_and_search_hint(self):
        for word in ("ביצה", "ביצים", "eggs", "egg"):
            code, out, err, _ = run("products", word)
            self.assertEqual(code, 0, err)
            j = json.loads(out.splitlines()[0])
            self.assertIn("eggs_L", out, word)
            self.assertLess(j["count"], j["of"])
        code, j, err = jrun("search", "ביצים")
        self.assertIn("eggs_L", j["saved_lists_that_may_fit"])
        self.assertIn("SAVED LISTS THAT MAY FIT: eggs_L", err)

    def test_s8_short_output_drops_nothing_without_a_count(self):
        args = ("short", "cottage:3", "salmon:0.5kg", "turkish_coffee:2", "trash_bags:50u", "pita:10u")
        short = basket_text(*args, full=False)
        full = basket_text(*args)
        self.assertLess(len(short.splitlines()), len(full.splitlines()) / 2)
        for lid in ("cottage", "salmon", "turkish_coffee", "trash_bags", "pita"):
            b = line_block(short, lid)
            n = int(re.search(r"(?m)^count: (\d+) products", line_block(full, lid)).group(1))
            self.assertRegex(b, rf"(?m)^table: {n} products, not printed: `list show {lid} --basket short`")
            for wl in re.findall(r"(?m)^ways .*$", line_block(full, lid)):
                self.assertIn(wl, b)                                         # every ways line is the same
            for m_ in re.finditer(r"(?m)^could be cheaper (\w\w): (\d+) of (\d+) .*$", b):
                self.assertGreater(int(m_.group(2)), 0)
                if int(m_.group(2)) < int(m_.group(3)):
                    self.assertIn(f"`list show {lid} --store {m_.group(1)} --basket short`", m_.group(0))
            for m_ in re.finditer(r"(?m)^could be cheaper: none .* in (.*) \(not printed: `list show (\w+) --store S --basket short`\)$", b):
                self.assertEqual(m_.group(2), lid)
                self.assertRegex(m_.group(1), r"^[A-Z]{2} \d+(, [A-Z]{2} \d+)*$")
        short_err = G["basket_err"]
        basket_text(*args)
        self.assertEqual(short_err.strip().splitlines()[-1], G["basket_err"].strip().splitlines()[-1])     # the same counts
        hidden = re.search(r"(?m)^(\d+) more usable deals on rows not printed", short)
        shown = len(re.findall(r"(?m)^[A-Z]{2}\d+ \(", short))
        self.assertEqual(shown + (int(hidden.group(1)) if hidden else 0), len(re.findall(r"(?m)^[A-Z]{2}\d+ \(", full)))

    def test_s9_condition_and_reward_across_two_products(self):
        m = G["mod"]
        a = dict(barcode="7290000000017", shelf_price=20.0, sold_by_weight=False, name="a", description="")
        b = dict(barcode="7290000000024", shelf_price=12.0, sold_by_weight=False, name="b", description="")
        d = self.deal("9", "1+1 על המגוון", [[dict(reward_type="0")], [dict(barcode="7290000000024", reward_type="10", discount_rate="100")]])
        book = self.fake_book("tivtaam", d, [a, b])
        pool = [(1, 20.0, "20.00", a["barcode"], "a", None, a, None), (1, 12.0, "12.00", b["barcode"], "b", None, b, None)]
        sk = {"9": "this product is in one group only"}
        m.cross_sets(book, "tivtaam", pool, sk)
        self.assertEqual(pool[-1][:2], (2, 20.0))                # buy a, get b free: two products for 20.00
        self.assertNotIn("9", sk)
        self.assertEqual(m.cheapest_mix([o[:6] for o in m.mix_pool(pool)], 2)[0], 20.0)

    def test_s10_partial_is_not_a_failure(self):
        self.assertEqual(G["update"][0], 0)
        self.assertEqual(G["update"][1]["stores"]["shufersal"]["status"], "PARTIAL")
        readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
        self.assertRegex(readme, r"Python 3\.9")

    def test_s11_bag_sizes_and_pita_kinds(self):
        doc = jload(G["products"])
        tb = doc["lists"]["trash_bags"]["items"]
        self.assertTrue(all(any(t.startswith("bag_") for t in it.get("tags", [])) for it in tb))
        self.assertIn("bag_xxl", next(it for it in tb if it["code"] == "7296073731726")["tags"])
        self.assertEqual(doc["lists"]["pita"]["unsure_tags"], ["mini", "spelt"])
        blk = line_block(basket_text("pitas", "pita:10u"), "pita")
        ways = " ".join(re.findall(r"(?m)^ways .*$", blk))
        self.assertNotIn("כוסמין", ways)
        self.assertNotRegex(ways, r"מיני|ביס")
        blk = line_block(basket_text("bags", "trash_bags:50u"), "trash_bags")
        self.assertRegex(re.search(r"(?m)^ways SH: .*$", blk).group(0), r"\[(2X|X|Lg|Md|Sm|\?S)\]")

    def test_s12_public_text(self):
        doc = jload(os.path.join(ROOT, "tests", "user-14.json"))
        self.assertNotIn("user's own", json.dumps(doc, ensure_ascii=False))
        self.assertNotIn("ChatGPT", open(os.path.join(ROOT, "BUILD-SPEC.md"), encoding="utf-8").read())


class Review4(unittest.TestCase):
    """Faults found in the third review on 16 December; each test fails without its fix."""

    def test_t1_sizes_from_the_name_and_grams_as_millilitres(self):
        m = G["mod"]
        basmati = dict(name='אורז בסמטי 1 ק"ג מאסטר שף', description="", quantity="1", unit="יח'", shelf_price=8.9,
                       sold_by_weight=False, barcode="7290107974806")
        self.assertEqual(m.comparable_size(basmati, "kg", None, False), (1.0, "size from the name"))
        bag5 = dict(basmati, name='טריז\'רז אורז בסמטי 5 ק"ג', quantity="5", shelf_price=29.6)
        self.assertEqual(m.comparable_size(bag5, "kg", None, False)[0], 5.0)      # 5 "units" in the file are the 5 kilos
        jug = dict(basmati, name="יוגורט בכד 4% 1.5 ל", quantity="1.5", unit="ליטר", shelf_price=21.9)
        self.assertEqual(m.comparable_size(jug, "kg", None, True), (1.5, "ml read as g"))
        self.assertIsNone(m.comparable_size(jug, "kg", None, False)[0])
        out = basket_text("t1", "basmati:1kg", "plain_yogurt:2kg")
        self.assertRegex(re.search(r"(?m)^ways RL: .*$", line_block(out, "basmati")).group(0),
                         r"^ways RL: 8\.90 = 1 × 8\.90 = 1 kg, 8\.90 per kg \| 7290107974806 .*\(size from the name\)")   # was 9.80
        self.assertIn("(ml read as g)", line_block(out, "plain_yogurt"))
        for blk in (line_block(out, "basmati"), line_block(out, "plain_yogurt")):
            for m_ in re.finditer(r"(?m)^not comparable (\w\w): (\d+) fitting products not in the ways for this amount: (.*)$", blk):
                self.assertEqual(len(m_.group(3).split(" || ")), int(m_.group(2)))
                self.assertTrue(all(re.search(r"\(.+\)$", x) for x in m_.group(3).split(" || ")))   # each with its reason

    def test_t2_no_store_looks_empty(self):
        out = basket_text("t2", "sour_cream:large", "toothpaste:large", full=False)
        for lid in ("sour_cream", "toothpaste"):
            blk = line_block(out, lid)
            self.assertNotIn("none from counted products", blk)                   # four stores printed it at 0.35 kg
            for S in ("SH", "SO", "TT", "AM", "RL"):
                self.assertRegex(blk, rf"(?m)^ways {S}: \d")

    def test_t3_tier_word_in_a_product_name(self):
        m = G["mod"]
        self.assertEqual(m.club_words("54.90 פיירי למדיח הכל ב/1פלטינום/פל-ישיר"), [])
        self.assertIn("פלטינה", m.club_words("הנחה 10% על ירקות בשקילה מועדון 55פלטינה"))
        self.assertEqual(m.club_words("תו זהב 5% הנחה מותג שופרסל"), ["תו זהב"])

    def test_t4_check_compares_the_same_total_amount(self):
        m = G["mod"]
        cup = dict(shelf_price=8.3, sold_by_weight=False, size_basis="kg", size_value=0.2)
        amt = dict(packs=1, kg=None, basis="kg", value=1.2)              # the choice: one pack of 8 × 150 g
        self.assertEqual(m.amount_cost(cup, amt, 8, "pack"), 49.8)       # six cups for 1.2 kg, not one cup at 8.30
        jug = dict(cup, size_basis="l", size_value=1.5, shelf_price=21.9)
        self.assertEqual(m.amount_cost(jug, amt, None, "pack"), 21.9)
        nosize = dict(shelf_price=8.3, sold_by_weight=False)
        self.assertIsNone(m.amount_cost(nosize, amt, None, "pack"))      # how much it holds is unknown: never one pack

    def test_t5_bulk_mark_keeps_settled_products(self):
        basket_text("t5", "cottage:1")
        code = "7290000041445"
        jrun("list", "mark", "cottage", "reject", f"{code}@SH", "--reason", "not this one", "--basket", "t5")
        c, j, err = jrun("list", "mark", "cottage", "accept", "--match", "קוטג", "--basket", "t5")
        self.assertGreaterEqual(j["skipped_settled"], 1)
        self.assertIn("skipped: already settled", err)
        w = jload(os.path.join(G["data"], "work", "t5.json"))
        p = w["lines"]["cottage"]["products"][f"shufersal:{code}"]
        self.assertEqual((p["outcome"], p["reason"]), ("reject", "not this one"))
        jrun("list", "mark", "cottage", "accept", f"{code}@SH", "--basket", "t5")         # by its code it changes
        p = jload(os.path.join(G["data"], "work", "t5.json"))["lines"]["cottage"]["products"][f"shufersal:{code}"]
        self.assertEqual((p["outcome"], p["reason"]), ("accept", ""))

    def test_t6_deal_text_names_another_size_or_brand(self):
        m = G["mod"]
        mantini = dict(name="ספגטי 500 גרם MANTINI", description="", quantity="500", unit="גרם", sold_by_weight=False,
                       barcode="7296073707356")
        self.assertIn("names 400 g", m.text_names_other("4ב10 פסטות 400 גרם /Favelli/Poplino", mantini))
        poplino = dict(mantini, name="פסטה ספגטי Poplino 400", quantity="400")
        self.assertIsNone(m.text_names_other("4ב10 פסטות 400 גרם /Favelli/Poplino", poplino))
        soft = dict(mantini, name="מרכך מרוכז סוד כחול850מל", quantity="850", unit='מ"ל')
        self.assertIsNone(m.text_names_other('2ב25 מרכך מרוכז לכביסה 850-900מ"ל', soft))        # a range
        tube = dict(mantini, name="קולגייט אופטיק וייט 75מל", quantity="75", unit='מ"ל')
        self.assertIsNone(m.text_names_other("2ב25 משחת שיניים אופטיק וויט 100 גר", tube))      # grams against ml
        blk = line_block(basket_text("t6", "spaghetti:4"), "spaghetti")
        self.assertRegex(blk, r'(?m)^deals not in the ways SH: .*"4ב10 פסטות 400 גרם /Favelli/Poplino" \(the text names 400 g; '
                              r'this product is 500 g: not computed for it \(7296073707356 ')
        self.assertNotRegex(re.search(r"(?m)^ways \(common size 500 g\) SH: .*$", blk).group(0).split(" || ")[0], "7296073707356")

    def test_t7_laundry_powder_list(self):
        L = jload(G["products"])["lists"]["laundry_powder"]
        self.assertEqual(len(L["items"]), 38)
        self.assertIn("two independent searches", L["checked"])
        self.assertIn("Vanish", L["fits"])
        self.assertNotIn("7290112005052", {it["code"] for it in L["items"]})          # Vanish powder is not detergent
        self.assertIn("7290112005052", L["other_matches"])
        self.assertEqual(L["large"], "kg")

    def test_t10_found_by_the_new_sweep_check(self):
        m = G["mod"]
        cup = dict(name="יוגורט תנובה נטול לקטוז 3% שומן 200 גרם", description="", quantity="200", unit='ק"ג', shelf_price=5.3,
                   sold_by_weight=False)
        sz, note = m.comparable_size(cup, "kg", {"per kilo": 20.0}, False)      # the file says 200 kilos
        self.assertEqual(sz, 0.2)
        self.assertIn("size from the name; the file says 200 kg", note)
        blk = line_block(basket_text("t10", "red_pepper:10u", full=False), "red_pepper")
        self.assertNotIn("none from counted products", blk)
        self.assertRegex(blk, r"(?m)^not comparable SH: \d+ fitting products .*sold by weight at [\d.]+/kg; the amount is in items: ask for kilos")

    def test_t9_sweep_lists_cheaper_products_and_empty_stores(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "sweep.py"), "--help"], capture_output=True, text=True)
        self.assertIn("cheaper product", p.stdout)
        self.assertIn("no way", p.stdout)


class Help(unittest.TestCase):
    def test_help_everywhere(self):
        cmds = [[], ["update"], ["status"], ["products"], ["products", "save"], ["basket"], ["search"], ["barcode"], ["weighed"],
                ["deals"], ["clubs"], ["list"], ["list", "start"], ["list", "add"], ["list", "show"], ["list", "mark"],
                ["list", "choose"], ["list", "check"], ["list", "total"]]
        for c in cmds:
            code, out, err, _ = run(*c, "--help")
            self.assertEqual(code, 0, c)
            self.assertIn("usage:", out, c)
        _, out, _, _ = run("--help")
        for word in ("NIS", "kilo", "Nkg", "Nu", "large", "Exit codes"):
            self.assertIn(word, out)
        _, out, _, _ = run("list", "choose", "--help")
        self.assertIn("kilos for a product sold by weight", out)

    def test_status_clubs_weighed_products(self):
        code, j, err = jrun("status")
        self.assertEqual(j["count"], 5)
        code, j, err = jrun("clubs")
        self.assertIn("tivtaam", j["clubs_by_store"])
        self.assertTrue(any(c["club_id"] == "1" for c in j["clubs_by_store"]["tivtaam"]["clubs"]))
        code, j, err = jrun("weighed", "--store", "RL")
        self.assertTrue(j["count"] > 0 and all(p["sold_by_weight"] for p in j["products"]))
        code, out, err, _ = run("products")
        self.assertRegex(err, r"count: \d+ lists")

    def test_lookup_without_update(self):
        code, out, err, j = run("basket", "x", "cottage", data=tmpdir("nothing"))
        self.assertEqual(code, 1)
        self.assertIn("run `collect.py update` first", j["error"])

    def test_zz_repo_untouched(self):
        self.assertEqual(snapshot_repo(), G["snapshot"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
