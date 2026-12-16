#!/usr/bin/env python3
"""Grocery compare collector: downloads the official Israeli supermarket price and deal files,
answers lookups, keeps the saved product lists and the working list, and adds up.

It never ranks for the agent, never orders, never pays and never signs in to a user's account.
The only sign-ins are the price portal's public user names in stores.json.

Python 3.9 or newer, standard library only. Paths are relative to this script's folder:
products.json and stores.json sit in the skill folder, one level above scripts/.
Downloads, the parsed cache, the last status and the working lists go to a temporary folder
(see --data); nothing depends on an earlier run.

Every command prints JSON to standard output and one count line to standard error, except
`basket` (a flat table by default, --json for JSON) and `list show` (JSON header, then one row
per product). Every list carries its count. Prices are in shekels (NIS, the ₪ sign).
"""
import argparse
import html
import http.client
import http.cookiejar
import io
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import xml.parsers.expat
import zipfile
import zlib
try:
    import fcntl                     # Unix: one update at a time per data folder
except ImportError:                  # pragma: no cover
    fcntl = None
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STORES_FILE = os.environ.get("GROCERY_COMPARE_STORES") or os.path.join(ROOT, "stores.json")
PRODUCTS = os.environ.get("GROCERY_COMPARE_PRODUCTS") or os.path.join(ROOT, "products.json")

UA = "grocery-compare/1.0 (reads the public price files)"
MAX_DOWNLOAD = 80 * 1024 * 1024      # one downloaded file, compressed
MAX_XML = 300 * 1024 * 1024          # one file after decompression
MAX_PAGE = 16 * 1024 * 1024          # a listing page or file list
BIG_DEAL = 1500                      # rule 3: a deal over this many products is a store note
KSTEP = 1000                         # packs by weight or volume are counted in grams or millilitres (10 g steps counted 125 g as 120 g)
CHECK_SIZE_FACTOR = 3.0              # rule 31: price per item this far from the line's median
COUNT_DROP = 0.9                     # PARTIAL below 90% of the expected product count

try:
    CFG = json.load(open(STORES_FILE, encoding="utf-8"))
except (OSError, ValueError) as e:
    print(json.dumps({"error": f"cannot read stores.json beside the skill: {e}"}))
    print("count: 0 (error)", file=sys.stderr)
    sys.exit(2)
STORES = CFG["stores"]
SID = {s["id"]: s for s in STORES}
SHORT = {s["id"]: s["short"] for s in STORES}
DEFAULT_IDS = [s["id"] for s in STORES if not s.get("optional")]
FILE_RE = re.compile(r"(?i)^(pricefull|price|promofull|promo)(\d{13})-(\d+(?:-\d+){1,3})(?:\.(?:xml|gz|zip))?$")


# ---------------------------------------------------------------- output helpers
def die(msg, code=2, **extra):
    print(json.dumps(dict(error=msg, **extra), ensure_ascii=False, indent=1))
    print("count: 0 (error)", file=sys.stderr)
    sys.exit(code)


def out(obj, count_line, code=0):
    print(json.dumps(obj, ensure_ascii=False, indent=1))
    print(count_line, file=sys.stderr)
    sys.exit(code)


