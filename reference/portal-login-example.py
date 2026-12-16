import urllib.request, urllib.parse, http.cookiejar, re, json, gzip, io, zipfile
B = "https://url.publishedprices.co.il"
def token(html):
    tag = re.search(r'<meta[^>]*csrftoken[^>]*>', html).group(0)
    return re.search(r'content="([^"]+)"', tag).group(1)
def run(user, store):
    jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    o = urllib.request.build_opener(jar)
    def get(path, data=None):
        body = urllib.parse.urlencode(data).encode() if data else None
        return o.open(B + path, body, timeout=60)
    t = token(get("/login").read().decode())
    r = get("/login/user", {"username": user, "password": "", "r": "", "csrftoken": t})
    page = r.read().decode()
    if "/login" in r.geturl():
        return print(user, "not signed in")
    d = {"sEcho": 1, "iDisplayStart": 0, "iDisplayLength": 1000,
         "sSearch": "PriceFull", "cd": "/", "csrftoken": token(page)}
    rows = json.loads(get("/file/json/dir", d).read())["aaData"]
    names = [x.get("fname") or x.get("name") for x in rows]
    names = [n for n in names if re.match(r"pricefull\d+-%s-20\d+" % store, n, re.I)]
    name = max(names, key=lambda n: n.split("-" + store[-3:] + "-")[1])
    raw = get("/file/d/" + name).read()
    if raw[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(raw))
        data = z.read(z.namelist()[0])
    else:
        data = gzip.decompress(raw)
    data = data.replace(b"\x00", b"")
    print(user, name, len(re.findall(rb"<Item>", data, re.I)), "items")
for user, store in [("TivTaam", "000-073"), ("doralon", "001-578"), ("RamiLevi", "039")]:
    try:
        run(user, store)
    except Exception as e:
        print(user, "failed:", repr(e))