def num(s):
    try:
        return float(str(s).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- time and folders
def israel_now():
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Jerusalem"))
    except Exception:            # no time-zone data: Israel standard time
        return datetime.now(timezone(timedelta(hours=2)))


def today():
    t = os.environ.get("GROCERY_COMPARE_TODAY")
    return re.sub(r"\D", "", t) if t else israel_now().strftime("%Y%m%d")


def work_root(args=None):
    d = getattr(args, "data", None) or getattr(args, "out", None) or os.environ.get("GROCERY_COMPARE_WORK")
    if not d:
        uid = os.getuid() if hasattr(os, "getuid") else "user"
        d = os.path.join(tempfile.gettempdir(), f"grocery-compare-{uid}")
    d = os.path.abspath(d)
    os.makedirs(d, mode=0o700, exist_ok=True)
    if hasattr(os, "getuid") and os.stat(d).st_uid != os.getuid():
        die(f"the data folder {d} belongs to another user; choose another with --data DIR", 2)
    return d


class Paths:
    def __init__(self, args):
        self.root = work_root(args)
        self.files = os.path.join(self.root, "files")
        self.cache = os.path.join(self.root, "cache")
        self.work = os.path.join(self.root, "work")
        self.status = os.path.join(self.root, "status.json")


def ts_key(stamp):
    """'20261215-004004' / '202612150521' / '20261215-020' -> 'YYYYMMDDHHMMSS'."""
    d = re.sub(r"\D", "", stamp)
    return (d + "000000")[:14]


def iso(key):
    return f"{key[:4]}-{key[4:6]}-{key[6:8]}T{key[8:10]}:{key[10:12]}:{key[12:14]}"


def same_id(a, b):
    try:
        return int(a) == int(b)
    except (TypeError, ValueError):
        return str(a).strip() == str(b).strip()


def parse_name(fname):
    """Rule 11. Four parts after the chain id: sub-chain, branch, date, time. Two parts: branch, timestamp."""
    fname = fname.strip().rsplit("/", 1)[-1]
    m = FILE_RE.match(fname)
    if not m:
        return None
    typ, chain, parts = m.group(1).lower(), m.group(2), m.group(3).split("-")
    if len(parts) == 4:
        sub, store, stamp = parts[0], parts[1], parts[2] + parts[3]
    elif len(parts) == 3:        # SUB-STORE-DATETIME
        sub, store, stamp = parts[0], parts[1], parts[2]
    elif len(parts) == 2:        # STORE-DATETIME (Rami Levy)
        sub, store, stamp = None, parts[0], parts[1]
    else:
        return None
    if len(re.sub(r"\D", "", stamp)) < 8:
        return None
    return dict(type=typ, chain=chain, sub=sub, store=store, ts=ts_key(stamp), name=fname)


def store_ids(vals, allow_optional=True, default=None):
    """Store ids accept the id, the store number and the short name (SH, SO, TT, AM, RL, CF)."""
    if not vals:
        return list(default if default is not None else DEFAULT_IDS)
    res = []
    for v in vals:
        hit = [s["id"] for s in STORES if v.lower() in (s["id"], s["short"].lower()) or same_id(s["store_id"], v)]
        if not hit:
            die(f"unknown store {v!r}; use one of {[s['id'] for s in STORES]}, the store number or {list(SHORT.values())}", 2)
        res += [h for h in hit if h not in res]
    return res


# ---------------------------------------------------------------- network
class Blocked(Exception):
    def __init__(self, host, detail):
        super().__init__(detail)
        self.host, self.detail = host, detail


class FetchError(Exception):
    pass


def mapped(url):
    """Tests only: GROCERY_COMPARE_URL_MAP is a JSON object of URL prefixes to replace."""
    m = os.environ.get("GROCERY_COMPARE_URL_MAP")
    if m:
        for a, b in json.loads(m).items():
            if url.startswith(a):
                return b + url[len(a):]
    return url


def host_of(url):
    return urllib.parse.urlsplit(url).hostname or url


def read_capped(r, cap):
    chunks, n = [], 0
    while True:
        b = r.read(1 << 20)
        if not b:
            break
        n += len(b)
        if n > cap:
            raise FetchError(f"download larger than {cap // (1024 * 1024)} MB: refused")
        chunks.append(b)
    return b"".join(chunks)


def http_get(opener, url, data=None, cap=MAX_DOWNLOAD, timeout=90):
    """One request. A proxy refusal raises Blocked(host); everything else from the store raises FetchError."""
    host = host_of(url)
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(mapped(url), data=body, headers={"User-Agent": UA})
    try:
        with opener.open(req, timeout=timeout) as r:
            return read_capped(r, cap), r.geturl()
    except urllib.error.HTTPError as e:
        raise FetchError(f"{host} answered HTTP {e.code} {e.reason}")
    except urllib.error.URLError as e:
        why = e.reason
        text = str(why)
        if "Tunnel connection failed" in text or "ProxyError" in text:
            raise Blocked(host, f"ProxyError: {text}")
        if isinstance(why, socket.gaierror):
            raise FetchError(f"cannot resolve {host} ({text}); if your computer limits network access, allow {host}")
        if "CERTIFICATE_VERIFY_FAILED" in text:
            raise FetchError(f"cannot reach {host}: {text}; this Python's certificate list lacks the site's root "
                             "certificate: update the system certificates or point SSL_CERT_FILE at a full list "
                             "(never turn the check off)")
        raise FetchError(f"cannot reach {host}: {text}")
    except OSError as e:
        text = str(e)
        if "Tunnel connection failed" in text:
            raise Blocked(host, f"ProxyError: {text}")
        raise FetchError(f"cannot reach {host}: {type(e).__name__}: {text}")
    except http.client.HTTPException as e:
        raise FetchError(f"{host}: broken answer: {type(e).__name__}: {e}")


def fetch(opener, url, data=None, cap=MAX_DOWNLOAD):
    """A request with one retry; a blocked host is never retried."""
    try:
        return http_get(opener, url, data, cap)
    except FetchError:
        time.sleep(float(os.environ.get("GROCERY_COMPARE_RETRY_WAIT", "2")))
        return http_get(opener, url, data, cap)


def new_opener(cookies=False):
    hs = [urllib.request.HTTPSHandler(context=ssl.create_default_context())]
    if cookies:
        hs.append(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    return urllib.request.build_opener(*hs)


def unpack(raw):
    """Rule 24: the format comes from the first bytes, never from the name. Sizes are capped."""
    if raw[:2] == b"\x1f\x8b":
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            data = d.decompress(raw, MAX_XML + 1)
        except zlib.error as e:
            raise FetchError(f"broken gzip file: {e}")
        if len(data) > MAX_XML:
            raise FetchError("file larger than the size limit after decompression: refused")
        if not d.eof:
            raise FetchError(f"download incomplete: the gzip file ends early ({len(raw)} bytes received)")
        return data
    if raw[:2] == b"PK":
        try:
            z = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile as e:
            raise FetchError(f"broken ZIP archive: {e}")
        members = [i for i in z.infolist() if not i.is_dir()]
        if not members:
            raise FetchError("empty ZIP archive")
        if members[0].file_size > MAX_XML:
            raise FetchError("ZIP member larger than the size limit: refused")
        try:
            with z.open(members[0]) as f:      # read in memory; the member's name is never used as a path
                data = f.read(MAX_XML + 1)
        except (zipfile.BadZipFile, zlib.error, EOFError) as e:
            raise FetchError(f"broken ZIP archive: {e}")
        if len(data) > MAX_XML:
            raise FetchError("ZIP member larger than the size limit: refused")
        return data
    return raw


# ---------------------------------------------------------------- sources
def chain_files(st, names):
    """Keep the files of this store (chain id and branch, never the sub-chain: rule 11)."""
    res = []
    for n, extra in names:
        p = parse_name(n)
        if p and p["chain"] == st["chain_id"] and same_id(p["store"], st["store_id"]):
            p.update(extra)
            res.append(p)
    return res


def pick(files):
    """Rule 1 and 11: newest full file by the timestamp in the name, then every change file newer than it."""
    want = []
    for full_t, chg_t in (("pricefull", "price"), ("promofull", "promo")):
        fulls = sorted([f for f in files if f["type"] == full_t], key=lambda f: f["ts"])
        if fulls:
            want.append(fulls[-1])
        floor = fulls[-1]["ts"] if fulls else ""
        want += sorted([f for f in files if f["type"] == chg_t and f["ts"] > floor], key=lambda f: f["ts"])
    return want


class Downloader:
    """Lists and downloads one store's files into files/<store>/ under local names built from the parsed name."""

    def __init__(self, paths, st, log):
        self.p, self.st, self.log = paths, st, log
        self.dir = os.path.join(paths.files, st["id"])
        os.makedirs(self.dir, exist_ok=True)
        self.manifest_path = os.path.join(self.dir, "manifest.json")
        try:
            self.manifest = json.load(open(self.manifest_path, encoding="utf-8"))
        except (OSError, ValueError):
            self.manifest = {}

    def local_name(self, f):
        return f"{f['type']}-{f['ts']}.xml"

    def have(self, f):
        ln = self.local_name(f)
        return ln in self.manifest and os.path.exists(os.path.join(self.dir, ln))

    def save(self, f, raw):
        """Records a file only when it decompresses and parses; anything else raises FetchError with the true reason."""
        data = unpack(raw)
        try:
            check_xml(data)
        except (ValueError, xml.parsers.expat.ExpatError) as e:
            raise FetchError(f"unreadable XML ({len(raw)} bytes received): {e}")
        ln = self.local_name(f)
        write_atomic(os.path.join(self.dir, ln), data)
        self.manifest[ln] = dict(name=f["name"], type=f["type"], ts=f["ts"], chain=f["chain"], sub=f["sub"], store=f["store"],
                                 downloaded=israel_now().isoformat(timespec="seconds"), bytes=len(raw))
        write_atomic(self.manifest_path, json.dumps(self.manifest, ensure_ascii=False, indent=1).encode("utf-8"))

    def get(self, f, attempts):
        """Download and record one file; each attempt is a function returning the raw bytes. The last error is raised."""
        for n, attempt in enumerate(attempts, 1):
            try:
                self.save(f, attempt())
                return
            except FetchError as e:
                if n == len(attempts):
                    raise
                self.log.append(f"{f['name']}: {e}; trying again")
                time.sleep(float(os.environ.get("GROCERY_COMPARE_RETRY_WAIT", "2")))

    def run(self):
        kind = self.st["source"]
        if kind == "shufersal":
            return self.shufersal()
        if kind == "portal":
            return self.portal()
        if kind == "carrefour":
            return self.carrefour()
        raise FetchError(f"unknown source type {kind!r} in stores.json")

    # -- Shufersal: one listing page per file type; links expire after about 25 minutes (rule 2)
    def shufersal_list(self, opener, cat):
        url = self.st["list_url"].format(cat=cat, store=int(self.st["store_id"]))
        page, _ = fetch(opener, url, cap=MAX_PAGE)
        h = page.decode("utf-8", "replace")
        rows = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", h, re.S):
            a = re.search(r'<a href="(https?://[^"]+)"', tr)
            if not a:
                continue
            cells = [html.unescape(c).strip() for c in re.findall(r"<td[^>]*>([^<]*)</td>", tr)]
            name = next((c for c in cells if parse_name(c)), None)
            if not name:
                continue
            link = html.unescape(a.group(1))
            if host_of(link) not in self.st["hosts"]:
                self.log.append(f"link to an unexpected host skipped: {host_of(link)}")
                continue
            rows.append((name, dict(link=link, cat=cat)))
        return chain_files(self.st, rows)

    def shufersal(self):
        opener = new_opener()
        listed, problems = [], []
        for typ, cat in (("pricefull", 2), ("promofull", 4), ("price", 1), ("promo", 3)):
            try:
                files = self.shufersal_list(opener, cat)
            except FetchError as e:
                problems.append((typ, f"listing failed: {e}"))
                continue
            listed += files
            for f in [x for x in pick(files) if not self.have(x)]:
                def relisted(f=f, cat=cat):    # an expired link or a broken file: list again, download the new link
                    g = {x["name"].lower(): x for x in self.shufersal_list(opener, cat)}.get(f["name"].lower())
                    if not g:
                        raise FetchError("the file is no longer listed")
                    return http_get(opener, g["link"])[0]
                try:
                    self.get(f, [lambda f=f: http_get(opener, f["link"])[0], relisted])
                except FetchError as e:
                    problems.append((typ, f"{f['name']}: {e}"))
        return listed, problems

    # -- the shared portal (rule 23)
    def portal(self):
        base = self.st["portal"].rstrip("/")
        opener = new_opener(cookies=True)

        def token(page):
            tag = re.search(r"<meta[^>]*csrftoken[^>]*>", page)
            m = re.search(r'content="([^"]+)"', tag.group(0)) if tag else None
            return m.group(1) if m else None

        page, _ = fetch(opener, base + "/login", cap=MAX_PAGE)
        t = token(page.decode("utf-8", "replace"))
        if not t:
            raise FetchError("not signed in: no csrftoken on the portal's sign-in page")
        page, where = fetch(opener, base + "/login/user", dict(username=self.st["user"], password="", r="", csrftoken=t), cap=MAX_PAGE)
        if "/login" in urllib.parse.urlsplit(where).path:
            raise FetchError(f"not signed in: the portal stayed on {urllib.parse.urlsplit(where).path} for public user {self.st['user']}")
        t2 = token(page.decode("utf-8", "replace")) or t
        form = dict(sEcho=1, iColumns=5, sColumns=",,,,", iDisplayStart=0, iDisplayLength=100000, mDataProp_0="fname",
                    mDataProp_1="typeLabel", mDataProp_2="size", mDataProp_3="ftime", mDataProp_4="", sSearch="",
                    iSortingCols=0, cd="/", csrftoken=t2)
        raw, where = fetch(opener, base + "/file/json/dir", form, cap=MAX_PAGE)
        if "/login" in urllib.parse.urlsplit(where).path:
            raise FetchError("not signed in: the file list sent us back to the sign-in page")
        try:
            rows = json.loads(raw)["aaData"]
        except (ValueError, KeyError, TypeError):
            raise FetchError("the portal's file list is not the expected JSON")
        names = [((x.get("fname") or x.get("name") or ""), {}) for x in rows if isinstance(x, dict)]
        listed = chain_files(self.st, names)
        problems = []
        for f in [x for x in pick(listed) if not self.have(x)]:
            url = base + "/file/d/" + urllib.parse.quote(f["name"])
            try:
                self.get(f, [lambda url=url: http_get(opener, url)[0]] * 2)
            except FetchError as e:
                problems.append((f["type"], f"{f['name']}: {e}"))
        return listed, problems

    # -- Carrefour: one page with today's folder and a JSON list of names
    def carrefour(self):
        base = self.st["list_url"].rstrip("/")
        opener = new_opener()
        page, _ = fetch(opener, base + "/", cap=MAX_PAGE)
        h = page.decode("utf-8", "replace")
        m = re.search(r"const\s+path\s*=\s*'(\d{8})'", h)
        if not m:
            raise FetchError("Carrefour's page has no folder name (const path)")
        folder = m.group(1)
        names = [(n, {}) for n in re.findall(r'"name"\s*:\s*"([^"]+)"', h)]
        listed = chain_files(self.st, names)
        problems = []
        for f in [x for x in pick(listed) if not self.have(x)]:
            url = f"{base}/{folder}/{urllib.parse.quote(f['name'])}"
            try:
                self.get(f, [lambda url=url: http_get(opener, url)[0]] * 2)
            except FetchError as e:
                problems.append((f["type"], f"{f['name']}: {e}"))
        return listed, problems


# ---------------------------------------------------------------- parsing
def write_atomic(path, data):
    """Write through a temporary file unique to this process, then rename: two runs never share a temporary name."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".part-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def check_xml(b):
    """Parse without building a tree: the whole file must be well-formed, with no DTD or entities."""
    p = xml.parsers.expat.ParserCreate()
    p.Parse(xml_text(b).encode("utf-8"), True)


def load_xml(path):
    with open(path, "rb") as fh:
        b = fh.read(MAX_XML + 1)
    return ET.fromstring(xml_text(b))


def xml_text(b):
    if len(b) > MAX_XML:
        raise ValueError("file larger than the size limit")
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        t = b.decode("utf-16")
    else:
        t = b.replace(b"\x00", b"").decode("utf-8-sig", errors="replace")
    low = t[:200000].lower()
    if "<!doctype" in low or "<!entity" in low or "<!entity" in t.lower():
        raise ValueError("refused: the file declares a DTD or entities")
    return re.sub(r"^\s*<\?xml[^>]*\?>", "", t.lstrip("﻿"))


def kids(el):
    """child elements as a dict keyed by lower-case tag (rule 5: any case)."""
    return {c.tag.lower(): (c.text or "").strip() for c in el if len(c) == 0}


def text_ci(el, *names):
    names = {n.lower() for n in names}
    for c in el.iter():
        if c.tag.lower() in names:
            return (c.text or "").strip()
    return ""


def product_row(st, x, src):
    v = kids(x)
    return dict(
        store=st["id"], barcode=v.get("itemcode", ""), name=v.get("itemname") or v.get("itemnm") or "",
        description=v.get("manufactureitemdescription") or v.get("manufactureritemdescription") or "",
        manufacturer=v.get("manufacturename") or v.get("manufacturername") or "",
        shelf_price=num(v.get("itemprice")), shelf_price_raw=v.get("itemprice", ""),
        sold_by_weight=v.get("bisweighted", "") == "1",
        quantity=v.get("quantity", ""), unit=v.get("unitqty", ""), units_in_package=v.get("qtyinpackage", ""),
        file_unit_of_measure=v.get("unitofmeasure", ""), file_unit_price=v.get("unitofmeasureprice", ""),
        price_update=v.get("priceupdatetime") or v.get("priceupdatedate") or "",
        source_file=src["name"], source_time=iso(src["ts"]),
    )


def unit_calc(row):
    """Rule 12: price per kilo, litre, unit or metre, with flags for what cannot be trusted."""
    units = CFG["units"]
    flags = []
    u = units.get(row["unit"].strip())
    q = num(row["quantity"])
    p = row["shelf_price"]
    if u is None:
        flags.append("unit_unknown")
    if not q:
        flags.append("zero_quantity")
    per, basis = None, (u or {}).get("basis")
    if row["sold_by_weight"] and p is not None:
        per, basis = p, "kg"          # a by-weight price is per kilo
    elif u and q and p is not None:
        per = round(p / (q * u["factor"]), 4)
    m = re.match(r"\s*([\d.]*)\s*(.*?)\s*$", row["file_unit_of_measure"] or "")
    fu = units.get(m.group(2).strip()) if m else None
    fq = (num(m.group(1)) if m and m.group(1) else None) or 1.0
    fp = num(row["file_unit_price"])
    file_per = None
    if fu and fp is not None and basis and fu["basis"] == basis:
        file_per = round(fp / (fq * fu["factor"]), 4)
        if per and abs(file_per - per) > max(0.02 * per, 0.011):
            flags.append("file_unit_price_differs")
    row["price_per"] = per
    row["price_per_basis"] = {"kg": "per kilo", "l": "per litre", "unit": "per unit", "m": "per metre"}.get(basis, "")
    row["file_unit_price_as_basis"] = file_per
    row["unit_flags"] = flags
    return row


def club_parse(raw):
    raw = (raw or "").strip()
    if not raw:
        return []
    clubs = []
    for part in re.split(r"[|&]", raw.replace("(", "").replace(")", "")):
        part = part.strip()
        m = re.match(r"^(\d+)\s*(?:-|=)\s*(.*)$", part)
        if m:
            clubs.append((m.group(1), m.group(2).strip()))
        elif part:
            clubs.append((part, ""))
    return clubs


CLUB_WORDS = ["מועדון", "תו זהב", "פלטינה", "פלטינום", "כרטיס", "אשראי"]
TIER_WORDS = ("פלטינה", "פלטינום")   # a tier, or a product's name (Fairy Platinum, "פלטינום"): a club only beside a club word


def club_words(text):
    """the club words a deal's text uses for a club or card; a tier word alone is a product name, never a club."""
    found = [w for w in CLUB_WORDS if w in text]
    if not any(w for w in found if w not in TIER_WORDS) and not re.search(r"חבר", text):
        found = [w for w in found if w not in TIER_WORDS]
    return found


def deal_row(st, p, src):
    def g(*tags):
        for t in tags:
            e = p.find(t)
            if e is not None:
                return (e.text or "").strip()
        return ""
    ar = p.find("AdditionalRestrictions")
    club_raw = g("ClubID") or "|".join((c.text or "").strip() for c in p.iter("ClubId"))
    clubs = club_parse(club_raw)
    coupon_field = g("AdditionalIsCoupon") or (text_ci(ar, "AdditionalIsCoupon") if ar is not None else "")
    text, remarks = g("PromotionDescription"), g("Remarks")
    reasons = (["field"] if coupon_field == "1" else []) + (["text"] if ("קופון" in text or "קופ." in text) else [])
    club_text = club_words(text + " " + remarks)
    by_field = any(c[0] not in ("0", "") for c in clubs)
    d = dict(
        store=st["id"], id=g("PromotionID", "PromotionId"), text=text, remarks=remarks,
        start_date=(g("PromotionStartDateTime") or g("PromotionStartDate"))[:10],
        end_date=(g("PromotionEndDateTime") or g("PromotionEndDate"))[:10],
        start_hour=g("PromotionStartHour"), end_hour=g("PromotionEndHour"), days=g("PromotionDays"),
        club_raw=club_raw, club_ids=[c[0] for c in clubs], club_names=[c[1] for c in clubs],
        club_deal=by_field or bool(club_text), club_by_text=bool(club_text) and not by_field, club_text=club_text,
        coupon=bool(reasons), coupon_reason=reasons, coupon_field=coupon_field,
        redemption_limit=g("RedemptionLimit"), allow_multiple_discounts=g("AllowMultipleDiscounts"),
        is_gift_item=g("IsGiftItem"), min_items_offered=g("MinNoOfItemOffered", "MinNoOfItemOfered"),
        update_time=g("PromotionUpdateTime", "PromotionUpdateDate"),
        source_file=src["name"], source_time=iso(src["ts"]), groups=[],
    )
    if p.find("Groups") is not None:                  # rule 4: groups stay
        for G in p.iter("Group"):
            gr = dict(group_id=(G.findtext("GroupID") or "").strip(), min_spend=(G.findtext("MinPurchaseAmount") or "").strip(),
                      discount_type=(G.findtext("DiscountType") or "").strip(), items=[])
            for i in G.iter("PromotionItem"):
                h = lambda t: (i.findtext(t) or "").strip()
                gr["items"].append(dict(barcode=h("ItemCode"), item_type=h("ItemType"), reward_type=h("RewardType"),
                                        min_qty=h("MinQty"), max_qty=h("MaxQty"), discount_rate=h("DiscountRate"),
                                        discounted_price=h("DiscountedPrice"), discounted_unit_price=h("DiscountedPricePerMida"),
                                        weighted=h("bIsWeighted"), is_gift_item=h("IsGiftItem")))
            d["groups"].append(gr)
    else:   # Rami Levy: one flat group; the deal's reward fields are copied to every item row
        top = dict(reward_type=g("RewardType"), min_qty=g("MinQty"), max_qty=g("MAXQTY", "MaxQty"),
                   discount_rate=g("DiscountRate"), discounted_price=g("DiscountedPrice"),
                   discounted_unit_price=g("DiscountedPricePerMida"))
        gr = dict(group_id="", min_spend=g("MinPurchaseAmount"), discount_type=g("DiscountType"), items=[])
        items_el = p.find("PromotionItems")
        for i in (items_el.iter("Item") if items_el is not None else []):
            h = lambda t: (i.findtext(t) or "").strip()
            gr["items"].append(dict(barcode=h("ItemCode"), item_type=h("ItemType"), **top, weighted=h("bIsWeighted"),
                                    is_gift_item=h("IsGiftItem")))
        d["groups"].append(gr)
    return d


def build(st, dl_dir):
    """Rule 1: the newest full file, then every newer change file in timestamp order, from the files on disk."""
    try:
        manifest = json.load(open(os.path.join(dl_dir, "manifest.json"), encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    files = []
    for ln, m in manifest.items():
        if os.path.exists(os.path.join(dl_dir, ln)):
            files.append(dict(m, path=os.path.join(dl_dir, ln)))
    plan = pick(files)
    info = dict(reasons=[], header=[], applied=[], changed_products=0, changed_deals=0)
    prods, deals = {}, {}
    changed = defaultdict(set)
    for f in plan:
        kind = "price" if f["type"].startswith("price") else "promo"
        try:
            root = load_xml(f["path"])
        except (ValueError, ET.ParseError) as e:
            info["reasons"].append(f"{kind} file unreadable: {f['name']}: {e}")
            continue
        h = dict(chain=text_ci(root, "ChainId"), sub=text_ci(root, "SubChainId"), store=text_ci(root, "StoreId"))
        for k, want_cfg, want_name in (("chain", st["chain_id"], f["chain"]), ("sub", st["sub_chain"], f["sub"]), ("store", st["store_id"], f["store"])):
            for label, want in (("stores.json", want_cfg), ("file name", want_name)):
                if want is not None and h[k] and not same_id(h[k], want):
                    info["header"].append(f"{f['name']}: header {k} {h[k]!r}, {label} {want!r}")
        is_change = f["type"] in ("price", "promo")
        if kind == "price":
            for x in root.iter():
                if x.tag.lower() == "item" and len(x):
                    r = product_row(st, x, f)
                    if not r["barcode"]:
                        continue
                    if is_change:
                        changed["price"].add(r["barcode"])
                    prods[r["barcode"]] = unit_calc(r)
        else:
            for p in root.iter("Promotion"):
                d = deal_row(st, p, f)
                if is_change:
                    changed["promo"].add(d["id"])
                deals[d["id"]] = d
        info["applied"].append(dict(name=f["name"], type=f["type"], ts=f["ts"], time=iso(f["ts"]), change=is_change))
    info["changed_products"] = len(changed["price"])
    info["changed_deals"] = len(changed["promo"])
    return prods, deals, info


# ---------------------------------------------------------------- update and status
def deal_counts(deals):
    c = Counter(deals=0, coupon=0, club=0, multi_group=0, over_1500_products=0)
    for d in deals.values():
        c["deals"] += 1
        c["coupon"] += d["coupon"]
        c["club"] += d["club_deal"]
        c["multi_group"] += len(d["groups"]) > 1
        c["over_1500_products"] += sum(len(g["items"]) for g in d["groups"]) > BIG_DEAL
    return dict(c)


def unknowns(st, prods, deals):
    """Rule 14: values not in stores.json pass through raw and are counted."""
    rm = CFG["reward_meaning"].get(st["chain_key"], {})
    dt = CFG["discount_type"].get(st["chain_key"], {})
    clubs = CFG["clubs"].get(st["chain_key"], {})
    u = defaultdict(Counter)
    for r in prods.values():
        if r["unit"].strip() not in CFG["units"]:
            u["unit"][r["unit"]] += 1
    for d in deals.values():
        for cid in d["club_ids"]:
            if cid not in clubs:
                u["club"][cid] += 1
        for g in d["groups"]:
            if g["discount_type"] and g["discount_type"] not in dt:
                u["discount_type"][g["discount_type"]] += 1
            for i in g["items"]:
                if i["reward_type"] not in rm:
                    u["reward_type"][i["reward_type"]] += 1
    return {k: dict(v.most_common(10)) for k, v in u.items()}, sum(sum(v.values()) for v in u.values())


def read_status(paths):
    try:
        return json.load(open(paths.status, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def all_hosts(ids):
    hs = []
    for sid in ids:
        for h in SID[sid]["hosts"]:
            if h not in hs:
                hs.append(h)
    return hs


def update_store(paths, st, prev):
    log = []
    dl = Downloader(paths, st, log)
    try:
        listed, problems = dl.run()
    except FetchError as e:
        listed, problems = [], [("listing", str(e))]
    reasons = []
    t = today()
    prods, deals, info = build(st, dl.dir)
    full_price = [a for a in info["applied"] if a["type"] == "pricefull"]
    if not full_price:
        why = "; ".join([p for _, p in problems] + info["reasons"]) or "no full price file listed for this store"
        return dict(store=st["id"], name=st["name"], status="FAILED", reasons=[why], as_of="", product_count=0,
                    expected_products=st.get("expected_products"), log=log)
    for typ, p in problems:
        if typ in ("price", "promo"):
            reasons.append(f"change file failed: {p}")
        elif typ == "promofull":
            reasons.append(f"deal file failed: {p}")
        elif typ == "pricefull":
            reasons.append(f"newest full price file failed, an older one is used: {p}")
        else:
            reasons.append(p)
    if not any(a["type"] == "promofull" for a in info["applied"]):
        reasons.append("no full deal file applied")
    reasons += info["reasons"]
    # rule 2: a store that lists only its newest change file
    if st.get("lists_newest_only") and not CFG.get("shufersal_cumulative_proven"):
        seen = set(prev.get("applied_names", []))
        for kind in ("price", "promo"):
            full = [a for a in info["applied"] if a["type"] == kind + "full"]
            chg = [a for a in info["applied"] if a["type"] == kind]
            if full and chg and not ({a["name"] for a in chg[:-1]} & seen):
                reasons.append(f"{kind}: change files may be missing (the store lists only its newest change file, "
                               f"{chg[-1]['name']}; earlier ones of the day were never seen)")
    if info["header"]:
        reasons += ["header mismatch: " + h for h in info["header"]]
    count = len(prods)
    exp = st.get("expected_products")
    if exp and count < COUNT_DROP * exp:
        reasons.append(f"product count {count} is more than 10% below the expected {exp}")
    for fld, key in (("name", "name"), ("description", "description"), ("price", "shelf_price_raw"), ("quantity", "quantity"), ("unit", "unit")):
        if prods and all(not str(r[key]).strip() for r in prods.values()):
            reasons.append(f"field empty for the whole store: {fld}")
    unk, n_unk = unknowns(st, prods, deals)
    full_day = full_price[-1]["ts"][:8]
    status = "STALE" if full_day < t else ("PARTIAL" if reasons else "OK")
    if full_day < t:
        reasons.insert(0, f"newest full price file is from {full_day[:4]}-{full_day[4:6]}-{full_day[6:]}")
    cache = dict(store=st["id"], products=prods, deals=deals, built=today())
    os.makedirs(paths.cache, exist_ok=True)
    write_atomic(os.path.join(paths.cache, st["id"] + ".json"),
                 json.dumps(cache, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return dict(
        store=st["id"], name=st["name"], short=st["short"], status=status, reasons=reasons,
        as_of=max(a["time"] for a in info["applied"]),
        full_files=[a["name"] for a in info["applied"] if not a["change"]],
        change_files=[a["name"] for a in info["applied"] if a["change"]],
        files_listed_for_store=len(listed), changed_products=info["changed_products"], changed_deals=info["changed_deals"],
        product_count=count, expected_products=exp, deal_counts=deal_counts(deals),
        unknown_value_count=n_unk, unknown_values=unk, delivery_fee=st.get("delivery_fee") or 0.0,
        applied_names=[a["name"] for a in info["applied"]], log=log,
    )


def cmd_update(args, paths):
    ids = store_ids(args.store)
    lock = open(os.path.join(paths.root, "update.lock"), "a")
    if fcntl:
        fcntl.flock(lock, fcntl.LOCK_EX)   # a second update in the same folder waits for the first
    last = read_status(paths)
    prev = last.get("stores", {})
    res, blocked = {}, {}
    if last.get("today") == today():       # stores not named keep today's earlier status
        res.update({k: v for k, v in prev.items() if k not in ids})
    for sid in ids:
        st = SID[sid]
        try:
            res[sid] = update_store(paths, st, prev.get(sid, {}))
        except Blocked as b:
            blocked[b.host] = b.detail
            res[sid] = dict(store=sid, name=st["name"], short=st["short"], status="BLOCKED", host=b.host,
                            reasons=[f"host {b.host} is blocked by this computer's network allowlist ({b.detail}); not a store failure"],
                            as_of="", product_count=0)
    res = {k: res[k] for k in [s["id"] for s in STORES] if k in res}
    doc = dict(command="update", today=today(), data_folder=paths.root, count=len(res), updated_now=ids, stores=res)
    if blocked:
        hosts = all_hosts(ids)
        doc["blocked"] = dict(hosts=sorted(blocked), allow=hosts,
                              message=f"Blocked by this computer's network settings: {', '.join(sorted(blocked))}. "
                                      f"Allow these hosts, then run update again: {', '.join(hosts)}.")
    write_atomic(paths.status, json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8"))
    code = 4 if blocked else (1 if any(res[k]["status"] == "FAILED" for k in ids) else 0)   # STALE and PARTIAL are usable
    line = "count: " + str(len(res)) + " stores; " + ", ".join(f"{SHORT[k]} {v['status']} {v.get('product_count', 0)} products"
                                                             + ("" if k in ids else " (earlier today)") for k, v in res.items())
    per_store = [f"{SHORT[k]} {k} | {v['status']} | as of {v.get('as_of') or '-'} | {v.get('product_count', 0)} products"
                 + (f" (expected {v['expected_products']})" if v.get("expected_products") else "")
                 + (f" | {v['deal_counts'].get('deals', 0)} deals" if isinstance(v.get("deal_counts"), dict) else "")
                 + (" | " + "; ".join(v["reasons"]) if v.get("reasons") else "")
                 + ("" if k in ids else " | earlier today") for k, v in res.items()]
    line = "\n".join(per_store + [line])                 # one summary line per store, then the count line
    if blocked:
        print(json.dumps(doc, ensure_ascii=False, indent=1))
        print(line, file=sys.stderr)
        print(doc["blocked"]["message"], file=sys.stderr)
        sys.exit(4)
    out(doc, line, code)


def cmd_status(args, paths):
    st = read_status(paths)
    if not st:
        die("no update has run in this data folder yet; run: collect.py update", 1, data_folder=paths.root)
    st["command"] = "status"
    st["count"] = len(st.get("stores", {}))
    out(st, f"count: {st['count']} stores; " + ", ".join(f"{SHORT.get(k, k)} {v['status']}" for k, v in st.get("stores", {}).items()))


# ---------------------------------------------------------------- lookups
QUOTES = str.maketrans({"״": '"', "'": '"', "׳": '"', "`": '"'})


def norm(s):
    return re.sub(r"\s+", " ", (s or "").translate(QUOTES).lower()).strip()


def gtin_ok(code):
    d = [int(c) for c in code.zfill(14)]
    s = sum(x * (3 if i % 2 == 0 else 1) for i, x in enumerate(d[:13]))
    return (10 - s % 10) % 10 == d[13]


def shared_key(code):
    """Rule 15: only real shared barcodes are joined across stores."""
    if not code.isdigit() or len(code) not in (8, 11, 12, 13, 14):
        return None
    g = code.zfill(14)
    if not gtin_ok(g):
        return None
    g13 = g[1:]
    if g[0] == "0" and (g13[:2] in ("02", "04") or g13[0] == "2"):
        return None
    if g[0] == "0" and "7290000000000" <= g13 <= "7290000001999":
        return None
    return g


def lookup_ids(paths):
    """Every store except optional ones; an optional store (Carrefour) joins once `update --store` named it today."""
    st = read_status(paths)
    extra = [s["id"] for s in STORES if s.get("optional") and st.get("today") == today() and s["id"] in st.get("stores", {})]
    return list(DEFAULT_IDS) + extra


class World:
    """Today's data for the stores asked for, from the last update in the data folder."""

    def __init__(self, paths, ids):
        self.paths, self.ids = paths, ids
        status = read_status(paths)
        if not status:
            die("no prices yet in this data folder: run `collect.py update` first", 1, data_folder=paths.root)
        if status.get("today") != today():
            die(f"the prices in this data folder are from an earlier day ({status.get('today')}): run `collect.py update`", 1)
        self.status = status.get("stores", {})
        self.c, self.refused, self.brief = {}, {}, {}
        for sid in list(ids) + [x for x in self.status if x not in ids]:     # every store feeds same_barcode
            s = self.status.get(sid)
            why = None
            if not s:
                why = "not updated: run `collect.py update" + (f" --store {sid}`" if SID[sid].get("optional") else "`")
            elif s["status"] in ("FAILED", "BLOCKED"):
                why = f"{s['status']}: " + "; ".join(s.get("reasons", []))
            else:
                try:
                    with open(os.path.join(paths.cache, sid + ".json"), encoding="utf-8") as fh:
                        self.c[sid] = json.load(fh)
                    for d in self.c[sid].get("deals", {}).values():   # club words as this version reads them
                        if "text" in d:
                            ct = club_words(d["text"] + " " + d.get("remarks", ""))
                            by_field = any(c not in ("0", "") for c in d.get("club_ids", []))
                            d.update(club_text=ct, club_deal=by_field or bool(ct), club_by_text=bool(ct) and not by_field)
                except (OSError, ValueError):
                    why = "no cached prices: run `collect.py update`"
            if sid not in ids:
                continue
            if why:
                self.refused[sid] = why
            else:
                self.brief[sid] = dict(status=s["status"], as_of=s.get("as_of", ""), reasons=s.get("reasons", []))
        self.shared = defaultdict(list)
        for sid, c in self.c.items():
            for r in c["products"].values():
                k = shared_key(r["barcode"])
                if k:
                    self.shared[k].append(r)
        _SHARED.clear()
        _SHARED.update(self.shared)
        self._dix = {}

    def deal_index(self, sid):
        if sid not in self._dix:
            ix = defaultdict(list)
            for did, d in self.c[sid]["deals"].items():
                seen = set()
                for g in d["groups"]:
                    for i in g["items"]:
                        k = i["barcode"].lstrip("0")
                        if k not in seen:
                            seen.add(k)
                            ix[k].append(did)
            self._dix[sid] = ix
        return self._dix[sid]

    def deals_for(self, sid, code):
        return self.deal_index(sid).get(code.lstrip("0"), [])

    def deal_for_product(self, sid, did, code):
        """Rule 18: a deal with all its groups and their item counts, item rows only for this product."""
        d = self.c[sid]["deals"][did]
        rm = CFG["reward_meaning"].get(SID[sid]["chain_key"], {})
        pr = self.c[sid]["products"].get(code)
        groups = []
        for g in d["groups"]:
            rows = [dict(i, reward_meaning=rm.get(i["reward_type"], "unknown"), shelf_price=pr["shelf_price"] if pr else "",
                         quantity_unit="kilos" if i.get("weighted") == "1" else "items")
                    for i in g["items"] if i["barcode"].lstrip("0") == code.lstrip("0")]
            groups.append(dict(group_id=g["group_id"], min_spend=g["min_spend"], discount_type=g["discount_type"],
                               item_count=len(g["items"]), rows_for_this_product=rows))
        keep = {k: v for k, v in d.items() if k != "groups"}
        keep.update(groups=groups, group_count=len(groups), product_count=sum(len(g["items"]) for g in d["groups"]))
        return keep

    def with_same(self, r, deals=True):
        r = dict(r)
        k = shared_key(r["barcode"])
        r["shared_barcode"] = bool(k)
        r["same_barcode"] = [dict(store=o["store"], barcode=o["barcode"], name=o["name"], description=o["description"],
                                  shelf_price=o["shelf_price"])
                             for o in (self.shared.get(k, []) if k else []) if o["store"] != r["store"]]
        r["same_barcode_count"] = len(r["same_barcode"])
        if deals:
            r["deals"] = [self.deal_for_product(r["store"], did, r["barcode"]) for did in self.deals_for(r["store"], r["barcode"])]
            r["deal_count"] = len(r["deals"])
        return r

    def meta(self):
        return dict(stores=self.brief, not_served=self.refused, searched=[SHORT[s] for s in self.brief],
                    not_searched=[SHORT[s] for s in self.refused])

    def done(self, obj, line):
        """A lookup's output. Stores that could not be searched are named, so "not found" is never "not searched";
        when no store could be searched at all, the exit code is 1."""
        if self.refused:
            line += "; NOT SEARCHED: " + ", ".join(f"{SHORT[s]} ({why.split(':')[0]})" for s, why in self.refused.items())
        if not self.brief:
            obj["error"] = "no store could be searched: run `collect.py update` and read each store's status"
            out(obj, line + "; nothing was searched", 1)
        out(obj, line)


def text_of(r):
    return norm(r["name"]) + " | " + norm(r["description"])


def match(t, words, all_=False, with_=(), not_=()):
    hit = [x for x in words if x in t]
    if not hit or (all_ and len(hit) < len(words)):
        return []
    if with_ and not any(x in t for x in with_):
        return []
    if any(x in t for x in not_):
        return []
    return hit


# ---------------------------------------------------------------- saved product lists
def load_products():
    try:
        return json.load(open(PRODUCTS, encoding="utf-8"))
    except (OSError, ValueError) as e:
        die(f"cannot read the product lists ({os.path.basename(PRODUCTS)}): {e}", 1)


def write_products(doc, entry_id):
    s = json.dumps(doc, ensure_ascii=False, indent=1)
    s = re.sub(r'\{\n\s+"code": (.*?)\n\s+\}', lambda m: "{\"code\": " + re.sub(r"\n\s+", " ", m.group(1)) + "}", s, flags=re.S)
    s = re.sub(r'"(stores|other_matches|words|with|not|tags|unsure_tags)": \[\n(.*?)\n\s+\]',
               lambda m: f'"{m.group(1)}": [' + re.sub(r"\n\s+", " ", m.group(2)).strip() + "]", s, flags=re.S)
    try:
        if os.path.exists(PRODUCTS) and not os.access(PRODUCTS, os.W_OK):
            raise PermissionError(f"{os.path.basename(PRODUCTS)} is read-only")
        tmp = PRODUCTS + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(s + "\n")
        os.replace(tmp, PRODUCTS)
    except OSError as e:
        out(dict(command="products save", written=False, error=str(e), count=1,
                 action="the product file cannot be written: keep this entry in memory and tell the user",
                 entry={entry_id: doc["lists"][entry_id]}), "count: 0 written (file not writable); entry printed", 3)


UPKEEP_STOP = {"גרם", "מל", "ליטר", "יחידות", "יחי", "מארז", "במשקל", "ארוז", "ארוזה", "רמי", "לוי", "רמילוי", "שופרסל",
               "ויקטורי", "קרפור", "טיב", "טעם", "בדץ", "כשר", "מהדרין"}


def tokens(text, list_words):
    """words of three letters or more, without the list's own search words, units and store names."""
    return {t for t in re.findall(r"[א-תa-z]{3,}", text) if t not in UPKEEP_STOP and not any(w in t for w in list_words)}


def likely_new(r, L, words, known_tokens):
    """rule 36, tightened: a new product is likely to fit when its name shares a word with the list's products,
    or has no other word at all. The rest are printed as unlikely: counted, never dropped, not blocking the check."""
    own = tokens(text_of(r), words)
    return not own or bool(own & known_tokens)


def list_matcher(L):
    return dict(words=[norm(w) for w in L.get("words", [])], with_=[norm(w) for w in L.get("with", [])],
                not_=[norm(w) for w in L.get("not", [])])


# ---------------------------------------------------------------- working list
def work_path(paths, name):
    return os.path.join(paths.work, re.sub(r"[^\w.-]", "_", name)[:80] + ".json")


def current_basket(paths, args):
    if getattr(args, "basket", None):
        return args.basket
    try:
        return open(os.path.join(paths.work, "CURRENT"), encoding="utf-8").read().strip()
    except OSError:
        die("no working list yet: run `basket NAME LINE=LIST ...` or `list start NAME LINE=TEXT ...`", 1)


def load_work(paths, name):
    p = work_path(paths, name)
    if not os.path.exists(p):
        die(f"no working list named {name!r} in {paths.work}", 1)
    return json.load(open(p, encoding="utf-8"))


def save_work(paths, w):
    os.makedirs(paths.work, exist_ok=True)
    tmp = work_path(paths, w["basket"]) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(w, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, work_path(paths, w["basket"]))
    with open(os.path.join(paths.work, "CURRENT"), "w", encoding="utf-8") as fh:
        fh.write(w["basket"])


def new_line(text):
    return dict(text=text, list=None, amount=None, searches=[], products={}, choices={})


def new_work(name, lines, served, left_out):
    return dict(basket=name, created=today(), stores=served, left_out=left_out,
                lines={lid: new_line(t) for lid, t in lines.items()})


def get_line(w, lid):
    if lid not in w["lines"]:
        die(f"no line {lid!r} in basket {w['basket']!r}; lines: {sorted(w['lines'])}", 2)
    return w["lines"][lid]


UNIT_EN = {"kg": "kg", "l": "l", "unit": "units", "m": "m"}


def size_in_basis(r):
    u = CFG["units"].get((r.get("unit") or "").strip())
    q = num(r.get("quantity"))
    if r.get("sold_by_weight") or not u or not q:
        return None, None
    return q * u["factor"], u["basis"]


def size_of(r):
    if r["sold_by_weight"]:
        return "by weight"
    v, b = size_in_basis(r)
    if not v:
        return "unknown"
    if b == "kg" and v < 1:
        return f"{v * 1000:g} g"
    if b == "l" and v < 1:
        return f"{v * 1000:g} ml"
    return f"{v:g} {UNIT_EN.get(b, b)}"


def add_product(L, r, by, deal_ids):
    """record one store product under a line, joined by store and code (never by name)."""
    key = f"{r['store']}:{r['barcode']}"
    p = L["products"].get(key)
    if p is None:
        sz, basis = size_in_basis(r)
        p = L["products"][key] = dict(store=r["store"], code=r["barcode"], name=r["name"], description=r["description"],
                                      shelf_price=r["shelf_price"], size=size_of(r), size_value=sz, size_basis=basis,
                                      items=count_of(r), price_per=r.get("price_per"), per=r.get("price_per_basis", ""),
                                      sold_by_weight=r["sold_by_weight"], unit_flags=r.get("unit_flags", []),
                                      found_by=[], outcome=None, reason="", show=False, by_rule=False, deals=deal_ids,
                                      same_barcode=[f"{SHORT.get(o['store'], o['store'])}: {o['name']}" for o in r.get("same_barcode", [])])
    if by and by not in p["found_by"]:
        p["found_by"].append(by)
    p["deals"] = deal_ids
    return p


def visible(L, p):
    """the helper's rows stay hidden until a --by me search exists for the line."""
    if p["found_by"] == ["helper"]:
        return any(s["by"] == "me" for s in L["searches"])
    return True


def row_line(p):
    d = f" | deals {','.join(p['deals'])}" if p["deals"] else ""
    o = (p["outcome"] or "OPEN").upper()
    extra = (f" ({p['reason']})" if p["reason"] else "") + (" SHOW" if p["show"] else "")
    per = f" {p['price_per']:.2f}/{p['per'].replace('per ', '')}" if p.get("price_per") is not None else ""
    return (f"{o}{extra} | {SHORT[p['store']]} {p['code']} {p['name']} | {p['size']} | "
            f"{p['shelf_price']}{'/kg' if p['sold_by_weight'] else ''}{per}{d} | by {'+'.join(p['found_by'])}")


def amount_cost(p, amount, items, kind):
    """cost of an unsure product to reach the amount chosen (rule 29: by cost, not per unit).
    The line's amount decides the measure: items for Nu, weight or volume for kg and l, packs for N."""
    if p.get("shelf_price") is None:
        return None
    if p["sold_by_weight"]:
        return round(p["shelf_price"] * amount["kg"], 2) if amount.get("kg") else None
    same = p.get("size_basis") == amount.get("basis") or {p.get("size_basis"), amount.get("basis")} == {"kg", "l"}
    by_size = amount.get("value") and same and p.get("size_value")
    by_items = items and (p.get("items") or (kind == "units" and 1))
    # the same total amount: a count of packs compares packs only when no size or count says how much they hold
    order = {"units": ("items", "size"), "kg": ("size", "items"), "l": ("size", "items")}.get(kind, ("size", "items", "packs"))
    for how in order:
        if how == "items" and by_items:
            return round(-(-items // by_items) * p["shelf_price"], 2)
        if how == "size" and by_size:
            return round(-(-round(amount["value"] / p["size_value"], 6) // 1) * p["shelf_price"], 2)
        if how == "packs" and amount.get("packs") and not amount.get("value") and not p.get("size_value"):
            return round(amount["packs"] * p["shelf_price"], 2)
    return None


def parts_of(ch):
    """the products of one line's choice in one store: one, or several for a mix (list choose --add)."""
    return ch.get("parts") or [ch]


def check_work(w):
    """Rule 29: every test from the first call."""
    fails = []
    served = w["stores"]
    if not served:
        fails.append("no store could be searched for this basket: nothing to choose or add up "
                     f"({'; '.join(f'{k} {v}' for k, v in w.get('left_out', {}).items()) or 'no store'})")
    for lid, L in w["lines"].items():
        for key, p in L["products"].items():
            if p["store"] not in served:
                continue
            if not p["outcome"]:
                fails.append(f"{lid}: {SHORT[p['store']]} {p['code']} {p['name']} has no outcome (list mark)")
            elif p["outcome"] in ("accept", "unsure") and p.get("deals") is None:
                fails.append(f"{lid}: {SHORT[p['store']]} {p['code']} has no deals attached; search it again")
        for sid in served:
            ch = L["choices"].get(sid)
            if not ch:
                fails.append(f"{lid}: {SHORT[sid]} has no choice and no --missing (list choose)")
                continue
            if ch.get("missing"):
                continue
            parts, chosen_all, bad = parts_of(ch), [], False
            for pt in parts:
                chosen = L["products"].get(f"{sid}:{pt['code']}")
                if not chosen:
                    fails.append(f"{lid}: {SHORT[sid]} choice {pt['code']} is not on the line")
                    bad = True
                    continue
                chosen_all.append((pt, chosen))
                if chosen["outcome"] != "accept":
                    why = "unsure by the list's tags: never counted unless the user asked for it" if chosen.get("by_rule") else "unsure"
                    fails.append(f"{lid}: {SHORT[sid]} choice {pt['code']} is {chosen['outcome'] or 'open'} ({why}); "
                                 f"choose another, or `list mark {lid} accept {pt['code']}@{SHORT[sid]}` when it fits")
                if pt.get("deal") and pt["deal"] not in chosen["deals"]:
                    fails.append(f"{lid}: {SHORT[sid]} deal {pt['deal']} is not attached to {pt['code']}")
            if bad or not chosen_all:
                continue
            # an unsure product cheaper than the choice, by the cost of the amount chosen, must be marked --show
            amt = dict(packs=None, kg=None, basis=None, value=None)
            items = None
            weighed = [pt for pt, c in chosen_all if c["sold_by_weight"]]
            packed = [(pt, c) for pt, c in chosen_all if not c["sold_by_weight"]]
            if weighed:
                kg = sum(pt["qty"] for pt in weighed) + sum((c.get("size_value") or 0) * pt["qty"] for pt, c in packed
                                                             if c.get("size_basis") == "kg")
                amt.update(kg=kg, basis="kg", value=kg)
            else:
                amt["packs"] = sum(pt["qty"] for pt, c in packed)
                if all(c.get("size_value") for pt, c in packed) and len({c.get("size_basis") for pt, c in packed}) == 1:
                    amt["basis"], amt["value"] = packed[0][1]["size_basis"], sum(c["size_value"] * pt["qty"] for pt, c in packed)
                if all(c.get("items") for pt, c in packed):     # count unknown: compared by size, never as one item
                    items = sum(c["items"] * pt["qty"] for pt, c in packed)
            mine = {f"{sid}:{pt['code']}" for pt in parts}
            for key, p in L["products"].items():
                if p["store"] != sid or p["outcome"] != "unsure" or p["show"] or key in mine:
                    continue
                c = amount_cost(p, amt, items, L.get("amount_kind") or ("kg" if weighed else "pack"))
                if c is not None and c < ch["cost"] - 0.005:
                    fails.append(f"{lid}: {SHORT[sid]} {p['code']} {p['name']} is unsure and costs {c:.2f} for the same amount, "
                                 f"less than the choice ({ch['cost']:.2f}); settle it (list mark) or mark it --show")
    return fails


# ---------------------------------------------------------------- basket
COUNT_RE = re.compile(r"(?<![\d.])(\d+)\s*(?:שקיקים|שקיקי|שקיות|שקיק|שק(?!י)|ש(?=\s|$|\*|\)|-)|יחידות|יח|י(?![א-ת])|גלילים|גלילי|גליל|גל"
                      r"|מעטפות|מעט|פירמידות|ביצים|ביצי|פיתות|פיתה|פחיות|מגבות)")
COUNT_WORDS = [(r"עשירי(?:י|ה|ות)|עשירית", 10), (r"שמיני(?:י|ה|ות)|שמינית", 8), (r"שישי(?:י|ה|ות)", 6),
               (r"רביעי(?:י|ה|ות)|רביעית|רבעי(?:ות|יה|ה)", 4), (r"שלישי(?:י|ה|ות)", 3), (r"(?<![א-ת])זוג(?![א-ת])", 2)]
PAIR_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(גרם|גר|ג|g|מ"ל|מל|ליטר|ליט|ל(?![א-ת])|ק"ג)?\s*[*xX×]\s*(\d+(?:\.\d+)?)\s*(גרם|גר|ג|g|מ"ל|מל|ליטר|ליט|ל(?![א-ת])|ק"ג)?')
WEIGHT_RE = re.compile(r'\d\s*(?:גרם|גר|ג(?![א-ת])|g\b|ק"ג|קג|מ"ל|מל(?![א-ת])|ליטר)')
EGG_SIZES = {6, 10, 12, 15, 18, 20, 24, 30}
_SHARED = {}        # shared barcode -> rows in every store, set by World (rule 15)


SIZE_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(גרם|גר|ג(?![א-ת])|g\b|ק"ג|קג|מ"ל|מל(?![א-ת])|ליטר|ליט|ל(?![א-ת]))')


def size_word(v, unit):
    """a size written in a name, in kilos or litres: (value, basis); a number without a unit stays as written (basis None)."""
    if not unit:
        return v, None
    if unit in ('ק"ג', "קג"):
        return v, "kg"
    if unit in ("ליטר", "ליט", "ל"):
        return v, "l"
    return v / 1000, ("l" if unit in ('מ"ל', "מל") else "kg")


def count_reads(t, weight_given=False):
    """Every reading of items in a pack (bags, rolls, cans, eggs, pitas) in one name, best first:
    (count, how, size of one item or None). how: 'word' (a word for items says it), 'pair' ("4*160"), 'bare' (a number alone)."""
    if not t:
        return []
    t = html.unescape(t).translate(QUOTES)
    sizes = [(float(m.group(1)), m.group(2)) for m in SIZE_RE.finditer(t)]
    each = size_word(*sizes[0]) if sizes else None
    res = []
    if "טואלט" in t or "מגבות" in t:
        ms = [int(x) for x in re.findall(r"(?<![\d.])(\d{1,2})(?![\d.%])(?!\s*שכב)", t)]
        ms = [x for x in ms if 4 <= x <= 64]
        if ms:
            res.append((max(ms), "word", None))          # "נייר טואלט 32ג": the product is counted in rolls
    m = COUNT_RE.search(t)
    if m and 1 < int(m.group(1)) <= 500:
        before = re.search(r"(\d+)\s*[*xX×]\s*$", t[:m.start()])
        if not before:
            res.append((int(m.group(1)), "word", each))
        elif int(before.group(1)) <= 10 and int(m.group(1)) <= 50:
            res.append((int(before.group(1)) * int(m.group(1)), "word", None))   # "2*10 יחידות": two rolls of ten
        # else "90*75 גליל": the bag's size in cm, not a count
    m = PAIR_RE.search(t)
    if m:
        a, ua, b, ub = float(m.group(1)), m.group(2), float(m.group(3)), m.group(4)
        small, big = min(a, b), max(a, b)
        unit = ua or ub
        side = lambda v: size_word(v, unit)
        if small != int(small) and big == int(big) and 2 <= big <= 100:
            res.append((int(big), "pair", side(small)))          # "25*1.5": 25 bags of 1.5 g
        elif unit in ("ליטר", "ליט", "ל") and (b if ub else a) == int(b if ub else a) and 1 < (a if ub else b) == int(a if ub else b) <= 48:
            res.append((int(a if ub else b), "pair", side(b if ub else a)))   # "6*2 ל", "4*1ל": six bottles of 2 litres
        elif small == int(small) and big == int(big) and 1 < small <= 12 and (big >= 50 or (unit and big > 30)):
            res.append((int(small), "pair", side(big)))          # "4*160", "80*3 גרם", "140ג*4": cans of 160 g
        elif big == int(big) and 10 <= big <= 100 and small <= 3 and unit:
            res.append((int(big), "pair", side(small)))          # "20 * 2 גרם": 20 bags of 2 g
        elif not unit and small == int(small) and big == int(big) and small <= 10 and big <= 50:
            res.append((int(small * big), "word" if "אשפ" in t else "pair", None))   # "2*10": two rolls of ten bags
    if "אשפ" in t:                                     # trash bags: a bare number that is not a size
        for m in re.finditer(r"(?<![\d.*/\\xX×])(\d{2,3})(?![\d.*/\\xX×])(?!\s*(?:ליטר|ל(?![א-ת])|ס\"מ|מיקרון))", t):
            if 10 <= int(m.group(1)) <= 200:
                res.append((int(m.group(1)), "word", None))      # "שקיות אשפה ... 50": the product is counted in bags
                break
    if (re.search(r"(?<![א-ת])(?:תה|חליט\w*|חל\.|ח\.)(?![א-ת])|קמומיל", t) and "תפזורת" not in t
            and not weight_given and not WEIGHT_RE.search(t)):
        m = re.search(r"(?<![\d.])(\d{2,3})(?![\d.])", t)     # "לימונית+לואיזה20": 20 bags
        if m and 10 <= int(m.group(1)) <= 100:
            res.append((int(m.group(1)), "tea", None))            # checked against the weight: 1 to 2.5 g a bag
    if "ביצ" in t:
        for x in re.findall(r"(?<![\d.])(\d{1,2})(?![\d.])", t):
            if int(x) in EGG_SIZES:
                res.append((int(x), "word", None))
                break
    for word, n in COUNT_WORDS:
        if "אשפ" in t:
            break                                       # "זוג שקיות אשפה": two rolls, the bags not counted
        if re.search(word, t):
            res.append((n, "word", each))
            break
    for x in dict.fromkeys(re.findall(r"(?<![\d.*/\\])(\d{1,3})(?![\d.*/\\%])(?!\s*(?:ק\"ג|קג|ג|מ\"ל|מל|ל(?![א-ת])|ליט|מ(?![א-ת])|מטר|ס\"מ|סמ))", t)):
        if 1 < int(x) <= 500:
            res.append((int(x), "bare", None))              # used only when the file counts the same number of units
    if re.search(r"מגב|מטלי", t) and "טואלט" not in t:   # "סופר מגבת ניקול 63 יחידות": sheets on one roll, not rolls
        res = [x for x in res if x[0] <= 24]
    return res


def count_in_text(t, weight_given=False):
    """the first reading of items in a pack in one name, before any check against the file; None when not stated."""
    r = [x for x in count_reads(t, weight_given) if x[1] != "bare"]
    return r[0][0] if r else None


def carton_of(r, n, pkg):
    """"24 יח'" in a carton of 24: the file's pack size, here or in another store under the same barcode, equals the
    count, so the number counts the store's carton (Quaker oats "500 גר 16 יח" is one bag: Rami Levy's pack size is 16)."""
    if n <= 1:
        return False
    if pkg > 1 and abs(pkg - n) < 0.5:
        return True
    k = shared_key(r.get("barcode") or "")
    q = size_in_basis(r)[0]
    return bool(k) and any(abs((num(o.get("units_in_package")) or 0) - n) < 0.5 and q and size_in_basis(o)[0]
                           and abs(size_in_basis(o)[0] - q) <= 0.05 * q for o in _SHARED.get(k, []))


def count_fits(r, n, how, each):
    """Rule 27: a count read from a name is used only when it agrees with the file's quantity and pack size,
    or when a word for items states it and the file does not show it to be a carton or a weight."""
    q, basis = size_in_basis(r)
    pkg = num(r.get("units_in_package")) or 0
    if not q:
        return how == "word"
    close = lambda a, b: abs(a - b) <= 0.05 * b
    if basis == "unit":
        return close(q, n) or how == "word"
    if basis not in ("kg", "l"):
        return how == "word"
    if how == "tea":
        return basis != "kg" or 0.0009 <= q / n <= 0.0026
    if how != "word" and abs((num(r.get("quantity")) or 0) - n) < 1e-9 and n >= 10:
        return False                                   # "כמון 50" of 50 g: the number is the weight
    if each:                                           # grams and millilitres are compared alike (yogurt in ml or g)
        sizes = (each[0],) if each[1] else (each[0], each[0] / 1000)   # a bare number: grams or kilos
        if any(close(n * x, q) for x in sizes):
            return True                                # "8*150" of 1.2 kg
        if any(close(x, q) for x in sizes):            # the file's quantity may be one item, or the whole pack
            return how == "word" and not carton_of(r, n, pkg)
        return False
    return how == "word"


def count_of(r):
    """items in a pack from the name or description, checked against the file (count_fits); else from the same
    barcode's rows in other stores that have the same size (never for the stores' own short codes); None: count unknown."""
    texts = (r.get("name"), r.get("description"))
    wg = any(t and WEIGHT_RE.search(t) for t in texts)
    for t in texts:
        for n, how, each in count_reads(t, wg):
            if count_fits(r, n, how, each):
                return n
    k = shared_key(r.get("barcode") or "")
    if k and not r.get("own_only") and not r["barcode"].lstrip("0").startswith("72900000000"):
        mine = size_in_basis(r)
        found = Counter()
        for o in _SHARED.get(k, []):
            if o["store"] == r.get("store"):
                continue
            theirs = size_in_basis(o)
            alike = lambda a, b: a == b or {a, b} <= {"kg", "l"}
            if mine[0] and theirs[0] and alike(mine[1], theirs[1]) and abs(theirs[0] - mine[0]) > 0.02 * mine[0]:
                continue                               # another size under the same barcode: its count says nothing here
            n = count_of(dict(o, own_only=True))
            if n:
                found[n] += 1
        if found:
            return found.most_common(1)[0][0]
    return None


REWARD_SHORT = {"this many for a total of this price": "N for total price", "percent off": "percent off",
                "fixed unit price": "unit price"}


def reward_short(meaning, raw):
    if meaning == "unknown":
        return f"unknown type {raw}"
    if meaning.startswith("price for the minimum quantity"):
        return "price for min qty (RL)"
    if meaning.startswith("percent off: price 0"):
        return "percent off (RL, price 0)"
    if meaning.startswith("condition"):
        return "condition (buy at shelf price)"
    if meaning.startswith("A+B gift"):
        return "A+B gift (RL)"
    if meaning.startswith("row of a store-wide"):
        return "store-wide deal row"
    return REWARD_SHORT.get(meaning, meaning[:40])


def parse_clubs(vals):
    """Rule 26: CHAIN:ID. The value after the colon is a club id, or words that the deal's text names."""
    chains = {s["chain_key"] for s in STORES}
    res = defaultdict(list)
    for v in vals or []:
        chain, sep, cid = v.partition(":")
        if not sep or not cid.strip():
            die(f"club {v!r}: give the chain with the club, such as shufersal:1 (chains: {sorted(chains)})", 2)
        if chain.lower() not in chains:
            die(f"club {v!r}: unknown chain {chain!r}; chains: {sorted(chains)}", 2)
        res[chain.lower()].append(cid.strip())
    return dict(res)


class DealBook:
    """classifies, merges and names each store's deals for one basket."""

    def __init__(self, w_, clubs, coupons):
        self.w_, self.clubs, self.coupons = w_, clubs, coupons
        self.cls, self.ref, self.sig, self.used = {}, {}, {}, defaultdict(dict)
        self.notes, self.unusable = defaultdict(dict), defaultdict(dict)

    def kind(self, sid, did):
        k = (sid, did)
        if k not in self.cls:
            d = self.w_.c[sid]["deals"][did]
            n = sum(len(g["items"]) for g in d["groups"])
            txt = norm(d["text"] + " " + d["remarks"])
            mine = d["club_deal"] and any(c in d["club_ids"] or (not c.isdigit() and norm(c) in txt)
                                          for c in self.clubs.get(SID[sid]["chain_key"], []))
            if n > BIG_DEAL:
                kind = "note"
            elif d["club_deal"] and not mine:
                kind = "club"
            elif d["coupon"] and not self.coupons:
                kind = "coupon"
            else:
                kind = "usable"
            self.cls[k] = dict(kind=kind, items=n)
        return self.cls[k]

    def summary(self, sid, did):
        d = self.w_.c[sid]["deals"][did]
        rm = CFG["reward_meaning"].get(SID[sid]["chain_key"], {})
        gs = []
        for g in d["groups"]:
            kinds = set()
            prices = {x["discounted_price"] for x in g["items"]}
            for i in g["items"]:
                kinds.add((reward_short(rm.get(i["reward_type"], "unknown"), i["reward_type"]), i["min_qty"], i["max_qty"],
                           i["discount_rate"], i["discounted_price"] if len(prices) == 1 else "per code", i["weighted"]))
                if len(kinds) > 3:
                    break
            parts = []
            for (mean, mn, mx, rate, pr, wt) in sorted(kinds):
                parts.append(f"{mean} min {mn}" + (f" max {mx}" if mx and num(mx) else "")
                             + (f" price {pr}" if pr and pr != "per code" and num(pr) else "")
                             + (" price per code" if pr == "per code" else "") + (f" rate {rate}%" if rate and num(rate) else "")
                             + (" (quantities in kilos)" if wt == "1" else ""))
            gs.append(f"[{len(g['items'])} items" + (f", min spend {g['min_spend']}" if g["min_spend"] and num(g["min_spend"]) else "")
                      + "] " + "; ".join(parts))
        extra = []
        if d["start_date"] and d["start_date"].replace("-", "") > today():
            extra.append(f"starts {d['start_date']}")
        if d["end_date"] and d["end_date"].replace("-", "") < today():
            extra.append("ended")
        for k in ("start_hour", "end_hour", "days", "redemption_limit"):
            v = d.get(k) or ""
            if v and v[:5] not in ("00:00", "23:59", "23:58") and v not in ("0", "1111111"):
                extra.append(f"{k} {v}")
        if d["club_deal"]:
            ids = " ".join(f"{i} {n}".strip() for i, n in zip(d["club_ids"], d["club_names"]) if i not in ("0", ""))
            extra.append("club: " + ", ".join(filter(None, [ids, f"text names {'/'.join(d['club_text'])}" if d["club_text"] else ""])))
        if d["coupon"]:
            extra.append("coupon")
        if len(d["groups"]) > 1:
            extra.append(f"{len(d['groups'])} groups (condition and reward)")
        return f'"{d["text"]}" ends {d["end_date"]} | ' + " / ".join(gs) + (" | " + "; ".join(extra) if extra else "")

    def name(self, sid, did):
        """short reference for a usable deal; identical deals share one."""
        if (sid, did) in self.ref:
            return self.ref[(sid, did)]
        s = self.summary(sid, did)
        key = (sid, s)
        if key in self.sig:
            r = self.sig[key]
            self.used[sid][r]["ids"].append(did)
        else:
            r = f"{SHORT[sid]}{len(self.used[sid]) + 1}"
            self.sig[key] = r
            self.used[sid][r] = dict(ids=[did], text=s)
        self.ref[(sid, did)] = r
        return r

    def file(self, sid, did, code):
        c = self.kind(sid, did)
        if c["kind"] == "usable":
            return self.name(sid, did)
        book = self.notes if c["kind"] == "note" else self.unusable
        e = book[sid].setdefault(did, dict(kind=c["kind"], items=c["items"], text=self.w_.c[sid]["deals"][did]["text"], codes=set()))
        e["codes"].add(code)
        return None


def deal_active(d):
    t = today()
    s, e = d["start_date"].replace("-", ""), d["end_date"].replace("-", "")
    return not (s and s > t) and not (e and e < t)


TEXT_PLUS = re.compile(r"(?<![\d.*])(\d+)\s*\+\s*(\d+)(?![\d.*])")
TEXT_SECOND = re.compile(r"השני(?:יה|ה)?\s*ב[-\s]*(\d+(?:\.\d+)?)\s*%")
PER_MEANINGS = ("N for total price", "price for min qty (RL)", "unit price", "percent off")
# what a deal's text states: "3 ב 20", "250ב22" (grams), "2 יח' ב-28", "ב2- ב 55" (kilos), "ב- 89.90", "4.90", "25%"
TEXT_NFOR = (re.compile(r"(?<![\d.*/])(\d+(?:\.\d+)?)\.?\s*(יח\"?|יחי\"?|ק\"ג|קג|ג(?![א-ת])|(?!ב)[א-ת\"]{2,8})?\s*ב\s*-?\s*(\d+(?:\.\d+)?)(?![\d%]|\.\d)"),
             re.compile(r"(?<![א-ת])ב\s*-?\s*(\d+)\s*-?\s*()ב\s*-?\s*(\d+(?:\.\d+)?)(?![\d%]|\.\d)"))
TEXT_PRICE = (re.compile(r"(?<![א-ת\d])ב\s*[-.]?\s*(\d+(?:\.\d+)?)(?![\d%]|\.\d|\s*-?\s*ב(?![א-ת]))"),
              re.compile(r"(?<![\d.*/])(\d+\.\d\d)(?![\d%*]|\s*(?:ליטר|ל(?![א-ת])|ק\"ג|קג|גרם|גר|ג(?![א-ת])|מ\"ל|מל))"),
              re.compile(r"^\s*(\d+(?:\.\d+)?)(?=\s)"))
TEXT_PCT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
DEPOSIT_MAX = 0.30 * 24          # a bottle deposit (פקדון) of 0.30 each, up to 24 bottles, may be left out of the text


def text_reading(text):
    """the quantities and prices a deal's text states: ([(n, unit word, price)], [price], [percent])."""
    t = html.unescape(text or "").translate(QUOTES).replace('ש"ח', " ").replace("₪", " ")
    t = re.sub(r"(?<![א-ת])שח(?![א-ת])", " ", t)
    nfor = [(float(m.group(1)), m.group(2) or "", float(m.group(3))) for rx in TEXT_NFOR for m in rx.finditer(t)]
    nfor = [x for x in nfor if x[0] > 0]
    prices = [float(m.group(1)) for rx in TEXT_PRICE for m in rx.finditer(t)]
    return nfor, prices, [float(x) for x in TEXT_PCT.findall(t)]


def text_check(text, mean, M, P, R, per_kg=None, shelf=None):
    """Does the deal's text agree with its reward fields? None: it agrees, or states no quantity or price.
    A string: how they disagree; the deal is then not computed and is named with its text.
    per_kg: the deal's price per kilo, for a product sold by weight."""
    nfor, prices, pcts = text_reading(text)
    if not (nfor or prices or pcts):
        return None
    close = lambda a, b: abs(a - b) <= max(0.011, 0.01 * abs(b))
    deposit = "פקדון" in (text or "")
    paid = lambda price, want: close(price, want) or (deposit and 0 < want - price <= DEPOSIT_MAX)
    if per_kg is not None:                                          # a product sold by weight
        if mean.startswith("percent off"):
            if any(close(x, R) for x in pcts):
                return None
        else:
            for n, unit, price in nfor:
                if unit.startswith("יח"):
                    continue
                kg = n / 1000 if unit.startswith("ג") or (not unit and n >= 50) else n
                if close(price / kg, per_kg):
                    return None
            if any(close(x, per_kg) for x in prices):
                return None
        units = [f"{n:g} {u}" for n, u, _ in nfor if u.startswith("יח")]
        if units:
            return f"the text counts units ({units[0]}) but the product is sold by weight"
        return f"the text and the fields disagree (fields: {per_kg:.2f} per kg)" if not mean.startswith("percent off") \
            else f"the text and the fields disagree (fields: {R:g}% off)"
    if mean.startswith("percent off"):
        if any(close(x, R) for x in pcts):
            return None
        return f"the text and the fields disagree (fields: {R:g}% off)"
    if mean == "unit price":
        if any(paid(x, P) for x in prices) or any(paid(price / n, P) or paid(price, P * n) for n, _, price in nfor):
            return None
        return f"the text and the fields disagree (fields: {P:.2f} each from {M:g})"
    if any(close(n, M) and paid(price, P) for n, _, price in nfor) or (M <= 1 and any(paid(x, P) for x in prices)):
        return None
    return f"the text and the fields disagree (fields: {M:g} for {P:.2f})"


def set_terms(book, sid, did):
    """A two-group deal (buy A from the first group, get B from the second at R% off) as terms, or a string: why not computed."""
    d = book.w_.c[sid]["deals"][did]
    gs = d["groups"]
    if len(gs) != 2:
        return f"{len(gs)} groups are not computed"
    if not gs[0]["items"] or not gs[1]["items"]:
        return "a group has no products"
    c, w = gs[0]["items"][0], gs[1]["items"][0]
    if c["reward_type"] != "0" or any(g["min_spend"] and num(g["min_spend"]) for g in gs):
        return "the first group is not a plain condition (a minimum spend or a priced condition)"
    if c["weighted"] == "1" or w["weighted"] == "1":
        return "quantities in kilos: not computed"
    A, B, R = num(c["min_qty"]) or 1, num(w["min_qty"]) or 1, num(w["discount_rate"]) or 0
    if A != int(A) or B != int(B) or not 0 < R <= 100:
        return "the reward fields are not a whole quantity with a discount rate"
    m, m2 = TEXT_PLUS.search(d["text"]), TEXT_SECOND.search(d["text"])
    if m:
        ok = (int(m.group(1)), int(m.group(2)), 100.0) == (A, B, R)
    elif m2:
        ok = (A, B) == (1, 1) and abs(R - float(m2.group(1))) < 0.01
    else:
        return "the text states neither A+B nor 'the second at X%'"
    if not ok:
        return f"the text and the fields disagree (fields: buy {A:g}, then {B:g} at {R:g}% off)"
    return dict(kind="set", buy=int(A), get=int(B), rate=R, X=num(w["max_qty"]) or num(c["max_qty"]) or 0,
                cond={i["barcode"].lstrip("0") for i in gs[0]["items"]}, reward={i["barcode"].lstrip("0") for i in gs[1]["items"]})


LATIN_RE = re.compile(r"[A-Za-z]{4,}")


UNIT_ALT = r'(גרם|גר|ג|g|ק"ג|קג|מ"ל|מל|ליטר|ליט|ל)(?![א-ת\w])'
TEXT_RANGE_RE = re.compile(r'(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*' + UNIT_ALT)
TEXT_PAIR_RE = re.compile(r'(\d+(?:\.\d+)?)\s*\*\s*(\d+(?:\.\d+)?)\s*' + UNIT_ALT)
TEXT_SIZE_RE = re.compile(r'(\d+(?:\.\d+)?)\s*' + UNIT_ALT)


def text_names_other(text, r):
    """the deal's text names a pack size or a brand (in Latin letters) that this product does not have: the fields may
    cover more products than the text ("4ב10 פסטות 400 גרם /Favelli/Poplino" with Mantini 500 g in its rows).
    A range ("850-900 מ"ל") covers every size in it; grams are never judged against millilitres."""
    if r.get("sold_by_weight"):
        return None                    # "250 גרם ב 22" on a product sold by weight is the deal's quantity, not a pack
    t = html.unescape(text).translate(QUOTES)
    spans = []                                        # (low, high, basis) named in the text
    for m in TEXT_RANGE_RE.finditer(t):
        lo, b = size_word(float(m.group(1)), m.group(3))
        hi, _ = size_word(float(m.group(2)), m.group(3))
        spans.append((lo, hi, b))
        t = t.replace(m.group(0), " ")
    for m in TEXT_PAIR_RE.finditer(t):                # "175*3", "500*3 מ"ל": each and in all, either way round
        a_, b_ = float(m.group(1)), float(m.group(2))
        for v_, n_ in ((a_, b_), (b_, a_)):
            v, b = size_word(v_, m.group(3))
            spans += [(v, v, b), (v * n_, v * n_, b)]
        t = t.replace(m.group(0), " ")
    for m in TEXT_SIZE_RE.finditer(t):
        v, b = size_word(float(m.group(1)), m.group(2))
        if v > 0:
            spans.append((v, v, b))
    if spans:
        mine = []
        v, b = size_in_basis(r)
        if b in ("kg", "l"):
            mine.append((v, b))
        nv, nb = name_size(r)
        if nv:
            mine.append((nv, nb))
        n = count_of(r)
        mine += [(x / n, y) for x, y in list(mine) if n and n > 1]       # "שישייה 1.5 ל" names one bottle of the six
        bases = {y for x, y in mine}
        same = [sp for sp in spans if sp[2] in bases]   # 100 g against 75 ml says nothing: a tube's weight is not its volume
        if mine and same and len(same) == len(spans) and not any(
                lo * 0.97 <= x <= hi * 1.03 for x, y in mine for lo, hi, b in same if b == y):
            unit = lambda x, y: f"{x * 1000:g} {'g' if y == 'kg' else 'ml'}" if x < 1 else f"{x:g} {y}"
            return (f"the text names {', '.join(dict.fromkeys(unit(lo, b) + ('' if hi == lo else '-' + unit(hi, b)) for lo, hi, b in same))}; "
                    f"this product is {unit(*mine[0])}: not computed for it")
    brands = {x.lower() for x in LATIN_RE.findall(t)}
    names = {x.lower() for x in LATIN_RE.findall(" ".join(filter(None, [r.get("name"), r.get("description")])))}
    if brands and names and not any(a.startswith(b) or b.startswith(a) for a in brands for b in names):
        return f"the text names {', '.join(sorted(brands))}; this product's name says {', '.join(sorted(names))}: not computed for it"
    return None


def deal_plan(book, sid, r, did):
    """How a usable deal prices this product. None: not a usable deal (a store note, club or coupon, filed elsewhere).
    A dict: kind 'per' (one group: meaning, M, X, P, R, weighted; per = price per kilo for a product sold by weight)
    or kind 'set' (buy A, get B at R% off, X). A string: why it is not computed; the agent reads the deal."""
    if book.kind(sid, did)["kind"] != "usable":
        return None
    d = book.w_.c[sid]["deals"][did]
    t = today()
    if d["start_date"] and d["start_date"].replace("-", "") > t:
        return f"starts {d['start_date']}"
    if d["end_date"] and d["end_date"].replace("-", "") < t:
        return f"ended {d['end_date']}"
    code = r["barcode"].lstrip("0")
    rows = [[i for i in g["items"] if i["barcode"].lstrip("0") == code] for g in d["groups"]]
    rm = CFG["reward_meaning"].get(SID[sid]["chain_key"], {})
    text = d["text"]
    why = text_names_other(text, r)
    if why:
        return why
    if len(rows) == 1:
        if not rows[0]:
            return "this product has no row in the deal"
        i = rows[0][0]
        M, X = num(i["min_qty"]) or 1, num(i["max_qty"]) or 0
        if rm.get(i["reward_type"], "").startswith("A+B gift"):
            m = TEXT_PLUS.search(text)
            if m and int(m.group(1)) + int(m.group(2)) == M and i["weighted"] != "1" and not r.get("sold_by_weight"):
                return dict(kind="set", buy=int(m.group(1)), get=int(m.group(2)), rate=100.0, X=X)
            return f"reward type {i['reward_type']}: the text does not state A+B with A+B = the minimum {M:g}"
        mean = reward_short(rm.get(i["reward_type"], "unknown"), i["reward_type"])
        if not mean.startswith(PER_MEANINGS):
            return f"reward type {i['reward_type']} ({mean}) is not computed"
        P, R = num(i["discounted_price"]) or 0, num(i["discount_rate"]) or 0
        per = None
        if r.get("sold_by_weight"):          # the deal's own price per kilo; "250 g for 22" is 88 a kilo, never 22
            if mean.startswith("percent off"):
                per = (r["shelf_price"] or 0) * (1 - R / 100)
            elif mean == "unit price":
                per = P
            else:
                per = num(i.get("discounted_unit_price")) or (P / M if M else 0)
        why = text_check(text, mean, M, P, R, per)
        if why:
            return why
        return dict(kind="per", mean=mean, M=M, X=X, P=P, R=R, weighted=i["weighted"] == "1", per=per)
    terms = set_terms(book, sid, did)
    if isinstance(terms, str):
        return terms
    if not rows[0] or not rows[1]:
        return "this product is in one group only: the deal needs other products"
    return terms


def weight_deals(book, sid, r, kg, skipped):
    """per-kilo deals on a by-weight product, counted only when the amount reaches their minimum (rule 19).
    Above the deal's maximum the rest is at the shelf price. Deals not computed go into skipped {deal id: reason}."""
    res = []
    shelf = r["shelf_price"]
    for did in book.w_.deals_for(sid, r["barcode"]):
        t = deal_plan(book, sid, r, did)
        if t is None:
            continue
        if isinstance(t, str) or t["kind"] != "per":
            skipped[did] = t if isinstance(t, str) else "buy-some-get-some on a product sold by weight: not computed"
            continue
        M, X, per = t["M"], t["X"], t["per"]
        if kg + 1e-9 < M:
            skipped[did] = f"needs at least {M:g} kg"
            continue
        if not per or per <= 0:
            skipped[did] = "no price or rate in the deal row"
            continue
        if per >= shelf:
            skipped[did] = f"deal price {per:.2f} per kg is not below the shelf price {shelf:.2f}"
            continue
        if X and kg > X + 1e-9:
            res.append((round(per * X + shelf * (kg - X), 2),
                        f"{X:g} kg × {per:.2f} (deal, min {M:g} kg, max {X:g} kg) + {kg - X:g} kg × {shelf:.2f}", book.name(sid, did)))
        else:
            res.append((round(per * kg, 2), f"{kg:g} kg × {per:.2f} (deal, min {M:g} kg" + (f", max {X:g} kg" if X else "") + ")",
                        book.name(sid, did)))
    return res


def deal_sets(book, sid, r, skipped):
    """usable deals on a packed product as buyable sets: (packs per set, set price, label, most sets, deal id).
    A deal's maximum quantity limits the whole deal. Deals not computed go into skipped {deal id: reason}."""
    res = []
    shelf = r["shelf_price"]
    for did in book.w_.deals_for(sid, r["barcode"]):
        t = deal_plan(book, sid, r, did)
        if t is None:
            continue
        if isinstance(t, str):
            if t.endswith("not computed for it"):   # per product: stays listed even when the deal counts for another
                skipped[f"{did}@{r['barcode']}"] = f"{t} ({r['barcode']} {(r['name'] or '')[:24]})"
            else:
                skipped[did] = t
            continue
        ref = book.name(sid, did)
        X = t["X"]
        if t["kind"] == "set":
            A, B, R = t["buy"], t["get"], t["rate"]
            M = A + B
            setp = A * shelf + B * shelf * (1 - R / 100)
            lab = f"({A}+{B}" + ("" if R == 100 else f" at {R:g}% off") + f") [{ref}]"
            res.append((M, round(setp, 2), lab, int(X // M) if X else None, did))
            continue
        if t["weighted"]:
            skipped[did] = "quantities in kilos on a packed product"
            continue
        mean, M, P, R = t["mean"], max(int(round(t["M"])), 1), t["P"], t["R"]
        if mean in ("N for total price", "price for min qty (RL)") and P > 0:
            if (M == 1 and P >= shelf) or (M > 1 and P >= M * shelf):
                skipped[did] = f"deal price {P:.2f} for {M} is not below the shelf price {shelf:.2f} each"
                continue
            setp = P
            lab = f"({M} for {P:.2f}) [{ref}]" if M > 1 else f"{P:.2f} [{ref}, shelf {shelf:.2f}]"
        elif mean == "unit price" and 0 < P < shelf:
            setp, lab = P * M, (f"({M} × {P:.2f}) [{ref}]" if M > 1 else f"{P:.2f} [{ref}, shelf {shelf:.2f}]")
        elif mean.startswith("percent off") and R > 0:
            setp, lab = round(shelf * (1 - R / 100) * M, 2), f"({M} × {shelf:.2f} − {R:g}%) [{ref}]"
        else:
            skipped[did] = (f"deal unit price {P:.2f} is not below the shelf price {shelf:.2f}" if mean == "unit price" and P
                            else "no price or rate in the deal row")
            continue
        res.append((M, round(setp, 2), lab, int(X // M) if X else None, did))
    return res


def cross_sets(book, sid, pool, skipped):
    """A two-group deal whose condition product and reward product are different products of the line: one set is
    A of the condition product at the shelf price and B of the reward product at R% off. Adds the sets to pool
    (rows as in mix_pool), the cheapest condition product per reward product."""
    base = {o[3]: o for o in pool if o[7] is None}
    seen = set()
    for code, o in list(base.items()):
        for did in book.w_.deals_for(sid, o[6]["barcode"]):
            if did in seen or book.kind(sid, did)["kind"] != "usable" or not deal_active(book.w_.c[sid]["deals"][did]):
                continue
            seen.add(did)
            t = set_terms(book, sid, did)
            if isinstance(t, str):
                continue
            A, B, R = t["buy"], t["get"], t["rate"]
            C = [x for c, x in base.items() if c.lstrip("0") in t["cond"]]
            for y in [x for c, x in base.items() if c.lstrip("0") in t["reward"]]:
                xs = [x for x in C if x[3] != y[3]]
                if not xs:
                    continue
                x = min(xs, key=lambda x: x[1] / x[0])
                ref = book.name(sid, did)
                lab = f"({A}+{B}" + ("" if R == 100 else f" at {R:g}% off") + f": {A} × {x[3]} + {B} × {y[3]}) [{ref}]"
                lim = int(t["X"] // (A + B)) if t["X"] else None
                pool.append((A * x[0] + B * y[0], round(A * x[1] + B * y[1] * (1 - R / 100), 2), lab, f"{x[3]}+{y[3]}",
                             f"{x[4]} + {y[4]}", lim, x[6], did))
                skipped.pop(did, None)


def mix_pool(pool):
    """A deal's maximum quantity is for the whole deal, not for each product. In a mix of products, a limited deal
    keeps the sets of one product only (the cheapest per step), so the mix never uses more than the deal allows.
    pool rows: (step size, cost, label, code, name, most uses, row, deal id)."""
    keep = {}
    for o in pool:
        if o[7] and o[5]:
            if o[7] not in keep or o[1] / o[0] < keep[o[7]][1] / keep[o[7]][0]:
                keep[o[7]] = o
    return [o for o in pool if not (o[7] and o[5]) or keep[o[7]] is o]


def cheapest_mix(opts, T):
    """opts: (step size, cost, label, code, name, most uses or None). Least cost to reach at least T steps; ties: fewer steps."""
    if not opts or T <= 0:
        return None
    copies = []
    for o in opts:
        q, lim = o[0], o[5]
        need = -(-T // q)
        copies += [o] * (min(need, lim) if lim else need)
    if not copies:
        return None
    cap = T + max(o[0] for o in opts)
    INF = float("inf")
    best = [(INF, ())] * (cap + 1)
    best[0] = (0.0, ())
    for idx, o in enumerate(copies):
        q = o[0]
        for c in range(cap, q - 1, -1):
            pc = best[c - q]
            if pc[0] + o[1] < best[c][0] - 1e-9:
                best[c] = (pc[0] + o[1], pc[1] + (idx,))
    cands = [(round(best[c][0], 2), c, best[c][1]) for c in range(T, cap + 1) if best[c][0] < INF]
    if not cands:
        return None
    cost, c, picks = min(cands)
    parts = Counter((copies[i][2], copies[i][3], copies[i][4]) for i in picks)
    return cost, c, [(n, lab, code, nm) for (lab, code, nm), n in parts.items()]


def parse_amount(spec, lst, doc):
    uw = doc.get("unit_weights_g", {}).get(lst)
    if not spec:
        dflt = doc["lists"].get(lst, {}).get("default_amount")
        if dflt:                             # SKILL.md's default for a product sold by weight, kept in products.json
            a = parse_amount(dflt, lst, doc)
            a["text"] += " (no amount given: the list's default_amount)"
            return a
        return dict(kind="kg", value=1.0, text="1 kg (no amount given)") if uw else dict(kind="pack", value=1, text="1 pack (no amount given)")
    s = spec.strip().lower()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(kg|g|l|ml)$", s)
    if m:
        v = float(m.group(1)) * (0.001 if m.group(2) in ("g", "ml") else 1)
        b = "l" if m.group(2) in ("l", "ml") else "kg"
        return dict(kind=b, value=round(v, 4), text=f"{v:g} {b}")
    m = re.match(r"^(\d+)u$", s)
    if m:
        return dict(kind="units", value=float(m.group(1)), text=f"{int(m.group(1))} items (bags, rolls, cans; a pack whose name gives no count is one item)")
    m = re.match(r"^(\d+)$", s)
    if m:
        v = int(m.group(1))
        if uw:
            return dict(kind="kg", value=round(v * uw / 1000, 3), text=f"{v} × ≈{uw} g = ≈{v * uw / 1000:g} kg (estimate from products.json)")
        return dict(kind="pack", value=v, text=f"{v} packs")
    if s == "large":
        return dict(kind="large", value=None, text="large pack")
    die(f"amount {spec!r}: use N (a count), Nkg, Ng, Nl, Nml, Nu (items such as bags or rolls) or large", 2)


def side_cost(r, amount, T, med):
    """what a product shown beside the ways would cost for the line's amount; None when its size or count is unknown."""
    p = r["shelf_price"]
    if r["sold_by_weight"]:
        return round(p * amount["value"], 2) if amount["kind"] == "kg" else None
    if amount["kind"] == "pack":
        return round(p * T, 2)
    if amount["kind"] == "units":
        n = count_of(r)
        return round(-(-T // n) * p, 2) if n else None
    if amount["kind"] in ("kg", "l"):
        sb, basis = size_in_basis(r)
        if sb and basis == amount["kind"] and plausible(r, med):
            return round(-(-round(T / KSTEP / sb, 6) // 1) * p, 2)
    return None


def name_size(r):
    """kilos or litres written in the name or description ("1 ק"ג", "8*150 גרם"): (value, basis) or (None, None)."""
    for t in (r.get("name"), r.get("description")):
        if not t:
            continue
        t = html.unescape(t).translate(QUOTES)
        m = PAIR_RE.search(t)
        if m and (m.group(2) or m.group(4)):
            a_, b_ = float(m.group(1)), float(m.group(3))
            v, b = size_word(b_ if m.group(4) else a_, m.group(4) or m.group(2))
            n = a_ if m.group(4) else b_
            if b and n == int(n) and 1 < n <= 48:
                return round(v * n, 4), b
        m = SIZE_RE.search(t)
        if m:
            v, b = size_word(float(m.group(1)), m.group(2))
            if b and v > 0:
                return v, b
    return None, None


def comparable_size(r, kind, med, alike):
    """the pack's size in the amount's unit (kg or l), with a note, or (None, reason).
    The file's size first; when the file counts units of 1, the size in the name; grams and millilitres alike
    (alike=True) for a line sold in both. Never a size far out of line with the line's price per kilo or litre."""
    sb, basis = size_in_basis(r)
    note = ""
    if basis not in ("kg", "l"):
        q = num(r.get("quantity")) or 0
        v, b = name_size(r)
        if not v:
            return None, (f"the file gives no weight or volume ({r.get('quantity') or '-'} {r.get('unit') or '-'}), nor does the name")
        if basis == "unit" and q > 1 and abs(q - v) > 0.01 * v:      # "5 ק"ג" with 5 units in the file: the file counts kilos
            return None, f"the file counts {q:g} units and the name gives one size ({v:g} {b}): the pack's total is unknown"
        sb, basis, note = v, b, "size from the name"
    if basis != kind:
        if not alike:
            return None, f"sold by {'volume' if basis == 'l' else 'weight'}, the amount is in {kind}"
        note = ", ".join(filter(None, [note, "ml read as g" if basis == "l" else "g read as ml"]))
    per = r["shelf_price"] / sb if r.get("shelf_price") and sb else None
    m_ = (med or {}).get("per kilo" if basis == "kg" else "per litre")
    if not per or (m_ and (per > 10 * m_ or per < m_ / 10)):
        v, b = name_size(r)                       # "200 גרם" in the name, 200 kilos in the file: the name, said so
        pv = r["shelf_price"] / v if v and r.get("shelf_price") else None
        if v and pv and (b == kind or alike) and not (m_ and (pv > 10 * m_ or pv < m_ / 10)) and abs(v - sb) > 0.03 * v:
            return v, ", ".join(filter(None, [f"size from the name; the file says {sb:g} {basis}",
                                              "" if b == kind else ("ml read as g" if b == "l" else "g read as ml")]))
        return None, f"the size ({sb:g} {basis}) is out of line with the line's price per {'kilo' if basis == 'kg' else 'litre'}"
    return sb, note


def common_base(common):
    """a list's common size as (value, basis) in kilos or litres; None for counts, units and 'by weight'."""
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(g|kg|ml|l)$", (common or "").strip())
    if not m:
        return None
    v, u = float(m.group(1)), m.group(2)
    return (v / 1000 if u in ("g", "ml") else v), ("l" if u in ("ml", "l") else "kg")


def large_by(L):
    """how the amount 'large' is measured for a list: its 'large' field, else from its common size (items, kg or l)."""
    if L.get("large") in ("items", "kg", "l"):
        return L["large"]
    cs = L.get("common_size") or ""
    if cs == "by weight" or re.search(r"\d\s*(g|kg)$", cs):
        return "kg"
    if re.search(r"\d\s*(ml|l)$", cs):
        return "l"
    return "items"


PIECE_RE = re.compile(r'(?<![\d.])(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)(?![\d.])\s*(ק"ג|קג|קילו)?')


def piece_kg(r):
    """a whole piece sold by weight whose name gives its weight range in kilos ("פילה 1.4-1.8", "0.9-1.4 קג"): (low, high).
    Whole-number ranges without kilos ("אמנון 5-7") are fillet sizes, not weights."""
    for t in (r.get("name"), r.get("description")):
        for m in PIECE_RE.finditer(html.unescape(t or "").translate(QUOTES)):
            lo, hi = float(m.group(1)), float(m.group(2))
            if ("." in m.group(1) + m.group(2) or m.group(3)) and 0.2 <= lo < hi <= 10:
                return lo, hi
    return None


STATE_TAGS = (("frozen", re.compile(r"קפוא|מוקפא|(?<![א-ת])מוקפ(?![א-ת])|(?<![א-ת])קפ[\"'.](?=\s|$)")),
              ("thawed", re.compile(r"מופשר|(?<![א-ת])מופש?(?![א-ת.\"'])|(?<![א-ת])מופ[\"'.](?![א-ת])|הופשר")))


def names_of(r):
    """this row's name and description, and the names of the same barcode in every store (rule 15)."""
    k = shared_key(r.get("barcode") or "")
    rows = _SHARED.get(k, []) if k else []
    return [x for o in [r] + rows for x in (o.get("name"), o.get("description")) if x]


def plausible(r, med):
    """a price per unit is shown only when the source size makes sense: not zero, and within 10x of the line's median."""
    p = r.get("price_per")
    if p is None or p <= 0.0005:
        return False
    m = (med or {}).get(r["price_per_basis"])
    return not (m and (p > 10 * m or p < m / 10))


def fmt_per(p, basis):
    b = {"per kilo": "kg", "per litre": "l", "per unit": "unit", "per metre": "m"}.get(basis, basis)
    return (f"{p:.2f}" if p >= 1 else f"{p:.4f}") + "/" + b


def is_common(r, common):
    """rule 28: does this pack have the list's common size?"""
    if not common or common == "by weight":
        return None
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(items|units|g|kg|ml|l|m)$", common.strip())
    if not m:
        return None
    v, u = float(m.group(1)), m.group(2)
    if u == "items":
        return (count_of(r) or 1) == int(v)
    sz, b = size_in_basis(r)
    if not sz:
        return False
    want = {"g": (v / 1000, "kg"), "kg": (v, "kg"), "ml": (v / 1000, "l"), "l": (v, "l"), "units": (v, "unit"), "m": (v, "m")}[u]
    return b == want[1] and abs(sz - want[0]) <= 0.01 * want[0]


def cmd_basket(args, paths):
    doc = load_products()
    clubs = parse_clubs(args.clubs)
    lines = {}
    for sp in args.lines:
        lid, eq, rest = sp.partition("=")
        if not eq:
            rest = sp
            lid = sp.partition(":")[0]
        lst, _, amt = rest.partition(":")
        if lst not in doc["lists"]:
            die(f"no saved list {lst!r}; run `products` for the list ids", 2)
        if not re.match(r"^[\w.-]+$", lid):
            die(f"line id {lid!r}: use letters, digits, _ . -", 2)
        lines[lid] = (lst, parse_amount(amt, lst, doc))
    ids = store_ids(args.store) if args.store else lookup_ids(paths)
    skip = store_ids(args.skip, default=[]) if args.skip else []
    w_ = World(paths, [s for s in ids if s not in skip])
    served = [s for s in ids if s in w_.c and s not in skip]
    left_out = {s: "skipped (--skip)" for s in skip if s in ids}
    left_out.update({s: why for s, why in w_.refused.items()})
    if not served:
        die("no store could be used for this basket: " + "; ".join(f"{SHORT[s]} {why}" for s, why in left_out.items()), 1,
            left_out=left_out)
    book = DealBook(w_, clubs, args.coupons)
    work = new_work(args.name, {lid: doc["lists"][lst]["name"] for lid, (lst, a) in lines.items()}, served, left_out)
    tagdef = doc.get("tags", {})
    doubts, res = {}, []
    for lid, (lst, amount) in lines.items():
        L = doc["lists"][lst]
        WL = work["lines"][lid]
        WL["list"] = lst
        utags = set(L.get("unsure_tags", []))
        rows, gone = [], []
        for it in L["items"]:
            cells = {}
            for sid in it["stores"]:
                if sid not in served:
                    continue
                r = w_.c[sid]["products"].get(it["code"])
                if r:
                    cells[sid] = r
                else:
                    gone.append(f"{SHORT[sid]} {it['code']} {it['name']}")
            if cells:
                rows.append((it, cells))
        pb = defaultdict(list)
        for it, c in rows:
            for r in c.values():
                if r.get("price_per") and not r["sold_by_weight"]:
                    pb[r["price_per_basis"]].append(r["price_per"])
        med = {b: sorted(v)[len(v) // 2] for b, v in pb.items()}
        bases = set()                         # a line sold both by weight and by volume (yogurt, sour cream, toothpaste)
        for it, c in rows:
            for r in c.values():
                if not r["sold_by_weight"]:
                    b_ = size_in_basis(r)[1]
                    bases.add(b_ if b_ in ("kg", "l") else name_size(r)[1])
        alike = {"kg", "l"} <= bases
        # rule 31: price per item far out of line with the line's other packs
        ppi = [r["shelf_price"] / count_of(r) for it, c in rows for r in c.values()
               if not r["sold_by_weight"] and count_of(r) and r["shelf_price"]]
        med_item = sorted(ppi)[len(ppi) // 2] if len(ppi) >= 5 else None

        def tags_of(it, r):
            tg = list(it.get("tags", []))
            for t, rx in STATE_TAGS:              # frozen or thawed in this store's name or another store's, short forms too
                if t in utags and t not in tg and rx.search(" ".join(names_of(r))):
                    tg.append(t)
            if med_item and "check_size" not in tg and count_of(r) and r["shelf_price"] and not r["sold_by_weight"]:
                x = r["shelf_price"] / count_of(r)
                if x < med_item / CHECK_SIZE_FACTOR or x > med_item * CHECK_SIZE_FACTOR:
                    tg.append("check_size")
            return tg

        def unsure_of(it, sid, r):
            u = it.get("unsure")
            return u is True or (isinstance(u, list) and sid in u) or bool(set(tags_of(it, r)) & utags)

        if amount["kind"] == "large":
            fit = [r for it, c in rows for sid, r in c.items() if not unsure_of(it, sid, r) and "check_size" not in tags_of(it, r)]
            by = large_by(L)
            counts = [count_of(r) for r in fit if not r["sold_by_weight"]] if by == "items" else []
            if any(counts):
                big = max(c for c in counts if c)
                amount = dict(kind="units", value=float(big), text=f"large pack = {big} items, the largest pack any store sells "
                                                                    f"(a pack whose name gives no count is one item; check-size packs never set it alone)")
            else:
                kinds = Counter(size_in_basis(r)[1] or name_size(r)[1] for r in fit if not r["sold_by_weight"])
                kind_ = by if by in ("kg", "l") else max(("kg", "l"), key=lambda k: kinds.get(k, 0))
                cand = [((comparable_size(r, kind_, med, alike)[0], kind_), r) for r in fit if not r["sold_by_weight"]]
                cand = [(x, r) for x, r in cand if x[0]]

                def sets_large(x, r):
                    """a pack far cheaper per kilo or litre than the line (a size the file may have wrong, such as toothpaste
                    'of 500 ml' at 15.10) sets the large pack only when another store sells the same size."""
                    m_ = (med or {}).get("per kilo" if kind_ == "kg" else "per litre")
                    if not m_ or r["shelf_price"] / x[0] >= m_ / CHECK_SIZE_FACTOR:
                        return True
                    return any(o["store"] != r["store"] and abs(y[0] - x[0]) <= 0.05 * x[0] for y, o in cand)
                sz = [x for x, r in cand if sets_large(x, r)]
                if sz:
                    big = max(sz)
                    amount = dict(kind=big[1], value=round(big[0], 4), text=f"large pack = {big[0]:g} {big[1]}, the largest pack any store sells"
                                  + (" (this list's large is in items, and no pack's count is known)" if by == "items" else ""))
                else:
                    amount = dict(kind="pack", value=1, text="large pack: no size or count known, 1 pack")
        WL["amount"] = amount["text"]
        WL["amount_kind"] = amount["kind"]
        common = L.get("common_size")
        cs_m = re.match(r"^(\d+) items$", common or "")
        multi = bool(cs_m and int(cs_m.group(1)) > 1)       # a product normally sold in multiples: never assume one item
        table, opts, others, wts = [], defaultdict(list), defaultdict(list), defaultdict(list)
        unknown_count = defaultdict(list)
        pieces = defaultdict(list)           # store -> whole pieces whose smallest weight is above the amount
        side = defaultdict(list)             # store -> unsure, new and count-unknown products: (kind, row, refs, marks)
        not_comparable = defaultdict(list)   # store -> (reason, product) for fitting products the amount cannot be counted in
        skipped = defaultdict(dict)          # store -> deal id -> why the ways do not compute it
        for it, cells in rows:
            u = it.get("unsure")
            dtag = doubts.setdefault(it["doubt"], f"D{len(doubts) + 1}") if it.get("doubt") else ""
            row_cells, row_info, row_tags = {}, {}, set()
            for sid, r in cells.items():
                tg = tags_of(it, r)
                row_tags |= set(tg)
                by_rule = bool(set(tg) & utags)
                uns = u is True or (isinstance(u, list) and sid in u) or by_rule
                dids = w_.deals_for(sid, r["barcode"])
                refs = list(dict.fromkeys(x for x in (book.file(sid, d, r["barcode"]) for d in dids) if x))
                txt = f"{r['shelf_price']:.2f}" if r["shelf_price"] is not None else "?"
                if r["sold_by_weight"]:
                    txt += "/kg"
                elif r.get("price_per") is not None:
                    txt += " " + (fmt_per(r["price_per"], r["price_per_basis"]) if plausible(r, med) else "unknown/unit")
                cnt = count_of(r)
                if cnt and amount["kind"] in ("pack", "units") and not r["sold_by_weight"]:
                    txt += f" ({cnt} items)"
                if refs:
                    txt += " " + ",".join(refs)
                if uns:
                    txt += " U"
                row_cells[sid] = txt
                row_info[sid] = dict(shelf=r["shelf_price"], deals=dids, unsure=uns, tags=tg)
                p = add_product(WL, w_.with_same(r, deals=False), "list", dids)
                p["outcome"] = "unsure" if uns else "accept"
                p["show"] = p["by_rule"] = by_rule    # unsure by the list's tags: shown, never counted
                p["reason"] = "; ".join(filter(None, [it.get("doubt", "")] + [tagdef.get(t, {}).get("text", t) for t in tg]))
                if uns and r["shelf_price"] is not None:
                    side[sid].append(("unsure", r, ",".join(refs), " ".join(tagdef.get(t, {}).get("mark", t) for t in tg)))
                if uns or r["shelf_price"] is None:
                    continue
                marks = [tagdef.get(t, {}).get("mark", t) for t in tg] + ([dtag] if dtag else [])
                nm = (r["name"] or r["description"])[:28] + (f" [{' '.join(marks)}]" if marks else "")
                if r["sold_by_weight"]:
                    if amount["kind"] == "kg":
                        a = amount["value"]
                        pc = piece_kg(r)
                        if pc and pc[0] > a + 1e-9:   # a whole piece of at least pc[0] kg: the amount cannot be bought
                            lo, hi = pc
                            best_ = min([(round(r["shelf_price"] * lo, 2), f"{lo:g} kg × {r['shelf_price']:.2f}")]
                                        + [(c, f"{t} [{ref}]") for c, t, ref in weight_deals(book, sid, r, lo, skipped[sid])])
                            pieces[sid].append((best_[0], f"1 whole piece of {lo:g}-{hi:g} kg, priced at the smallest: {best_[1]} "
                                                          f"({lo - a:+g} kg over {a:g} kg) | {r['barcode']} {nm}"))
                            continue
                        wts[sid].append((round(r["shelf_price"] * a, 2), f"{a:g} kg × {r['shelf_price']:.2f} {r['barcode']} {nm}"))
                        for cost, calc, ref in weight_deals(book, sid, r, a, skipped[sid]):
                            wts[sid].append((cost, f"{calc} [{ref}] {r['barcode']} {nm}"))
                    else:
                        not_comparable[sid].append((f"sold by weight at {r['shelf_price']:.2f}/kg; the amount is in "
                                                    f"{'items' if amount['kind'] == 'units' else 'packs'}: ask for kilos",
                                                    f"{r['shelf_price']:.2f}/kg {r['barcode']} {nm}"))
                    continue
                sb, basis = size_in_basis(r)
                q = None
                if amount["kind"] == "pack":
                    q = 1
                elif amount["kind"] in ("kg", "l"):
                    sz, why = comparable_size(r, amount["kind"], med, alike)
                    if sz:
                        q = max(1, round(sz * KSTEP))
                        if why:
                            nm += f" ({why})"
                    else:
                        not_comparable[sid].append((why, f"{r['shelf_price']:.2f} {r['barcode']} {nm}"))
                elif amount["kind"] == "units":
                    if not cnt and multi:
                        unknown_count[sid].append(f"{r['shelf_price']:.2f} {r['barcode']} {nm}")
                        side[sid].append(("count unknown", r, "", ""))
                        continue
                    q = cnt or 1                      # rule 27
                if not q:
                    continue
                if cnt and amount["kind"] == "pack":
                    nm += f" ({cnt} items)"
                target = opts
                if amount["kind"] == "pack" and is_common(r, common) is False:
                    target = others
                target[sid].append((q, r["shelf_price"], f"{r['shelf_price']:.2f}", r["barcode"], nm, None, r, None))
                for M, setp, lab, lim, did in deal_sets(book, sid, r, skipped[sid]):
                    target[sid].append((q * M, setp, lab, r["barcode"], nm, lim, r, did))
            size_txt = it.get("size", "")
            if cells and all(not r["sold_by_weight"] and r.get("price_per") is not None and not plausible(r, med) for r in cells.values()):
                size_txt = f"unknown (file: {size_txt})"
            all_tags = list(it.get("tags", [])) + sorted(t for t in row_tags if t not in it.get("tags", []))
            table.append((it, size_txt, row_cells, [tagdef.get(t, {}).get("mark", t) for t in all_tags], dtag, row_info))
        for sid in served:                   # a condition-and-reward deal across two of the line's products (buy A, get B)
            for target in (opts, others):
                cross_sets(book, sid, target[sid], skipped[sid])
        # upkeep: new and gone
        m = list_matcher(L)
        known = {it["code"] for it in L["items"]} | set(L.get("other_matches", []))
        known_tokens = set().union(*[tokens(norm(it["name"]), m["words"]) for it in L["items"]]) if L["items"] else set()
        new, unlikely = [], []
        for sid in served:
            for r in w_.c[sid]["products"].values():
                if r["barcode"] in known:
                    continue
                if match(text_of(r), m["words"], False, m["with_"], m["not_"]):
                    dids = w_.deals_for(sid, r["barcode"])
                    refs = list(dict.fromkeys(x for x in (book.file(sid, d, r["barcode"]) for d in dids) if x))
                    row = (f"{SHORT[sid]} | {r['barcode']} | {r['name']}"
                           + (f" [{r['description']}]" if r["description"] and r["description"] != r["name"] else "")
                           + (f" | {r['shelf_price']:.2f}{'/kg' if r['sold_by_weight'] else ''}" if r["shelf_price"] is not None else "")
                           + (" " + ",".join(refs) if refs else ""))
                    p = add_product(WL, w_.with_same(r, deals=False), "upkeep", dids)
                    if likely_new(r, L, m["words"], known_tokens):
                        new.append(row)
                        side[sid].append(("new", r, ",".join(refs), ""))
                    else:
                        unlikely.append(row)
                        side[sid].append(("unlikely new", r, ",".join(refs), ""))
                        if not p["outcome"]:
                            p["outcome"] = "unlikely"
                            p["reason"] = "new in the files; shares no word with the list's products"
        T = {"pack": lambda v: int(v), "units": lambda v: int(round(v)), "kg": lambda v: int(round(v * KSTEP)),
             "l": lambda v: int(round(v * KSTEP))}.get(amount["kind"], lambda v: 0)(amount["value"] or 0)
        unit_name = {"pack": "packs", "units": "items", "kg": "kg", "l": "l"}.get(amount["kind"], "")

        def show(n):
            return f"{n / KSTEP:g} {unit_name}" if amount["kind"] in ("kg", "l") else f"{n} {unit_name}"

        def fmt(m_):
            cost, c, parts = m_
            calc = " + ".join(f"{n} × {lab}" for n, lab, code, nm in parts)
            who = " ; ".join(f"{code} {nm}" for code, nm in dict.fromkeys((p[2], p[3]) for p in parts))
            per = ""
            if amount["kind"] in ("kg", "l"):
                per = f", {cost / (c / KSTEP):.2f} per {unit_name}"
            elif amount["kind"] == "units":
                per = f", {cost / c:.2f} per item"
            return cost, f"{calc} = {show(c)}{per} | {who}"

        def ways_for(pool):
            by_code = defaultdict(list)
            for o in pool:
                by_code[o[3]].append(o[:6])
            singles = [x for x in (cheapest_mix(oo, T) for oo in by_code.values()) if x]
            fs = sorted(fmt(x) for x in singles)
            mix = cheapest_mix([o[:6] for o in mix_pool(pool)], T)
            found = []
            if mix and len({p[2] for p in mix[2]}) > 1 and (not fs or mix[0] < fs[0][0] - 0.005):
                found.append((mix[0], "MIX " + fmt(mix)[1]))
            return found + fs

        ways, other_ways, cheaper_other, same_amount = {}, {}, {}, {}
        for sid in served:
            found = list(wts[sid])
            if T:
                found += ways_for(opts[sid])
            found.sort()
            ways[sid] = found[:3]
            if T and others[sid]:
                best = ways[sid][0][0] if ways[sid] else None
                o = []
                best_pu = None
                if best is not None and opts[sid]:
                    rr = [x[6] for x in opts[sid]]
                    sz = [size_in_basis(r)[0] for r in rr if size_in_basis(r)[0]]
                    if sz and len(set(round(s, 4) for s in sz)) == 1:
                        best_pu = (best / (T * sz[0]), size_in_basis(rr[0])[1])
                for cost, txt in ways_for(others[sid])[:3]:
                    diff = f"{cost - best:+.2f} for {T} packs vs the cheapest common-size way" if best is not None else "no common-size way"
                    codes = [x for x in others[sid] if txt.split(" | ")[-1].startswith(x[3])]
                    if codes and size_of(codes[0][6]) != "unknown":
                        diff = f"size {size_of(codes[0][6])}, common size {common}; " + diff
                    pu = None
                    if best_pu:
                        if codes:
                            s2, b2 = size_in_basis(codes[0][6])
                            if s2 and b2 == best_pu[1]:
                                pu = cost / (T * s2) - best_pu[0]
                                diff += f"; {pu:+.2f} per {UNIT_EN.get(b2, b2).rstrip('s')}"
                    o.append((cost, f"{txt} ({diff})"))
                    # cheaper: per kilo or litre when both sizes are known, else for the same number of packs
                    if best is not None and sid not in cheaper_other and (pu < -0.005 if pu is not None else cost < best - 0.005):
                        unit = {"kg": "KG", "l": "LITRE"}.get(best_pu[1], best_pu[1].upper()) if pu is not None else ""
                        cheaper_other[sid] = (cost, o[-1][1], f"CHEAPER PER {unit} IN ANOTHER SIZE" if unit else "CHEAPER IN ANOTHER SIZE")
                other_ways[sid] = o
            cs = common_base(common)
            if T and amount["kind"] == "pack" and cs and others[sid]:
                # rule 28: the same total amount in fewer, bigger packs, when it costs less than the first way
                best = ways[sid][0][0] if ways[sid] else None
                total = T * cs[0]
                by_code = defaultdict(list)
                for o in others[sid]:
                    by_code[o[3]].append(o)
                for code, oo in by_code.items():
                    s2, b2 = size_in_basis(oo[0][6])
                    if not s2 or b2 != cs[1]:
                        continue
                    k = total / s2
                    if abs(k - round(k)) > 0.01 or not 1 <= round(k) < T:
                        continue
                    k = int(round(k))
                    mx = cheapest_mix([o[:6] for o in oo], k)
                    if not mx or mx[1] != k or (best is not None and mx[0] >= best - 0.005):
                        continue
                    if sid not in same_amount or mx[0] < same_amount[sid][0]:
                        tot = f"{total * 1000:g} {'g' if cs[1] == 'kg' else 'ml'}" if total < 1 else f"{total:g} {cs[1]}"
                        same_amount[sid] = (mx[0], f"{fmt(mx)[1]} ({k} × {size_of(oo[0][6])} = {tot}; the first way: {T} × {common} = {tot}"
                                                   + (f" for {best:.2f})" if best is not None else ")"))
        could = {}
        for sid in served:                   # which unsure, new and count-unknown products could cost less than the first way
            best = ways[sid][0][0] if ways[sid] else None
            rows_ = []
            for kind, r, refs, marks in side[sid]:
                e = side_cost(r, amount, T, med)
                cheaper = best is None or (e < best - 0.005 if e is not None else r["shelf_price"] < best - 0.005)
                rows_.append((cheaper, f"{kind} {r['shelf_price']:.2f}{'/kg' if r['sold_by_weight'] else ''}"
                                       + (f" ({e:.2f} for the amount)" if e is not None else " (cost for the amount unknown)")
                                       + f" {r['barcode']} {(r['name'] or r['description'])[:28]}"
                                       + (f" [{marks}]" if marks else "") + (f" {refs}" if refs else "")))
            could[sid] = rows_
        for sid in served:                   # a deal computed for one product of the line is not listed as skipped
            for o in opts[sid] + others[sid]:
                skipped[sid].pop(o[7], None)
        not_computed = {sid: [(book.name(sid, k.split("@")[0]), book.w_.c[sid]["deals"][k.split("@")[0]]["text"], why)
                              for k, why in skipped[sid].items()]
                        for sid in served if skipped[sid]}
        res.append(dict(line=lid, list=lst, L=L, amount=amount, table=table, ways=ways, other_ways=other_ways, new=new, gone=gone,
                        unlikely=unlikely,
                        cheaper_other=cheaper_other, same_amount=same_amount, pieces=pieces, could=could,
                        unknown_count=unknown_count, not_computed=not_computed, not_comparable=not_comparable))
    save_work(paths, work)

    # ---- output: a flat table by default, --json for the same content as JSON
    stores_ = [SHORT[s] for s in served]
    clubs_txt = ", ".join(f"{k}:{v}" for k, vs in clubs.items() for v in vs) or "none"
    head = [f"BASKET {args.name} | working list started | clubs: {clubs_txt} | coupons: {'yes' if args.coupons else 'none confirmed'} | prices in NIS"]
    for sid in served:
        b = w_.brief[sid]
        head.append(f"STORE {SHORT[sid]} {sid} | {b['status']} | as of {b['as_of']} | delivery {SID[sid].get('delivery_fee') or 0:.2f}"
                    + (f" | minimum order {SID[sid]['minimum_order']:.2f}" if SID[sid].get("minimum_order") else "")
                    + (" | " + "; ".join(b["reasons"]) if b["reasons"] else ""))
    for sid, why in left_out.items():
        head.append(f"STORE {SHORT[sid]} {sid} | LEFT OUT | {why}")
    head.append("CELL: shelf price (NIS; /kg when sold by weight), price per kg, l, unit or m (unknown: the source size is impossible), "
                "(N items) for a multipack, deal refs; U = unsure: shown, never counted. TAGS: "
                + "; ".join(f"{d['mark']} {d['text']}" for t, d in tagdef.items()))
    body, n_rows, n_new, n_gone, n_unlikely = [], 0, 0, 0, 0
    full = args.full
    bn = args.name
    for x in res:
        L = x["L"]
        lid = x["line"]
        body.append("")
        body.append(f"== {lid} = {x['list']} | {L['name']} | fits: {L['fits']} | {L['checked']} {L['made']}"
                    + (f" | unsure tags: {', '.join(L['unsure_tags'])}" if L.get("unsure_tags") else "")
                    + (f" | common size: {L['common_size']}" if L.get("common_size") else "") + f" | amount: {x['amount']['text']}")
        if full:
            body.append("code | name | size | " + " | ".join(stores_) + " | tags")
            for it, size_txt, cells, ct, dt, _ in x["table"]:
                body.append(" | ".join([it["code"], it["name"], size_txt] + [cells.get(s, "-") for s in served] + [" ".join(ct + ([dt] if dt else []))]))
            body.append(f"count: {len(x['table'])} products")
        else:
            body.append(f"table: {len(x['table'])} products, not printed: `list show {lid} --basket {bn}` lists them with prices, "
                        "or run basket with --full")
        n_rows += len(x["table"])
        quiet = []
        for sid in served:
            S = SHORT[sid]
            top = [f"{cost:.2f} = {calc}" for cost, calc in x["ways"].get(sid, [])]
            by_size = x["amount"]["kind"] == "pack" and L.get("common_size") not in (None, "by weight")
            label = f"ways (common size {L['common_size']})" if by_size else "ways"
            if x["same_amount"].get(sid):                # the same total amount in fewer, bigger packs, for less
                c, t = x["same_amount"][sid]
                top.insert(1 if top else 0, f"SAME AMOUNT IN BIGGER PACKS {c:.2f} = {t}")
            if x["cheaper_other"].get(sid):               # rule 28: a cheaper pack of another size sits beside the first way
                c, t, lab = x["cheaper_other"][sid]
                top.insert(1 if top else 0, f"{lab} {c:.2f} = {t}")
            if top:
                body.append(f"{label} {S}: " + " || ".join(top))
            elif x["other_ways"].get(sid):
                body.append(f"{label} {S}: none in the common size {L.get('common_size')}; the store sells other sizes (next line)")
            elif x["pieces"].get(sid):
                body.append(f"{label} {S}: none for this amount; whole pieces only (next lines)")
            elif x["not_comparable"].get(sid):
                body.append(f"{label} {S}: none comparable for this amount; the store sells {len(x['not_comparable'][sid])} fitting "
                            "products that cannot be counted in it (next line)")
            else:
                body.append(f"{label} {S}: none from counted products (all unsure, missing, or size or count unknown)")
            if x["other_ways"].get(sid):
                body.append(f"other sizes {S}: " + " || ".join(f"{c:.2f} = {t}" for c, t in x["other_ways"][sid]))
            if x["pieces"].get(sid):
                pc = sorted(x["pieces"][sid])
                body.append(f"whole pieces {S}: {len(pc)}, not in the ways (the name gives a piece weight above the amount): "
                            + " || ".join(f"{c:.2f} = {t}" for c, t in pc))
            if x["not_comparable"].get(sid):
                nk = x["not_comparable"][sid]
                body.append(f"not comparable {S}: {len(nk)} fitting products not in the ways for this amount: "
                            + " || ".join(f"{t} ({why})" for why, t in nk))
            if x["not_computed"].get(sid):
                nc = x["not_computed"][sid]
                body.append(f"deals not in the ways {S}: {len(nc)}, read them: "
                            + " || ".join(f'{ref} "{txt}" ({why})' for ref, txt, why in nc))
            if full:
                if x["unknown_count"].get(sid):
                    body.append(f"count unknown {S}: {len(x['unknown_count'][sid])} products whose count is unknown, "
                                "not in the ways (read the size): " + " || ".join(x["unknown_count"][sid]))
            else:
                cand = x["could"].get(sid, [])
                yes = [t for c, t in cand if c]
                if yes:
                    body.append(f"could be cheaper {S}: {len(yes)} of {len(cand)} unsure, new or count-unknown products: "
                                + " || ".join(yes)
                                + (f" ({len(cand) - len(yes)} not printed, none cheaper than the first way: "
                                   f"`list show {lid} --store {S} --basket {bn}`)" if len(cand) > len(yes) else ""))
                elif cand:
                    quiet.append(f"{S} {len(cand)}")
        if quiet:                                        # one line for the stores where none could be cheaper
            body.append(f"could be cheaper: none of the unsure, new or count-unknown products beats the first way in "
                        f"{', '.join(quiet)} (not printed: `list show {lid} --store S --basket {bn}`)")
        if x["new"] or x["unlikely"] or x["gone"] or full:
            body.append(f"upkeep: {len(x['new'])} new, {len(x['unlikely'])} unlikely new (marked unlikely, not blocking; "
                        f"list mark accept if one fits), {len(x['gone'])} gone")
        if full:
            body += ["NEW " + n for n in x["new"]] + ["UNLIKELY NEW " + n for n in x["unlikely"]]
        elif x["new"]:
            body.append(f"NEW rows: {len(x['new'])}, printed above only when they could be cheaper; mark each: "
                        f"`list show {lid} --open --basket {bn}`")
        body += ["GONE " + g for g in x["gone"]]
        n_new += len(x["new"])
        n_unlikely += len(x["unlikely"])
        n_gone += len(x["gone"])
    foot = ["", "DOUBTS: " + " | ".join(f"{v} {k}" for k, v in doubts.items())] if doubts else [""]
    foot.append("DEALS (usable; identical deals share a ref; full rows: deals --id ID --store ID):")
    n_deals = 0
    shown = set(re.findall(r"\b[A-Z]{2}\d+\b", "\n".join(body)))
    hidden = 0
    for sid in served:
        for ref, e in book.used[sid].items():
            if full or ref in shown:
                foot.append(f"{ref} ({'='.join(e['ids'])}): {e['text']}")
            else:
                hidden += 1
            n_deals += len(e["ids"])
    if hidden:
        foot.append(f"{hidden} more usable deals on rows not printed, not printed: run basket with --full, or `deals --store ID --id ID`")
    for sid in served:
        if book.notes[sid]:
            foot.append(f"STORE NOTE {SHORT[sid]}: " + " | ".join(f"deal {d} \"{e['text']}\" covers {e['items']} products, {len(e['codes'])} of this basket's rows"
                                                                  for d, e in book.notes[sid].items()))
            n_deals += len(book.notes[sid])
    for sid in served:
        if book.unusable[sid]:
            cl = {d: e for d, e in book.unusable[sid].items() if e["kind"] == "club"}
            cp = {d: e for d, e in book.unusable[sid].items() if e["kind"] == "coupon"}
            foot.append(f"NOT USABLE {SHORT[sid]}: {len(cl)} club deals, {len(cp)} coupon deals on this basket's rows (offer as questions): "
                        + " | ".join(f"{d} \"{e['text']}\" ({len(e['codes'])} rows)" for d, e in list(cl.items()) + list(cp.items())))
            n_deals += len(book.unusable[sid])
    counts = (f"count: {len(res)} lines, {n_rows} products, {n_new} new, {n_unlikely} unlikely new, {n_gone} gone, "
              f"{n_deals} deals, {len(served)} stores")
    if args.json:
        print(json.dumps(dict(command="basket", head=head, count=len(res),
                              counts=dict(lines=len(res), products=n_rows, new=n_new, unlikely_new=n_unlikely, gone=n_gone, deals=n_deals),
                              stores={SHORT[s]: w_.brief[s] for s in served}, left_out=left_out,
                              lines=[dict(line=x["line"], list=x["list"], amount=x["amount"]["text"], amount_kind=x["amount"]["kind"],
                                          amount_value=x["amount"].get("value"), count=len(x["table"]),
                                          rows=[dict(code=it["code"], name=it["name"], size=st_, tags=ct, doubt=dt,
                                                     cells={SHORT[s]: dict(info[s], text=c[s]) for s in c})
                                                for it, st_, c, ct, dt, info in x["table"]],
                                          ways={SHORT[s]: v for s, v in x["ways"].items()},
                                          other_sizes={SHORT[s]: v for s, v in x["other_ways"].items()},
                                          count_unknown={SHORT[s]: v for s, v in x["unknown_count"].items()},
                                          not_comparable={SHORT[s]: [dict(product=t, reason=why) for why, t in v]
                                                          for s, v in x["not_comparable"].items()},
                                          deals_not_in_ways={SHORT[s]: [dict(ref=a, text=b, reason=c) for a, b, c in v]
                                                             for s, v in x["not_computed"].items()},
                                          new=x["new"], unlikely_new=x["unlikely"], gone=x["gone"]) for x in res],
                              doubts={v: k for k, v in doubts.items()},
                              deals={SHORT[s]: dict(book.used[s]) for s in served},
                              notes={SHORT[s]: {d: dict(e, codes=sorted(e["codes"])) for d, e in book.notes[s].items()} for s in served},
                              not_usable={SHORT[s]: {d: dict(e, codes=sorted(e["codes"])) for d, e in book.unusable[s].items()} for s in served}),
                         ensure_ascii=False))
    else:
        print("\n".join(head + body + foot))       # the count line goes to standard error only, once
    sys.stdout.flush()
    print(counts, file=sys.stderr)
    sys.exit(0)


# ---------------------------------------------------------------- list commands
def parse_lines(items):
    lines = {}
    for x in items:
        k, _, t = x.partition("=")
        if not re.match(r"^[\w.-]+$", k):
            die(f"line id {k!r}: use letters, digits, _ . -", 2)
        lines[k] = t or k
    return lines


def cmd_list(args, paths):
    sub = args.lcmd
    if sub == "start":
        status = read_status(paths).get("stores", {})
        skip = store_ids(args.skip, default=[]) if args.skip else []
        ids = lookup_ids(paths)
        served = [s for s in ids if s not in skip and status.get(s, {}).get("status") not in (None, "FAILED", "BLOCKED")]
        left_out = {s: "skipped (--skip)" for s in skip}
        left_out.update({s: f"{status[s]['status']}" if s in status else "not updated" for s in ids if s not in served and s not in skip})
        lines = parse_lines(args.lines)
        w = new_work(args.name, lines, served, left_out)
        save_work(paths, w)
        out(dict(command="list start", basket=args.name, count=len(lines), lines=lines, stores=served, left_out=left_out),
            f"count: {len(lines)} lines, {len(served)} stores")
    w = load_work(paths, current_basket(paths, args))
    if sub == "add":
        added = parse_lines(args.lines)
        for k in added:
            if k in w["lines"]:
                die(f"line {k!r} already exists in basket {w['basket']!r}", 2)
        for k, t in added.items():
            w["lines"][k] = new_line(t)
        save_work(paths, w)
        out(dict(command="list add", basket=w["basket"], count=len(added), lines=added), f"count: {len(added)} lines added")
    if sub == "show":
        L = get_line(w, args.line)
        st = set(store_ids(args.store)) if args.store else None
        rows = [p for p in L["products"].values() if visible(L, p) and (st is None or p["store"] in st) and (not args.open or not p["outcome"])]
        hidden = sum(1 for p in L["products"].values() if not visible(L, p))
        rows.sort(key=lambda p: (p["store"], p["price_per"] if p.get("price_per") is not None else 1e9))
        print(json.dumps(dict(command="list show", basket=w["basket"], line=args.line, text=L["text"], list=L["list"], amount=L.get("amount"),
                              count=len(rows), hidden_helper_rows=hidden, choices=L["choices"],
                              searches=[f"{s['by']}: {' '.join(s['words'])} ({s['count']} found)" for s in L["searches"]]), ensure_ascii=False))
        for p in rows:
            print(row_line(p))
        print(f"count: {len(rows)} products ({hidden} helper rows hidden)", file=sys.stderr)
        sys.exit(0)
    if sub == "mark":
        L = get_line(w, args.line)
        reason = " ".join(args.reason or [])
        if args.outcome == "reject" and not reason:
            die("reject needs --reason TEXT", 2)
        if not (args.codes or args.match or args.rest):
            die("mark needs CODE[@STORE] ..., --match WORD or --rest", 2)
        picked = []
        targets = []
        for t in args.codes or []:
            code, _, st = t.partition("@")
            targets.append((code, set(store_ids([st])) if st else None))
        settled = []
        for key, p in L["products"].items():
            if not visible(L, p):
                continue
            by_code = any(p["code"] == c and (s is None or p["store"] in s) for c, s in targets)
            bulk = (args.rest and not p["outcome"]) or (args.match and any(norm(x) in text_of(p) for x in args.match))
            if by_code:
                picked.append(p)
            elif bulk:
                if p.get("marked") and p["outcome"] != args.outcome:
                    settled.append(p)            # an earlier list mark stands: change it by its code
                else:
                    picked.append(p)
        if not picked:
            die("nothing matched; check the codes, --match words or --rest"
                + (f" ({len(settled)} matched but are already settled; change one by its code)" if settled else ""), 1)
        for p in picked:
            p["outcome"] = args.outcome
            p["marked"] = True
            if reason or args.outcome == "accept":
                p["reason"] = reason         # an accept drops an old reject reason
            if args.show:
                p["show"] = True
            if args.outcome == "accept":
                p["by_rule"] = False
        save_work(paths, w)
        out(dict(command="list mark", line=args.line, outcome=args.outcome, count=len(picked), rows=[row_line(p) for p in picked],
                 skipped_settled=len(settled), skipped=[row_line(p) for p in settled]),
            f"count: {len(picked)} marked {args.outcome} - reread them"
            + (f"; {len(settled)} skipped: already settled by an earlier list mark (change one by its code)" if settled else ""))
    if sub == "choose":
        specs = []
        if args.file:
            try:
                for i, ln in enumerate(open(args.file, encoding="utf-8"), 1):
                    if ln.strip():
                        specs.append(json.loads(ln))
            except (OSError, ValueError) as e:
                die(f"choose --file: {e}", 2)
        else:
            if not args.line or not args.store_pos:
                die("list choose LINE STORE (CODE --qty N [--deal ID --cost X] | --missing [--offer CODE]), or list choose --file FILE", 2)
            sp = dict(line=args.line, store=args.store_pos)
            if args.missing:
                sp.update(missing=True, offer=args.offer)
            else:
                if not args.code or args.qty is None:
                    die("choose needs CODE and --qty N (kilos for a product sold by weight, packs otherwise)", 2)
                sp.update(code=args.code, qty=args.qty, deal=args.deal, cost=args.cost, add=args.add)
            specs.append(sp)
        done = []
        for sp in specs:
            L = get_line(w, sp.get("line", ""))
            sid = store_ids([str(sp.get("store", ""))])[0]
            if sid not in w["stores"]:
                die(f"{sp['line']}: {sid} is not in this basket ({w['left_out'].get(sid, 'not served')})", 2)
            if sp.get("missing"):
                if sp.get("offer") and f"{sid}:{sp['offer']}" not in L["products"]:
                    die(f"{sp['line']}: offer {sp['offer']} is not on the line in {sid}", 2)
                L["choices"][sid] = dict(missing=True, offer=sp.get("offer"))
                done.append(f"{sp['line']} {SHORT[sid]} missing" + (f", offer {sp['offer']} (shown, not counted)" if sp.get("offer") else ""))
                continue
            p = L["products"].get(f"{sid}:{sp.get('code')}")
            if not p:
                die(f"{sp['line']}: {sid}:{sp.get('code')} is not on the line; search for it with --line first", 2)
            qty = num(sp.get("qty"))
            if not qty or qty <= 0:
                die(f"{sp['line']} {sid}: --qty must be a positive number", 2)
            unit = "kg" if p["sold_by_weight"] else "packs"
            if unit == "packs" and qty != int(qty):           # rule 30
                die(f"{sp['line']} {sid}: {sp['code']} is sold in packs; --qty {qty:g} is not a whole number of packs", 2)
            if sp.get("deal"):
                if sp["deal"] not in p["deals"]:
                    die(f"{sp['line']} {sid}: deal {sp['deal']} is not attached to {sp['code']}; attached: {p['deals']}", 2)
                if sp.get("cost") is None:
                    die(f"{sp['line']} {sid}: a deal needs --cost (the counted cost for this line, NIS)", 2)
                cost = round(num(sp["cost"]), 2)
            else:
                cost = round(p["shelf_price"] * qty, 2)
            part = dict(code=sp["code"], name=p["name"], qty=qty, unit=unit, shelf_price=p["shelf_price"], deal=sp.get("deal"), cost=cost)
            old = L["choices"].get(sid)
            if sp.get("add") and old and not old.get("missing"):     # a mix: several products for one line in one store
                parts = parts_of(old) + [part]
                L["choices"][sid] = dict(parts[0], parts=parts, cost=round(sum(x["cost"] for x in parts), 2))
            else:
                L["choices"][sid] = part
            done.append(f"{sp['line']} {SHORT[sid]} {sp['code']} × {qty:g} {unit} = {cost:.2f}" + (f" (deal {sp['deal']})" if sp.get("deal") else "")
                        + (f"; the line's mix in {SHORT[sid]}: {len(L['choices'][sid]['parts'])} products, {L['choices'][sid]['cost']:.2f}"
                           if L["choices"][sid].get("parts") else ""))
        save_work(paths, w)
        out(dict(command="list choose", count=len(done), recorded=done), f"count: {len(done)} choices")
    if sub in ("check", "total"):
        fails = check_work(w)
        if sub == "check" or fails:
            out(dict(command=f"list {sub}", basket=w["basket"], ok=not fails, count=len(fails), failures=fails,
                     left_out=w["left_out"]),
                f"count: {len(fails)} failures" + (" (total refused until list check passes)" if sub == "total" and fails else ""),
                0 if not fails else 1)
        served = w["stores"]
        status = read_status(paths).get("stores", {})
        tot = {}
        for sid in served:
            items = sum(L["choices"][sid]["cost"] for L in w["lines"].values() if not L["choices"][sid].get("missing"))
            missing = [lid for lid, L in w["lines"].items() if L["choices"][sid].get("missing")]
            offers = {lid: L["choices"][sid]["offer"] for lid, L in w["lines"].items() if L["choices"][sid].get("offer")}
            fee = SID[sid].get("delivery_fee") or 0.0
            mo = SID[sid].get("minimum_order")
            tot[SHORT[sid]] = dict(store=sid, items=round(items, 2), delivery=fee, total=round(items + fee, 2), missing=missing,
                                   offered_not_counted=offers, status=status.get(sid, {}).get("status", ""),
                                   reasons=status.get(sid, {}).get("reasons", []), as_of=status.get(sid, {}).get("as_of", ""),
                                   minimum_order=mo, below_minimum_order=bool(mo and items < mo))
        common = [lid for lid, L in w["lines"].items() if all(not L["choices"][sid].get("missing") for sid in served)]
        fair = dict(lines=common, left_out=[lid for lid in w["lines"] if lid not in common],
                    items={SHORT[sid]: round(sum(w["lines"][lid]["choices"][sid]["cost"] for lid in common), 2) for sid in served})
        local = [sid for sid in served if not (SID[sid].get("delivery_fee") or 0)]
        split, by_store, gap, ties, wins = {}, defaultdict(list), [], {}, Counter()
        for lid, L in w["lines"].items():
            opts_ = [(L["choices"][sid]["cost"], sid) for sid in local if not L["choices"][sid].get("missing")]
            if not opts_:
                gap.append(lid)
                continue
            lo = min(c for c, _ in opts_)
            ties[lid] = (lo, [sid for c, sid in opts_ if abs(c - lo) < 0.005])
            if len(ties[lid][1]) == 1:
                wins[ties[lid][1][0]] += 1
        for lid, (lo, sids) in ties.items():
            sid = max(sids, key=lambda s: (wins[s], -local.index(s)))    # a tie goes to the store already in the walk
            split[lid] = dict(store=SHORT[sid], cost=lo)
            by_store[SHORT[sid]].append(lid)
        split_total = round(sum(v["cost"] for v in split.values()), 2)
        walk = dict(local_stores=[SHORT[s] for s in local], split=split, stores_in_split=dict(by_store), split_total=split_total,
                    missing_in_every_local_store=gap,
                    each_local_store={SHORT[s]: dict(items=tot[SHORT[s]]["items"], missing=tot[SHORT[s]]["missing"]) for s in local},
                    line=(f"Walking: {' and '.join(by_store)}, ₪{split_total:.2f}" + (f" (not in any local store: {', '.join(gap)})" if gap else "")
                          + "; one store: " + ", ".join(f"{SHORT[s]} ₪{tot[SHORT[s]]['items']:.2f}"
                                                       + (f" (missing {', '.join(tot[SHORT[s]]['missing'])})" if tot[SHORT[s]]["missing"] else "")
                                                       for s in sorted(local, key=lambda s: tot[SHORT[s]]["items"]))) if local else "no local store in this basket")
        left = {SHORT[s]: why for s, why in w["left_out"].items()}
        out(dict(command="list total", basket=w["basket"], count=len(tot), currency="NIS", totals=tot, common_items=fair,
                 without_delivery=walk, left_out=left),
            f"count: {len(tot)} stores" + (f"; left out: {', '.join(f'{k} ({v[:40]})' for k, v in left.items())}" if left else ""))


# ---------------------------------------------------------------- products
def common_size_of(items):
    """rule 28: an item count when most names state one, otherwise the commonest size, or 'by weight'."""
    if not items:
        return None
    counts = [count_in_text(it["name"]) for it in items]
    stated = [c for c in counts if c]
    if len(stated) * 2 > len(items):
        return f"{Counter(stated).most_common(1)[0][0]} items"
    sizes = Counter(it.get("size", "") for it in items if it.get("size") not in (None, "", "unknown"))
    return sizes.most_common(1)[0][0] if sizes else None


FINALS = str.maketrans("ךםןףץ", "כמנפצ")


def stem(word):
    """one form for singular and plural: Hebrew final letters and the endings ים ות ה ת י; English s and es."""
    w = norm(word).translate(FINALS).strip("\"'.")
    if re.search(r"[a-z]", w):
        return re.sub(r"(?<=\w\w\w)(es|s)$", "", w)
    for suf in ("יות", "ים", "ות", "יה", "ה", "ת", "י"):
        if w.endswith(suf) and len(w) - len(suf) >= 2:
            return w[:-len(suf)]
    return w


def lists_for(doc, words):
    """the saved lists whose id, name, fits or search words share a word's stem (ביצה, ביצים and eggs find eggs_L)."""
    qs = [stem(x) for x in words if stem(x)]
    found = []
    for k, L in doc["lists"].items():
        toks = re.split(r"[\s_,;()/]+", " ".join([k, L["name"], L["fits"]] + L.get("words", [])))
        st = {stem(t) for t in toks if t}
        st = {t for t in st if len(t) >= 2}
        if any(q == t or (len(q) >= 3 and len(t) >= 3 and (q.startswith(t) or t.startswith(q))) for q in qs for t in st):
            found.append(k)
    return found


def cmd_products(args, paths):
    doc = load_products()
    if args.pcmd != "save":
        keep = lists_for(doc, args.find) if args.find else list(doc["lists"])
        idx = [dict(id=k, name=v["name"], fits=v["fits"], checked=v["checked"], codes=len(v["items"]),
                    common_size=v.get("common_size")) for k, v in doc["lists"].items() if k in keep]
        print(json.dumps(dict(command="products", words=args.find or [], count=len(idx), of=len(doc["lists"])), ensure_ascii=False))
        for x in idx:
            print(f"{x['id']} | {x['name']} | {x['fits']} | {x['checked']}, {x['codes']} codes" + (f", common size {x['common_size']}" if x["common_size"] else ""))
        print(f"count: {len(idx)} lists" + (f" of {len(doc['lists'])} fit {' '.join(args.find)} (run `products` for all)" if args.find else ""),
              file=sys.stderr)
        sys.exit(0)
    lst = args.list
    if not re.match(r"^[\w.-]+$", lst):
        die(f"list id {lst!r}: use letters, digits, _ . -", 2)
    w = load_work(paths, current_basket(paths, args))
    L = get_line(w, args.line)
    open_ = [k for k, p in L["products"].items() if not p["outcome"]]
    if open_:
        die(f"{len(open_)} products on the line have no outcome; mark them first", 1, open=open_[:20])
    old = doc["lists"].get(lst)
    if old is None and not (args.name and args.fits):
        die("a new list needs --name TEXT and --fits TEXT", 2)
    my_words = [x for s in L["searches"] if s["by"] == "me" for x in s["words"]]
    entry = old or dict(name=" ".join(args.name), fits=" ".join(args.fits), checked="", source=f"search of basket {w['basket']}",
                        made=f"{today()[:4]}-{today()[4:6]}-{today()[6:]}", words=[], items=[], other_matches=[])
    if old and args.name:
        entry["name"] = " ".join(args.name)
    if old and args.fits:
        entry["fits"] = " ".join(args.fits)
    entry["words"] = list(dict.fromkeys(entry.get("words", []) + my_words))
    if not old:
        helper = any("helper" in p["found_by"] for p in L["products"].values())
        entry["checked"] = "less checked: one search with a second searcher" if helper else "less checked: one search, no second searcher"
    items = {it["code"]: it for it in entry["items"]}
    other = set(entry.get("other_matches", []))
    added = rejected = 0
    for p in L["products"].values():
        if p["outcome"] in ("accept", "unsure"):
            it = items.setdefault(p["code"], dict(code=p["code"], name=max(p["name"], p["description"], key=len).strip(),
                                                  size=p.get("size", "unknown"), stores=[]))
            if p["store"] not in it["stores"]:
                it["stores"].append(p["store"])
                added += 1
            if p["outcome"] == "unsure" and not p.get("by_rule"):
                it["unsure"] = True
            elif p["outcome"] == "accept" and it.get("unsure") is True and p.get("found_by") != ["list"]:
                it.pop("unsure", None)
            if p["reason"] and p.get("found_by") != ["list"]:
                it["doubt"] = p["reason"]
            other.discard(p["code"])
        elif p["outcome"] == "reject" and p["code"] not in items:
            other.add(p["code"])
            rejected += 1
    dropped = 0
    if args.drop_gone:
        status = read_status(paths).get("stores", {})
        caches = {}
        for sid in {s for it in items.values() for s in it["stores"]}:
            if status.get(sid, {}).get("status") in ("OK", "STALE", "PARTIAL"):
                try:
                    caches[sid] = set(json.load(open(os.path.join(paths.cache, sid + ".json"), encoding="utf-8"))["products"])
                except (OSError, ValueError):
                    pass
        for it in items.values():
            keep = [s for s in it["stores"] if s not in caches or it["code"] in caches[s]]
            dropped += len(it["stores"]) - len(keep)
            it["stores"] = keep
        items = {k: v for k, v in items.items() if v["stores"]}
    entry["items"] = sorted(items.values(), key=lambda x: x["code"])
    entry["other_matches"] = sorted(other)
    if not old or not entry.get("common_size"):
        entry["common_size"] = common_size_of([it for it in entry["items"] if not it.get("unsure")])
    doc["lists"][lst] = entry
    write_products(doc, lst)
    out(dict(command="products save", written=True, list=lst, count=len(entry["items"]), store_rows_added=added,
             other_matches_added=rejected, store_rows_dropped_gone=dropped, words=entry["words"], common_size=entry.get("common_size"),
             note="your computer may not keep this file: keep the new products in memory and show them to the user"),
        f"count: {len(entry['items'])} codes saved in list {lst}")


# ---------------------------------------------------------------- lookups: search, barcode, weighed, deals, clubs
def cmd_search(args, paths):
    if args.line and args.by not in ("me", "helper"):
        die("search --line LINE needs --by me|helper", 2)
    ids = store_ids(args.store) if args.store else lookup_ids(paths)
    w = World(paths, ids)
    words = [norm(x) for x in args.words]
    nots = [norm(x) for x in args.not_ or []]
    res = []
    for sid in ids:
        if sid not in w.c or sid not in w.brief:
            continue
        for r in w.c[sid]["products"].values():
            hit = match(text_of(r), words, args.all, (), nots)
            if hit:
                rr = w.with_same(r)
                rr["matched_words"] = hit
                res.append(rr)
    per = Counter(SHORT[r["store"]] for r in res)
    if args.line:
        wk = load_work(paths, current_basket(paths, args))
        L = get_line(wk, args.line)
        L["searches"].append(dict(by=args.by, words=args.words, all=args.all, not_=args.not_ or [], count=len(res)))
        for r in res:
            if r["store"] in wk["stores"]:
                add_product(L, r, args.by, [d["id"] for d in r["deals"]])
        save_work(paths, wk)
    fit = lists_for(load_products(), args.words)
    w.done(dict(command="search", words=args.words, all=args.all, not_words=args.not_ or [], count=len(res), count_per_store=dict(per),
             written_to_line=args.line, saved_lists_that_may_fit=fit, **w.meta(), products=res),
        f"count: {len(res)} products ({', '.join(f'{k} {v}' for k, v in per.items()) or 'none'})"
        + (f"; written to line {args.line} as {args.by}" if args.line else "")
        + (f"; SAVED LISTS THAT MAY FIT: {', '.join(fit)} (read `products {' '.join(args.words)}`; a list that fits needs no search)"
           if fit else ""))


def cmd_barcode(args, paths):
    ids = store_ids(args.store) if args.store else lookup_ids(paths)
    w = World(paths, ids)
    want = {p.lstrip("0") for p in args.codes}
    res = [w.with_same(r) for sid in ids if sid in w.brief for r in w.c[sid]["products"].values() if r["barcode"].lstrip("0") in want]
    found = {(r["barcode"].lstrip("0")) for r in res}
    w.done(dict(command="barcode", codes=args.codes, count=len(res), not_found=[p for p in args.codes if p.lstrip("0") not in found],
             **w.meta(), products=res), f"count: {len(res)} products")


def cmd_weighed(args, paths):
    ids = store_ids(args.store)
    w = World(paths, ids)
    res = [w.with_same(r) for sid in ids if sid in w.brief for r in w.c[sid]["products"].values() if r["sold_by_weight"]]
    w.done(dict(command="weighed", count=len(res), price_unit="NIS per kilo", **w.meta(), products=res), f"count: {len(res)} products sold by weight")


def cmd_deals(args, paths):
    ids = store_ids(args.store)
    w = World(paths, ids)
    want = {x.lstrip("0") for x in args.id}
    res = []
    for sid in ids:
        if sid not in w.brief:
            continue
        prods = w.c[sid]["products"]
        rm = CFG["reward_meaning"].get(SID[sid]["chain_key"], {})
        for d in w.c[sid]["deals"].values():
            if d["id"].lstrip("0") not in want:
                continue
            dd = json.loads(json.dumps(d))
            n = 0
            for g in dd["groups"]:
                g["item_count"] = len(g["items"])
                for i in g["items"]:
                    n += 1
                    i["reward_meaning"] = rm.get(i["reward_type"], "unknown")
                    i["quantity_unit"] = "kilos" if i.get("weighted") == "1" else "items"
                    pr = prods.get(i["barcode"])
                    i["shelf_price"] = pr["shelf_price"] if pr else ""
                    i["name_in_store"] = pr["name"] if pr else ""
            dd.update(product_count=n, group_count=len(dd["groups"]))
            res.append(dd)
    per = Counter(SHORT[d["store"]] for d in res)
    w.done(dict(command="deals", ids=args.id, count=len(res), count_per_store=dict(per), **w.meta(), deals=res),
        f"count: {len(res)} deals ({', '.join(f'{k} {v}' for k, v in per.items()) or 'none'})")


def cmd_clubs(args, paths):
    ids = store_ids(args.store) if args.store else lookup_ids(paths)
    w = World(paths, ids)
    res = {}
    for sid, c in [(x, w.c[x]) for x in ids if x in w.brief]:
        cl, names, by_text = Counter(), {}, Counter()
        for d in c["deals"].values():
            for cid, nm in zip(d["club_ids"], d["club_names"]):
                cl[cid] += 1
                if nm:
                    names.setdefault(cid, set()).add(nm)
            for word in d.get("club_text", []):
                by_text[word] += 1
        res[sid] = dict(chain=SID[sid]["chain_key"], count=len(cl),
                        clubs=[dict(club_id=k, club_names=sorted(names.get(k, [])) or [CFG["clubs"].get(SID[sid]["chain_key"], {}).get(k, "")],
                                    deals=v, use=f"--clubs {SID[sid]['chain_key']}:{k}") for k, v in sorted(cl.items())],
                        club_words_in_deal_text={k: v for k, v in by_text.items()})
    n = sum(v["count"] for v in res.values())
    w.done(dict(command="clubs", count=n, **w.meta(), clubs_by_store=res), f"count: {n} club ids across {len(res)} stores")


# ---------------------------------------------------------------- command line
MAIN_HELP = """\
Grocery compare collector. Downloads today's official price and deal files from Israeli
supermarkets, then answers lookups, keeps the working list and adds up. It never ranks,
filters or shortens for you, and never orders, pays or signs in to a user's account.

Run `update` first in each session, then the lookups. `collect.py COMMAND --help` explains
each command and its output.

Units: prices are in shekels (NIS). A product sold by weight has its price per kilo.
"Price per unit" is per kilo (kg), litre (l), item (unit) or metre (m), from the file's
quantity and unit; "unknown" when the file's size cannot be true. Amounts in `basket`:
N (a count), Nkg, Ng, Nl, Nml, Nu (items: bags, rolls, cans) or large.

Stores (id, number, short name): shufersal 11 SH, shufersal_online 413 SO, tivtaam 73 TT,
ampm 578 AM, ramilevy_online 39 RL, carrefour 471 CF (optional: only with --store carrefour).

Exit codes: 0 done; 1 something is open or not OK (a store not OK after update, list check
failures, no prices yet); 2 a wrong command, store id, option or value; 3 products save could
not write the file (the entry is printed: keep it in memory); 4 a host is blocked by this
computer's network settings (the message names the host and every host to allow).

Data folder: downloads, cache, status and working lists go to a temporary folder,
grocery-compare-<user> in the system's temporary directory. --data DIR (or the environment
variable GROCERY_COMPARE_WORK) picks another, for example a folder made by `update --out DIR`.
"""


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", metavar="DIR", help="data folder (default: a temporary folder; see collect.py --help)")
    stores_help = "store id, number or short name (SH SO TT AM RL CF); repeat or list several"
    p = argparse.ArgumentParser(prog="collect.py", description=MAIN_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")
    R = argparse.RawDescriptionHelpFormatter

    s = sub.add_parser("update", parents=[common], formatter_class=R, help="download today's files and print every store's status",
                       description="Download today's files for every store (Carrefour only when named) and print each store's status:\n"
                                   "OK, STALE (newest full file from an earlier day), PARTIAL (prices exist but a change file or the deal\n"
                                   "file failed, change files may be missing, the header mismatches, the product count is more than 10%\n"
                                   "below the expected count, or a field is empty for the whole store), FAILED (no usable price file after\n"
                                   "one retry), or BLOCKED (this computer's network allowlist refused the host: exit 4, the message names\n"
                                   "the host and every host to allow). Each store line has its reasons, 'as of' time (the newest file\n"
                                   "applied, Israel time), files applied, product count, expected count, deal counts and unknown values.\n"
                                   "Each file is downloaded once per data folder. Exit 0 when every store has prices (OK, STALE or\n"
                                   "PARTIAL: read the status), 1 when a store FAILED.")
    s.add_argument("--store", nargs="+", action="extend", metavar="ID", help=stores_help)
    s.add_argument("--out", metavar="DIR", help="write the data folder to DIR (same as --data)")

    sub.add_parser("status", parents=[common], help="the last update's status per store, without downloading",
                   description="The last update's status per store, without downloading.")

    s = sub.add_parser("products", parents=[common], formatter_class=R, help="the saved product lists; `products save` saves a line",
                       description="With no argument: one line per saved list in products.json: id | name | what fits | how well\n"
                                   "checked | number of codes | common size.\n"
                                   "`products WORD ...` only the lists whose id, name, fits or search words share a word, singular or\n"
                                   "plural, Hebrew or English (ביצה, ביצים and eggs all find eggs_L).\n"
                                   "`products save LIST --line LINE` writes the working list's line into LIST (see products save --help).")
    s.add_argument("--find", nargs="+", metavar="WORD", help=argparse.SUPPRESS)
    psub = s.add_subparsers(dest="pcmd", metavar="save")
    ps = psub.add_parser("save", parents=[common], formatter_class=R, help="save a line of the working list as a saved list",
                         description="Write the line's outcomes into list LIST of products.json: accepted and unsure products join\n"
                                     "its items (with the outcome's reason as the doubt), rejected matches join other_matches, and the\n"
                                     "words of the line's --by me searches join its words. A new list needs --name and --fits.\n"
                                     "--drop-gone removes listed codes missing from today's files. When the file cannot be written,\n"
                                     "the entry is printed and the exit code is 3: keep it in memory and tell the user.")
    ps.add_argument("list", metavar="LIST")
    ps.add_argument("--line", required=True)
    ps.add_argument("--name", nargs="+", metavar="TEXT")
    ps.add_argument("--fits", nargs="+", metavar="TEXT")
    ps.add_argument("--drop-gone", action="store_true")
    ps.add_argument("--basket", metavar="NAME", help="working list to read (default: the last one started)")

    s = sub.add_parser("basket", parents=[common], formatter_class=R, help="prices, deals and ways for saved lists; starts the working list",
                       description="""\
basket NAME LINE=LIST:AMOUNT ...   (a bare LIST uses the list id as the line id)

Returns today's shelf price, price per unit and deals for every saved code of each list in every
store, the cheapest ways to reach each amount, and upkeep, and starts the working list NAME.

AMOUNT (omitted: the list's default_amount for a product sold by weight, 1 kg of loose produce, or one pack):
  N      a count: packs; for loose produce N x the weight estimate in products.json (unit_weights_g)
  Nkg Ng a weight; Nl Nml a volume
  Nu     items read from the name (bags, rolls, cans: "25 שקיקים", "4*160"), used only when the count agrees
         with the file's quantity or a word for items states it; otherwise the count is unknown
  large  the largest pack any store sells among the line's fitting products, the same amount in every
         store: in items or in kilos or litres, as the list's "large" field in products.json says

OUTPUT, per line: a header with the amount; then per store "ways": up to three cheapest ways to reach the
amount from counted products, with the calculation (shelf packs, deals as sets, a mix of products);
for a count N, packs of the list's common size, with a cheaper size or the same amount in bigger packs
beside the first way, and "other sizes" apart; whole pieces whose weight is above the amount; the deals
not computed, with the reason ("the text and the fields disagree": read the deal); and "could be cheaper":
the unsure, new and count-unknown products that could cost less than the first way, with how many are
not printed. Then upkeep (new, unlikely new, GONE: a listed code missing from its store). The footer
lists the deals the printed lines name, store notes for deals covering more than 1,500 products, and the
club and coupon deals not usable without --clubs / --coupons. The last line holds the counts.
--full adds the table (one row per code: code | name | size | one cell per store | tags; a cell: shelf
price, /kg when sold by weight, price per kg, l, unit or m, "(N items)", deal refs, U when unsure) and
every new, unlikely new and count-unknown row and every deal. Nothing is dropped without a count and a
command that shows it.""")
    s.add_argument("name", metavar="NAME")
    s.add_argument("lines", nargs="+", metavar="LINE=LIST:AMOUNT")
    s.add_argument("--clubs", nargs="+", action="extend", metavar="CHAIN:ID",
                   help="clubs the user belongs to, with the chain (shufersal:1); the value may also be words a deal's text names. "
                        "Chains: shufersal (SH and SO), tivtaam, ampm, ramilevy, carrefour")
    s.add_argument("--coupons", action="store_true", help="count coupon deals as usable (only coupons the user confirmed)")
    s.add_argument("--skip", nargs="+", action="extend", metavar="ID", help="leave these stores out of the basket and the working list")
    s.add_argument("--store", nargs="+", action="extend", metavar="ID", help="only these stores (default: every store except Carrefour)")
    s.add_argument("--json", action="store_true", help="the full content as JSON, with each cell's full deal ids")
    s.add_argument("--full", action="store_true", help="print the full table, every upkeep row and every deal")

    s = sub.add_parser("search", parents=[common], formatter_class=R, help="every product whose name or description contains a word",
                       description="Every product whose name or description contains ANY of the words, also inside a longer word\n"
                                   "(case, Hebrew quote marks and repeated spaces ignored; no stemming: give the variants yourself).\n"
                                   "--all: every word must appear; --not: none of these may appear. No limit, no ranking.\n"
                                   "Each result carries every deal covering it and same_barcode: the same barcode in other stores.\n"
                                   "With --line LINE --by me|helper the results are also written to the working list.")
    s.add_argument("words", nargs="+", metavar="WORD")
    s.add_argument("--all", action="store_true")
    s.add_argument("--not", dest="not_", nargs="+", action="extend", metavar="WORD")
    s.add_argument("--store", nargs="+", action="extend", metavar="ID", help=stores_help)
    s.add_argument("--line")
    s.add_argument("--by", choices=["me", "helper"])
    s.add_argument("--basket", metavar="NAME")

    s = sub.add_parser("barcode", parents=[common], help="every product with these barcodes",
                       description="Every product with these barcodes (leading zeros ignored), with deals and same_barcode rows.")
    s.add_argument("codes", nargs="+", metavar="CODE")
    s.add_argument("--store", nargs="+", action="extend", metavar="ID", help=stores_help)

    s = sub.add_parser("weighed", parents=[common], help="every product sold by weight in a store",
                       description="Every product sold by weight in the store; prices are NIS per kilo.")
    s.add_argument("--store", nargs="+", action="extend", metavar="ID", required=True, help=stores_help)

    s = sub.add_parser("deals", parents=[common], help="a deal whole: all groups, all item rows",
                       description="deals --id DEAL_ID --store ID: the deal whole (all groups, all item rows), each row with its\n"
                                   "reward meaning, its quantity unit (kilos for products sold by weight) and the shelf price in that store.\n"
                                   "Several --store values are allowed.", formatter_class=R)
    s.add_argument("--id", nargs="+", action="extend", metavar="DEAL_ID", required=True)
    s.add_argument("--store", nargs="+", action="extend", metavar="ID", required=True, help=stores_help)

    s = sub.add_parser("clubs", parents=[common], help="every club id and name in today's deal files, per store",
                       description="Every club id and club name in today's deal files, per store, with how many deals each has,\n"
                                   "the --clubs value to use, and the club words found in deal texts (deals that name a club, card\n"
                                   "or tier in their text are club deals whatever their club field says).", formatter_class=R)
    s.add_argument("--store", nargs="+", action="extend", metavar="ID", help=stores_help)

    s = sub.add_parser("list", parents=[common], formatter_class=R, help="the working list: start, add, show, mark, choose, check, total",
                       description="The working list records and checks; it never decides. One list per basket, in the data folder.\n"
                                   "List commands act on the last list started; --basket NAME picks another.\n"
                                   "  list start NAME LINE=TEXT ...     a list for lines with no saved list (basket starts one too)\n"
                                   "  list add LINE=TEXT ...            add lines to the current list\n"
                                   "  list show LINE [--open] [--store ID]\n"
                                   "  list mark LINE accept|reject|unsure (CODE[@STORE] ... | --match WORD | --rest) [--reason TEXT] [--show]\n"
                                   "  list choose LINE STORE (CODE --qty N [--deal ID --cost X] | --missing [--offer CODE]) | --file FILE\n"
                                   "  list check                        exit 0 only when nothing is open\n"
                                   "  list total                        totals; refused while list check fails")
    lsub = s.add_subparsers(dest="lcmd", metavar="SUBCOMMAND", required=True)
    l1 = lsub.add_parser("start", parents=[common], help="start a list", description="Start a working list NAME with lines such as cottage='cottage 5%%'. Stores are those with prices in the last update, minus --skip.")
    l1.add_argument("name", metavar="NAME")
    l1.add_argument("lines", nargs="+", metavar="LINE=TEXT")
    l1.add_argument("--skip", nargs="+", action="extend", metavar="ID")
    l2 = lsub.add_parser("add", parents=[common], help="add lines", description="Add lines (a product with no saved list) to the current list.")
    l2.add_argument("lines", nargs="+", metavar="LINE=TEXT")
    l2.add_argument("--basket", metavar="NAME")
    l3 = lsub.add_parser("show", parents=[common], help="show a line's products", formatter_class=R,
                         description="A JSON header, then one row per product: OUTCOME (reason) [SHOW] | store code name | size |\n"
                                     "shelf price (NIS, /kg when sold by weight) and price per unit | deal ids | who found it.\n"
                                     "The helper's rows stay hidden until a --by me search exists for the line.")
    l3.add_argument("line", metavar="LINE")
    l3.add_argument("--open", action="store_true", help="only products without an outcome")
    l3.add_argument("--store", nargs="+", action="extend", metavar="ID")
    l3.add_argument("--basket", metavar="NAME")
    l4 = lsub.add_parser("mark", parents=[common], help="record an outcome for products", formatter_class=R,
                         description="Record an outcome for many products at once. CODE@STORE limits a code to one store.\n"
                                     "--match: every product of the line whose name or description contains the word;\n"
                                     "--rest: every product still without an outcome. reject needs --reason.\n"
                                     "--show marks an unsure product to be shown to the user. accept also overrides an\n"
                                     "unsure-by-tags product, when the user asked for it or their memory allows it.")
    l4.add_argument("line", metavar="LINE")
    l4.add_argument("outcome", choices=["accept", "reject", "unsure"])
    l4.add_argument("codes", nargs="*", metavar="CODE[@STORE]")
    l4.add_argument("--match", nargs="+", action="extend", metavar="WORD")
    l4.add_argument("--rest", action="store_true")
    l4.add_argument("--reason", nargs="+", metavar="TEXT")
    l4.add_argument("--show", action="store_true")
    l4.add_argument("--basket", metavar="NAME")
    l5 = lsub.add_parser("choose", parents=[common], help="record a store's product for a line", formatter_class=R,
                         description="Record the store's product for the line.\n"
                                     "  --qty N   kilos for a product sold by weight, whole packs otherwise (1.5 packs is refused)\n"
                                     "  no deal   cost = shelf price x quantity\n"
                                     "  --deal ID --cost X   the deal must be attached to that product; X is your counted cost in NIS\n"
                                     "  --add     add the product to the line's choice in that store: a mix of products (the ways' MIX)\n"
                                     "  --missing [--offer CODE]   the store misses the line; the offer is shown, never counted\n"
                                     "  --file FILE   many choices, one JSON object per line:\n"
                                     '    {"line": "cottage", "store": "SH", "code": "729...", "qty": 2, "deal": "123", "cost": 10}\n'
                                     '    {"line": "cottage", "store": "SH", "code": "729...", "qty": 1, "add": true}\n'
                                     '    {"line": "salmon", "store": "AM", "missing": true, "offer": "729..."}')
    l5.add_argument("line", nargs="?", metavar="LINE")
    l5.add_argument("store_pos", nargs="?", metavar="STORE")
    l5.add_argument("code", nargs="?", metavar="CODE")
    l5.add_argument("--qty", type=float)
    l5.add_argument("--deal")
    l5.add_argument("--cost", type=float)
    l5.add_argument("--add", action="store_true", help="add this product to the line's choice in the store (a mix) instead of replacing it")
    l5.add_argument("--missing", action="store_true")
    l5.add_argument("--offer", metavar="CODE")
    l5.add_argument("--file", metavar="FILE")
    l5.add_argument("--basket", metavar="NAME")
    l6 = lsub.add_parser("check", parents=[common], formatter_class=R, help="exit 0 only when nothing is open",
                         description="Exit 0 only when every product has an outcome, every line has a choice or --missing in every\n"
                                     "store of the basket, every choice is accepted (an unsure choice fails until you accept it), every\n"
                                     "deal used is attached, and every unsure product that costs less than the store's choice for the\n"
                                     "same amount is marked --show. Otherwise lists each failure and exits 1.")
    l6.add_argument("--basket", metavar="NAME")
    l7 = lsub.add_parser("total", parents=[common], formatter_class=R, help="totals per store; refused while check fails",
                         description="Per store (NIS): the sum of the recorded choices, delivery from stores.json, the total, the missing\n"
                                     "lines, offers not counted, status, reasons, 'as of' time and whether the basket is below a known\n"
                                     "minimum order. common_items: per store, the sum over only the lines no store misses.\n"
                                     "without_delivery: the cheapest choice per line among stores with no delivery fee (a tie goes to a\n"
                                     "store already in the walk), its total, each local store alone, and a ready 'Walking:' line.\n"
                                     "Skipped and failed stores are left out and named once. Refused while list check fails.")
    l7.add_argument("--basket", metavar="NAME")
    return p


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    p = build_parser()
    if not argv:
        p.print_help()
        sys.exit(2)
    if len(argv) > 1 and argv[0] == "products" and argv[1] != "save" and not argv[1].startswith("-"):
        words = [x for x in argv[1:] if not x.startswith("-")]
        argv = ["products"] + [x for x in argv[1:] if x.startswith("-")] + ["--find"] + words
    args = p.parse_args(argv)
    if not args.cmd:
        p.print_help()
        sys.exit(2)
    paths = Paths(args)
    {"update": cmd_update, "status": cmd_status, "products": cmd_products, "basket": cmd_basket, "search": cmd_search,
     "barcode": cmd_barcode, "weighed": cmd_weighed, "deals": cmd_deals, "clubs": cmd_clubs, "list": cmd_list}[args.cmd](args, paths)


if __name__ == "__main__":
    main()
