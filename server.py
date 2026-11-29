import json, os, mimetypes, threading, time, base64, uuid, urllib.request, urllib.error, copy
import hashlib, hmac, secrets, re
from html import escape as html_escape
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse
BASE=os.path.dirname(os.path.abspath(__file__)); PUBLIC=os.path.join(BASE,"public")
# Render's filesystem is ephemeral. Production uses Postgres for shared state
# and uploaded media; DATA_DIR is only the local-development fallback.
DATA_DIR=os.path.abspath(os.environ.get("DATA_DIR", BASE)); os.makedirs(DATA_DIR, exist_ok=True)
DATA_FILE=os.path.join(DATA_DIR,"data.json"); DATABASE_URL=os.environ.get("DATABASE_URL","").strip(); LOCK=threading.RLock(); PRESENCE={}; _MEM=None; _DB_READY=False; _DB_LOCK=threading.Lock()
def _db_connect():
    if not DATABASE_URL: return None
    try:
        import psycopg
    except ImportError as e:
        raise RuntimeError("DATABASE_URL is configured but the psycopg database driver is missing.") from e
    return psycopg.connect(DATABASE_URL)
def _db_init():
    global _DB_READY
    if not DATABASE_URL or _DB_READY: return
    with _DB_LOCK:
        if _DB_READY: return
        with _db_connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS km_state (id SMALLINT PRIMARY KEY CHECK (id=1), payload JSONB NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS km_media (name TEXT PRIMARY KEY, mime TEXT NOT NULL, blob BYTEA NOT NULL, owner_id TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())")
        _DB_READY=True
def _db_media_get(name):
    _db_init()
    with _db_connect() as conn:
        row=conn.execute("SELECT mime, blob FROM km_media WHERE name=%s",(name,)).fetchone()
    if not row: return None
    return row[0], bytes(row[1])
def _db_media_put(name,mime,blob,owner_id):
    _db_init()
    with _db_connect() as conn:
        conn.execute("INSERT INTO km_media (name,mime,blob,owner_id) VALUES (%s,%s,%s,%s)",(name,mime,blob,str(owner_id or "")))
def _normalize(d):
    if not isinstance(d,dict): d={}
    for k,v in [("products",[]),("settings",{}),("ads",{}),("banners",[]),("categories",[]),("locations",[]),("chats",[]),("users",[]),("payments",[]),("broadcasts",[]),("reviews",[]),("pendingPayments",[]),("boostRequests",[]),("supportMessages",[]),("authSessions",[]),("notificationReads",{}),("notificationDeletes",{})]: d.setdefault(k,v)
    # Keep support form submissions and chat style support requests in one canonical queue.
    if isinstance(d.get("support"), list):
        seen={str(x.get("id")) for x in (d.get("supportMessages") or []) if isinstance(x,dict)}
        d["supportMessages"].extend(x for x in d["support"] if isinstance(x,dict) and str(x.get("id")) not in seen)
    if isinstance(d.get("boosts"), list):
        seen={str(x.get("id")) for x in (d.get("boostRequests") or []) if isinstance(x,dict)}
        d["boostRequests"].extend(x for x in d["boosts"] if isinstance(x,dict) and str(x.get("id")) not in seen)
    # Older builds created Support as a normal chat. Migrate it into the support queue.
    # Keep support conversations in chats so the customer and owner can continue
    # replying there. Mirror them into the Support Messages queue for owner triage.
    keep_chats=[]
    existing={str(x.get("id")) for x in (d.get("supportMessages") or []) if isinstance(x,dict)}
    for chat in (d.get("chats") or []):
        if not isinstance(chat,dict) or str(chat.get("productId") or "")!="support":
            keep_chats.append(chat); continue
        keep_chats.append(chat)
        sid="support-chat-"+str(chat.get("id") or "")
        msgs=chat.get("messages") or []
        customer_msgs=[m for m in msgs if str(m.get("fromRole") or "")!="owner" and str(m.get("fromId") or "") not in ("owner",str(chat.get("sellerId") or "owner"))]
        first=customer_msgs[-1] if customer_msgs else {}
        replies=[m for m in msgs if str(m.get("fromRole") or "") == "owner" or str(m.get("fromId") or "") in ("owner",str(chat.get("sellerId") or "owner"))]
        record=next((x for x in (d.get("supportMessages") or []) if isinstance(x,dict) and (str(x.get("id"))==sid or str(x.get("chatId") or "")==str(chat.get("id") or ""))),None)
        if record is None:
            record={"id":sid,"userId":str(chat.get("buyerId") or ""),"countryCode":_country_code(chat.get("countryCode") or "UG"),"name":chat.get("buyerName") or "Marketplace user","phone":"","topic":"Support chat","message":str(first.get("text") or "Support request"),"reply":str(replies[-1].get("text") or "") if replies else "","status":"Resolved" if replies else "Open","date":chat.get("updatedAt") or _now_iso()}
            d["supportMessages"].append(record); existing.add(sid)
        record["chatId"]=str(chat.get("id") or "")
        record["messages"]=copy.deepcopy(msgs)
        if first: record["message"]=str(first.get("text") or "")[:4000]
        if replies: record["reply"]=str(replies[-1].get("text") or "")[:4000]
    d["chats"]=keep_chats
    return d

from datetime import datetime, timezone
def _provider_settings(settings):
    settings=dict(settings or {}); api=settings.get("apiKeys") or {}
    if isinstance(api,dict):
        for key in ("mtnSubscriptionKey","mtnApiUser","mtnApiKey","airtelClientId","airtelClientSecret","bankApiKey","bankApiUrl","bankStatusUrl","bankHealthUrl"):
            if api.get(key) and not settings.get(key): settings[key]=api[key]
    return settings
def _now_iso():
    return datetime.now(timezone.utc).isoformat()
COUNTRIES = {
    "UG": {"name":"Uganda", "currency":"UGX", "dial":"+256", "locations":["Kampala","Wakiso","Entebbe","Mukono","Jinja","Mbarara","Gulu","Mbale","Fort Portal","Masaka","Lira","Hoima","Arua","Kabale","Soroti","Iganga","Tororo","Kasese","Bushenyi","Other"]},
    "KE": {"name":"Kenya", "currency":"KES", "dial":"+254", "locations":["Nairobi","Mombasa","Kisumu","Nakuru","Uasin Gishu","Eldoret","Kiambu","Thika","Nyeri","Meru","Machakos","Kakamega","Garissa","Kilifi","Malindi","Naivasha","Kitale","Kajiado","Laikipia","Embu","Nanyuki","Bungoma","Busia","Narok","Kericho","Bomet","Migori","Homa Bay","Siaya","Vihiga","Murang'a","Kirinyaga","Makueni","Kitui","Taita-Taveta","Kwale","Lamu","Tana River","Mandera","Wajir","Marsabit","Isiolo","Samburu","Trans Nzoia","Nandi","Elgeyo-Marakwet","West Pokot","Turkana","Other"]},
    "TZ": {"name":"Tanzania", "currency":"TZS", "dial":"+255", "locations":["Dar es Salaam","Dodoma","Arusha","Mwanza","Zanzibar City","Mbeya","Morogoro","Tanga","Kigoma","Moshi","Iringa","Tabora","Songea","Shinyanga","Geita","Musoma","Bukoba","Lindi","Mtwara","Njombe","Sumbawanga","Kahama","Singida","Babati","Manyara","Kibaha","Bagamoyo","Pemba","Kilimanjaro","Ruvuma","Katavi","Other"]},
}
# Districts/cities and commonly used towns for location pickers. The Uganda
# district/city set follows UBOS's 2024 census administrative list; Tanzania
# includes all 31 regions plus major cities/towns for marketplace delivery.
COUNTRIES["UG"]["locations"] = list(dict.fromkeys(COUNTRIES["UG"]["locations"] + [
    "Abim","Adjumani","Agago","Alebtong","Amolatar","Amudat","Amuria","Amuru","Apac","Arua City",
    "Budaka","Bududa","Bugiri","Bugweri","Buhweju","Buikwe","Bukedea","Bukomansimbi","Bukwo","Bulambuli",
    "Buliisa","Bundibugyo","Bunyangabu","Bushenyi","Busia","Butaleja","Butambala","Buvuma","Buyende",
    "Dokolo","Gomba","Gulu City","Hoima City","Ibanda","Iganga","Isingiro","Jinja City","Kaabong","Kabale",
    "Kabarole","Kaberamaido","Kagadi","Kakumiro","Kalaki","Kalangala","Kaliro","Kalungu","Kamuli","Kamwenge",
    "Kanungu","Kapchorwa","Kasanda","Kasese","Katakwi","Kayunga","Kibaale","Kiboga","Kibuku","Kiruhura",
    "Kiryandongo","Kisoro","Kitagwenda","Kitgum","Koboko","Kole","Kotido","Kumi","Kween","Kyankwanzi",
    "Kyegegwa","Kyenjojo","Kyotera","Lamwo","Lira City","Luuka","Luwero","Lwengo","Lyantonde","Madi-Okollo",
    "Manafwa","Maracha","Masaka City","Masindi","Mayuge","Mbale City","Mbarara City","Mitooma","Mityana",
    "Moroto","Moyo","Mpigi","Mubende","Mukono","Nabilatuk","Nakapiripirit","Nakaseke","Nakasongola",
    "Namayingo","Namisindwa","Namutumba","Napak","Nebbi","Ngora","Ntoroko","Ntungamo","Nwoya","Obongi",
    "Omoro","Otuke","Oyam","Pader","Pakwach","Pallisa","Rakai","Rubanda","Rubirizi","Rukiga","Rukungiri",
    "Serere","Sheema","Sironko","Soroti City","Terego","Tororo","Wakiso","Yumbe","Zombo","Fort Portal City"
]))
COUNTRIES["TZ"]["locations"] = list(dict.fromkeys(COUNTRIES["TZ"]["locations"] + [
    "Pwani","Simiyu","Songwe","Kaskazini Unguja","Kusini Unguja","Mjini Magharibi","Kaskazini Pemba","Kusini Pemba",
    "Babati","Bariadi","Biharamulo","Bunda","Chake Chake","Chalinze","Ifakara","Kahama","Kasulu","Kibaha",
    "Kibiti","Kigoma-Ujiji","Korogwe","Lushoto","Mafinga","Masasi","Moshi","Mpanda","Musoma","Mwanza City",
    "Njombe Town","Shinyanga City","Songea","Tunduma","Vwawa","Wete","Zanzibar City","Mtwara-Mikindani"
]))
COUNTRIES["TZ"]["locations"] = [x for x in COUNTRIES["TZ"]["locations"] if x != "Pemba"]
def _country_code(value):
    v=str(value or "UG").strip().upper()
    if v in COUNTRIES: return v
    for code, meta in COUNTRIES.items():
        if v == meta["name"].upper(): return code
    return "UG"
def _market_locations(data, country):
    code=_country_code(country); defaults=list(COUNTRIES[code]["locations"])
    custom=((data.get("countryLists") or {}).get(code) or {}).get("locations")
    if custom is None and code=="UG": custom=data.get("locations")
    custom=list(custom or [])
    if code in ("UG","TZ"):
        kenya_names={str(x).strip().casefold() for x in COUNTRIES["KE"]["locations"]}
        local_names={str(x).strip().casefold() for x in defaults}
        clean=[x for x in custom if str(x).strip().casefold() not in kenya_names or str(x).strip().casefold() in local_names]
        if len(clean)!=len(custom): return list(dict.fromkeys(defaults+clean))
        return list(dict.fromkeys(custom or defaults))
    return list(dict.fromkeys(custom or defaults))
def _country_from_request(handler):
    return _country_code(handler.headers.get("X-KM-Country") or "UG")
def _country_currency(code): return COUNTRIES[_country_code(code)]["currency"]
def _market_settings(data, country):
    code=_country_code(country)
    out=copy.deepcopy((data.get("settings") or {}) if code=="UG" else {})
    out.update(copy.deepcopy((data.get("countrySettings") or {}).get(code) or {}))
    out.setdefault("countryCode",code); out["currency"]=COUNTRIES[code]["currency"]
    if code!="UG":
        # Mobile money is Uganda-only; never inherit Uganda bank/payment details.
        out["networks"]={"bank":True}
        out.setdefault("bankSettings",{"bankName":"","accountName":"","accountNumber":"","branch":""})
    fee_currency="UGX" if code=="UG" else "USD"
    if not out.get("feeCurrency"):
        out["feeCurrency"]=fee_currency
        # Previous East Africa builds expressed non-Ugandan listing and boost
        # amounts in local currency. Reset only those unlabelled legacy values
        # so they are never accidentally treated as dollars.
        if code!="UG":
            out["feeTiers"]=[{"max":mx,"fee":fee} for mx,fee in _country_default_fees(code)]
            out["boost"]={"weekAmount":2,"monthAmount":5,"yearAmount":20,"weekDays":7,"monthDays":30,"yearDays":365,"enabled":True,"feeMode":"manual","currency":"USD"}
    out["feeCurrency"]=fee_currency
    if not isinstance(out.get("feeTiers"),list) or not out.get("feeTiers"):
        out["feeTiers"]=[{"max":mx,"fee":fee} for mx,fee in _country_default_fees(code)]
    boost=(out.get("boostConfig") if isinstance(out.get("boostConfig"),dict) else out.get("boost"))
    boost=dict(boost or {}); boost["currency"]=fee_currency
    # Automatic boost collection is not connected to a provider endpoint yet.
    # Keep the UI and stored setting honest until that workflow is implemented.
    boost["feeMode"]="manual"
    out["boost"]=boost; out["boostConfig"]=copy.deepcopy(boost)
    return out
def _country_default_fees(code):
    return {"UG":[(20000,2000),(50000,3000),(100000,5000),(200000,8000),(500000,12000),(1000000,20000),(3000000,30000),(None,50000)],
            "KE":[(2000,1),(5000,2),(10000,3),(20000,5),(50000,10),(100000,20),(300000,35),(None,50)],
            "TZ":[(50000,1),(100000,2),(250000,3),(500000,5),(1000000,10),(3000000,20),(10000000,35),(None,50)]}[_country_code(code)]
def _normalize_country_phone(raw, code):
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    prefix = {"UG":"256", "KE":"254", "TZ":"255"}[_country_code(code)]
    if digits.startswith(prefix) and len(digits) >= 11: return digits
    if digits.startswith("0"): return prefix + digits[1:]
    if len(digits) == 9: return prefix + digits
    return digits
def _key(item):
    if not isinstance(item, dict): return None
    return item.get("id") or item.get("name") or item.get("title") or item.get("productId")
def _pick(a, b):
    # winner between stored (a) and incoming (b) for the same id
    if not isinstance(a, dict): return b
    if not isinstance(b, dict): return a
    rank = {"live": 3, "sold": 3, "pending_verification": 2, "hidden": 2, "draft": 1, "rejected": 0,
            "Approved": 4, "approved": 4, "Pending": 1, "pending": 1, "Rejected": -1, "rejected": -1}
    ra = rank.get(a.get("status"), 0); rb = rank.get(b.get("status"), 0)
    if rb > ra: return b
    if ra > rb: return a
    ua = a.get("updatedAt") or a.get("submittedAt") or ""
    ub = b.get("updatedAt") or b.get("submittedAt") or ""
    if ua and ub:
        # Compare as real times, not as strings ("500" > "1000" as text)
        def _ts(v):
            try:
                if isinstance(v, (int, float)): return float(v)
                if isinstance(v, str):
                    try: return float(v)
                    except Exception: pass
                    try:
                        from datetime import datetime
                        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp() * 1000
                    except Exception: return 0
            except Exception: return 0
            return 0
        return b if _ts(ub) > _ts(ua) else a
    if ub and not ua: return b
    if ua and not ub: return a
    return b
def _merge_list(stored, incoming, deleted):
    out = {}
    order = []
    for it in (stored or []):
        k = _key(it)
        if k is None or k in deleted: continue
        out[k] = it; order.append(k)
    for it in (incoming or []):
        k = _key(it)
        if k is None or k in deleted: continue
        if k in out:
            merged = _pick(out[k], it)
            if isinstance(out[k], dict) and isinstance(it, dict) and isinstance(out[k].get("messages"), list) and isinstance(it.get("messages"), list):
                mm = _merge_list(out[k]["messages"], it["messages"], set())
                merged = dict(merged); merged["messages"] = mm
            out[k] = merged
        else:
            out[k] = it; order.append(k)
    return [out[k] for k in order]
def _merge_shop(cur, data, deleted):
    # Deletes are PERMANENT: tombstones live on the server, not in one browser
    try:
        deleted = set(deleted or []) | set(cur.get("_deletedIds") or [])
    except Exception:
        deleted = set(deleted or [])
    merged = dict(cur)
    list_fields = ["products", "chats", "notifications", "submissions", "payments", "users", "broadcasts", "reviews", "banners", "categories", "locations", "pendingPayments", "boosts", "boostRequests", "support", "supportMessages"]
    for f in list_fields:
        if isinstance(data.get(f), list):
            merged[f] = _merge_list(cur.get(f) or [], data[f], deleted)
    # Preserve server-only password hashes when the browser posts its public profiles.
    try:
        old_users={str(u.get("id")):u for u in (cur.get("users") or []) if isinstance(u,dict)}
        for u in (merged.get("users") or []):
            old=old_users.get(str(u.get("id")))
            if old:
                for key in ("passwordHash","passwordSalt","passwordIterations"):
                    if old.get(key): u[key]=old[key]
                if old.get("password") and not u.get("passwordHash"):
                    u["password"]=old["password"]
                # Browser submitted role flags are never authoritative.
                u["role"]="owner" if old.get("role")=="owner" else "user"
                for key in ("id","phone","blocked","accountType","createdAt"):
                    if key in old: u[key]=old[key]
                u.pop("isOwner",None)
            else:
                u["role"]="user"; u.pop("isOwner",None)
    except Exception: pass
    for f in ["settings", "ads", "saved"]:
        if isinstance(data.get(f), dict):
            base = dict(cur.get(f) or {}); base.update(data[f]); merged[f] = base
    # Keep integration secrets on the server when the public settings snapshot omits them.
    try:
        _oldst=cur.get("settings") or {}; _newst=merged.get("settings") or {}; _secretkeys=("onesignalRestKey","mtnSubscriptionKey","mtnApiUser","mtnApiKey","airtelClientId","airtelClientSecret","bankApiKey","bankApiUrl","bankStatusUrl","bankHealthUrl")
        for _key in _secretkeys:
            if _oldst.get(_key) and not _newst.get(_key):
                merged["settings"] = dict(merged.get("settings") or {}); merged["settings"][_key]=_oldst[_key]
        _old_api=_oldst.get("apiKeys") or {}; _new_api=dict(_newst.get("apiKeys") or {})
        if isinstance(_old_api,dict):
            for _key in _secretkeys:
                if _old_api.get(_key) and not _new_api.get(_key): _new_api[_key]=_old_api[_key]
        if _new_api: merged["settings"]=dict(merged.get("settings") or {}); merged["settings"]["apiKeys"]=_new_api
        for _key in _secretkeys:
            if _new_api.get(_key): merged["settings"][_key]=_new_api[_key]
    except Exception: pass
    for k, v in data.items():
        if k in list_fields or k in ("settings", "ads", "saved", "deletedIds", "allowEmpty"):
            continue
        merged[k] = v
    try:
        merged["_deletedIds"] = sorted(deleted)[-1000:]
    except Exception:
        pass
    return merged
def _enrich(d):
    # Add owner approval notifications for pending listings. A payment reference or proof
    # supplied by a browser is never sufficient to publish a paid listing.
    changed = False
    try:
        settings = d.get("settings") or {}
        products = d.get("products") or []
        notifs = d.get("notifications") or []
        for sb in (d.get("submissions") or []):
            try:
                _pid = str(sb.get("productId") or "")
                if not _pid: continue
                if str(sb.get("status") or "").lower() in ("approved", "rejected"): continue
                _has = any(n.get("productId") == _pid and (n.get("type") in ("approval", "submission") or "approve" in str(n.get("title") or "").lower()) for n in notifs)
                if not _has:
                    _pn = ""
                    for _pp in products:
                        if str(_pp.get("id")) == _pid: _pn = str(_pp.get("name") or ""); break
                    _pn = _pn or str(sb.get("productTitle") or sb.get("title") or "Product")
                    notifs.append({"id": "syn-approval-" + _pid, "userId": "owner", "forOwner": True, "countryCode":_country_code(next((x.get("countryCode") for x in products if str(x.get("id"))==_pid),"UG")), "type": "approval", "productId": _pid, "title": "New product to approve: " + _pn, "message": str(sb.get("sellerName") or "A seller") + " uploaded " + _pn + " - open Owner Panel > Approvals.", "read": False, "createdAt": _now_iso()})
                    changed = True
            except Exception: pass
        pending_ids = set()
        for p in products:
            if p.get("status") == "pending_verification":
                pending_ids.add(p.get("id"))
                nid = "syn-approval-" + str(p.get("id"))
                has = any(n.get("productId") == p.get("id") and (n.get("type") in ("approval", "submission") or "approve" in str(n.get("title") or "").lower()) for n in notifs)
                if not has:
                    notifs.append({"id": nid, "userId": "owner", "forOwner": True, "countryCode":_country_code(p.get("countryCode") or "UG"), "type": "approval", "productId": p.get("id"), "title": "New product to approve: " + str(p.get("name") or "Product"), "message": str(p.get("sellerName") or "A seller") + " in " + str(p.get("location") or "Uganda") + " uploaded " + str(p.get("name") or "a product") + " - open Owner Panel > Approvals.", "read": False, "createdAt": _now_iso()})
                    changed = True
        # drop synthetic approvals whose product is no longer pending
        _sub_ids = set(str(sb.get("productId") or "") for sb in (d.get("submissions") or []) if str(sb.get("status") or "").lower() not in ("approved", "rejected"))
        new_notifs = [n for n in notifs if not (str(n.get("id") or "").startswith("syn-approval-") and n.get("productId") not in pending_ids and str(n.get("productId") or "") not in _sub_ids)]
        if len(new_notifs) != len(notifs):
            notifs = new_notifs; changed = True
        d["notifications"] = notifs
    except Exception:
        pass
    d["notifications"] = notifs
    d["products"] = products
    return changed

# ---------- v10.3 AUTOMATIC PAYMENTS: MTN MoMo + Airtel, real API ----------
def _norm_phone(raw):
    s = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if s.startswith("256") and len(s) == 12: return s
    if s.startswith("0") and len(s) == 10: return "256" + s[1:]
    if len(s) == 9: return "256" + s
    return s
def _http(method, url, headers=None, body=None, timeout=25):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=(json.dumps(body).encode() if body is not None else None))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            txt = r.read().decode()
            try: return r.status, json.loads(txt or "{}")
            except Exception: return r.status, {"raw": txt}
    except urllib.error.HTTPError as e:
        txt = e.read().decode()
        try: return e.code, json.loads(txt or "{}")
        except Exception: return e.code, {"raw": txt}
    except Exception as e:
        return 0, {"error": str(e)[:300]}
def _mtn_base(settings):
    return "https://proxy.momoapi.mtn.com" if (settings.get("mtnEnvironment") or "").strip().lower() in ("live", "production", "mtnuganda") else "https://sandbox.momodeveloper.mtn.com"
def _mtn_token(settings):
    settings=_provider_settings(settings)
    base = _mtn_base(settings); sub = settings.get("mtnSubscriptionKey") or ""; user = settings.get("mtnApiUser") or ""; key = settings.get("mtnApiKey") or ""
    if not (sub and user and key): return None, "MTN API keys not added. Owner: Owner Panel > Automatic Payment API."
    cred = base64.b64encode((user + ":" + key).encode()).decode()
    st, js = _http("POST", base + "/collection/token/", {"Authorization": "Basic " + cred, "Ocp-Apim-Subscription-Key": sub, "Content-Type": "application/json"}, {})
    tok = js.get("access_token")
    if not tok: return None, "MTN token failed: " + str(js)[:200]
    return tok, None
def _mtn_pay(settings, phone, amount, product_id):
    settings=_provider_settings(settings)
    tok, err = _mtn_token(settings)
    if err: return None, err
    base = _mtn_base(settings); ref = str(uuid.uuid4())
    st, js = _http("POST", base + "/collection/v1_0/requesttopay",
        {"Authorization": "Bearer " + tok, "X-Reference-Id": ref, "X-Target-Environment": (settings.get("mtnEnvironment") or "sandbox"),
         "Ocp-Apim-Subscription-Key": settings.get("mtnSubscriptionKey") or "", "Content-Type": "application/json"},
        {"amount": str(amount), "currency": "UGX", "externalId": str(product_id or ref),
         "payer": {"partyIdType": "MSISDN", "partyId": phone},
         "payerMessage": "Kampala Mart listing fee", "payeeNote": "Kampala Mart"})
    if st in (200, 201, 202): return ref, None
    return None, "MTN request failed (" + str(st) + "): " + str(js)[:200]
def _mtn_check(settings, ref):
    settings=_provider_settings(settings)
    tok, err = _mtn_token(settings)
    if err: return "PENDING", err
    base = _mtn_base(settings)
    st, js = _http("GET", base + "/collection/v1_0/requesttopay/" + ref,
        {"Authorization": "Bearer " + tok, "X-Target-Environment": (settings.get("mtnEnvironment") or "sandbox"),
         "Ocp-Apim-Subscription-Key": settings.get("mtnSubscriptionKey") or ""})
    return str(js.get("status") or "PENDING").upper(), None
def _airtel_token(settings):
    settings=_provider_settings(settings)
    cid = settings.get("airtelClientId") or ""; sec = settings.get("airtelClientSecret") or ""
    if not (cid and sec): return None, "Airtel API keys not added. Owner: Owner Panel > Automatic Payment API."
    st, js = _http("POST", "https://openapi.airtel.africa/auth/oauth2/token",
        {"Content-Type": "application/json", "Accept": "*/*"},
        {"client_id": cid, "client_secret": sec, "grant_type": "client_credentials"})
    tok = (js.get("access_token") or (js.get("data") or {}).get("access_token"))
    if not tok: return None, "Airtel token failed: " + str(js)[:200]
    return tok, None
def _airtel_pay(settings, phone, amount, product_id):
    settings=_provider_settings(settings)
    tok, err = _airtel_token(settings)
    if err: return None, err
    ref = "KM-" + str(uuid.uuid4())[:8]
    st, js = _http("POST", "https://openapi.airtel.africa/standard/v1/payments",
        {"Authorization": "Bearer " + tok, "X-Country": "UG", "X-Currency": "UGX", "Content-Type": "application/json"},
        {"reference": {"id": ref}, "subscriber": {"country": "UG", "currency": "UGX", "msisdn": phone},
         "transaction": {"amount": str(amount), "country": "UG", "currency": "UGX", "id": ref}})
    if st in (200, 201, 202): return ref, None
    return None, "Airtel request failed (" + str(st) + "): " + str(js)[:200]
def _airtel_check(settings, ref):
    settings=_provider_settings(settings)
    tok, err = _airtel_token(settings)
    if err: return "PENDING", err
    st, js = _http("GET", "https://openapi.airtel.africa/standard/v1/payments/" + ref,
        {"Authorization": "Bearer " + tok, "X-Country": "UG", "X-Currency": "UGX"})
    s = str((((js.get("data") or {}).get("transaction") or {}).get("status")) or "TIP").upper()
    return {"TS": "SUCCESSFUL", "TF": "FAILED", "TIP": "PENDING"}.get(s, "PENDING"), None

def _bank_pay(settings, phone, amount, product_id):
    settings=_provider_settings(settings)
    url = (settings.get("bankApiUrl") or "").strip(); key = settings.get("bankApiKey") or ""
    if not url: return None, "BANK_MANUAL"
    ref = "KM-" + str(uuid.uuid4())[:8]
    st, js = _http("POST", url, {"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        {"phone": phone, "amount": str(amount), "currency": str(settings.get("feeCurrency") or ("UGX" if settings.get("countryCode")=="UG" else "USD")), "countryCode":str(settings.get("countryCode") or "UG"), "reference": ref, "externalId": str(product_id or ref), "description": "Kampala Mart listing fee"})
    if st in (200, 201, 202): return ref, None
    return None, "Bank request failed (" + str(st) + "): " + str(js)[:200]
def _bank_check(settings, ref):
    settings=_provider_settings(settings)
    url = (settings.get("bankApiUrl") or "").strip(); key = settings.get("bankApiKey") or ""
    if not url: return "PENDING", "BANK_MANUAL"
    status_url = (settings.get("bankStatusUrl") or "").strip()
    status_url = status_url.replace("{reference}", ref) if status_url else url.rstrip("/") + "/" + ref
    st, js = _http("GET", status_url, {"Authorization": "Bearer " + key})
    raw = str(((js.get("data") or {}).get("status")) or ((js.get("transaction") or {}).get("status")) or js.get("status") or "PENDING").upper()
    if raw in ("SUCCESSFUL", "SUCCESS", "COMPLETED", "PAID"): return "SUCCESSFUL", None
    if raw in ("FAILED", "FAILURE", "CANCELLED", "REJECTED"): return "FAILED", None
    return "PENDING", None

def _provider_status(settings, rec):
    settings=_provider_settings(settings)
    net = (rec.get("network") or "MTN").upper()
    if "AIRTEL" in net: return _airtel_check(settings, rec.get("referenceId") or "")
    if "BANK" in net: return _bank_check(settings, rec.get("referenceId") or "")
    return _mtn_check(settings, rec.get("referenceId") or "")
def _flip_product_live(d, product_id, note):
    prods = d.get("products") or []
    for p in prods:
        if str(p.get("id")) == str(product_id) and p.get("status") != "live":
            p["paymentVerified"] = True
            p["paymentStatus"] = "successful"
            p["feePaid"] = p.get("feeAmount") or p.get("listingFee") or p.get("feePaid") or 0
            p["status"] = "pending_verification"
            p["sellerNotice"] = "Payment confirmed. Your listing is waiting for owner approval."
            notifs = d.setdefault("notifications", [])
            nid = "auto-paid-" + str(p.get("id"))
            if not any(n.get("id") == nid for n in notifs):
                notifs.append({"id": nid, "userId": p.get("sellerId") or "", "sellerId": p.get("sellerId") or "", "countryCode":_country_code(p.get("countryCode") or "UG"), "productId": p.get("id"), "type": "product", "title": "Payment confirmed — listing under review", "message": (p.get("name") or "Your product") + " has been paid for and is waiting for owner approval.", "read": False, "createdAt": _now_iso()})
            return True
    return False

def _collect_manual_listing_fee(d, product, country):
    """Record the owner's manual approval as verified fee collection once."""
    try: amount=max(0,int(float(str(product.get("feeAmount") or product.get("listingFee") or product.get("feePaid") or 0).replace(",", ""))))
    except Exception: amount=0
    if not amount: return False
    pid=str(product.get("id") or ""); code=_country_code(product.get("countryCode") or country)
    matched=[]
    for collection in (d.setdefault("payments",[]),d.get("pendingPayments") or []):
        for payment in collection:
            if isinstance(payment,dict) and str(payment.get("productId") or "")==pid:
                payment.update({"status":"successful","verified":True,"amount":amount,"currency":payment.get("currency") or product.get("feeCurrency") or ("UGX" if code=="UG" else "USD"),"countryCode":code,"verifiedAt":payment.get("verifiedAt") or _now_iso()})
                matched.append(payment)
    if not matched:
        rid="manual-approval-"+pid
        existing=next((p for p in d["payments"] if isinstance(p,dict) and str(p.get("id") or "")==rid),None)
        row=existing or {"id":rid,"productId":pid,"productTitle":product.get("name") or "Product","sellerId":product.get("sellerId") or "","userName":product.get("manualPayerName") or product.get("sellerName") or "Seller","phone":product.get("paymentPhone") or product.get("sellerPhone") or "","method":product.get("paymentMethod") or "Manual approval","date":_now_iso(),"createdAt":_now_iso()}
        row.update({"amount":amount,"currency":product.get("feeCurrency") or ("UGX" if code=="UG" else "USD"),"status":"successful","verified":True,"countryCode":code,"verifiedAt":row.get("verifiedAt") or _now_iso()})
        if not existing: d["payments"].append(row)
    product["feePaid"]=amount; product["paymentVerified"]=True; product["paymentStatus"]="successful"
    return True
def _pay_poller():
    while True:
        try:
            time.sleep(20)
            with LOCK:
                d = load(); changed = False
                for rec in (d.get("pendingPayments") or []):
                    if rec.get("status") != "pending": continue
                    code=_country_code(rec.get("countryCode") or "UG")
                    settings=_market_settings(d,code)
                    st, _e = _provider_status(settings, rec)
                    if st == "SUCCESSFUL":
                        rec["status"] = "successful"
                        if _flip_product_live(d, rec.get("productId"), "Payment verified automatically - your product is now live! No owner approval needed."): changed = True
                        changed = True
                    elif st == "FAILED":
                        rec["status"] = "failed"; changed = True
                if changed:
                    try: save(d)
                    except Exception: pass
        except Exception:
            pass

def _get_shop(actor=None, country="UG"):
    with LOCK:
        stored = load()
        if _enrich(stored):
            try: save(stored)
            except Exception: pass
        d = copy.deepcopy(stored)
        code = _country_code(country)
        meta = COUNTRIES[code]
        settings = _market_settings(stored, code)
        settings["countryCode"] = code
        settings["countryName"] = meta["name"]
        settings["currency"] = meta["currency"]
        d["settings"] = settings
        d["ads"] = copy.deepcopy((stored.get("countryAds") or {}).get(code) or (stored.get("ads") if code == "UG" else {}) or {})
        lists = (stored.get("countryLists") or {}).get(code) or {}
        d["locations"] = _market_locations(stored,code)
        if "categories" in lists:
            d["categories"] = list(lists.get("categories") or [])
        else:
            d["categories"] = list((stored.get("categories") if code == "UG" else []) or ["Phones","Vehicles","Property","Home & Furniture","Fashion","Electronics","Agriculture","Accessories","Other"])
        if not settings.get("feeTiers"):
            settings["feeTiers"] = [{"max":mx,"fee":fee} for mx,fee in _country_default_fees(code)]
        # Each country is an independent marketplace partition; legacy records without
        # a country belong to Uganda. Never mix private conversations across markets.
        def in_market(item):
            # Legacy bare banner URLs belong to Uganda; country-specific URLs are stored separately.
            return isinstance(item,dict) and _country_code(item.get("countryCode") or "UG") == code
        d["products"] = [p for p in (d.get("products") or []) if in_market(p)]
        d["chats"] = [c for c in (d.get("chats") or []) if in_market(c)]
        d["reviews"] = [x for x in (d.get("reviews") or []) if in_market(x)]
        d["boostRequests"] = [x for x in (d.get("boostRequests") or []) if in_market(x)]
        # Older storefront code still reads `boosts`; expose the same scoped
        # queue so seller requests survive a refresh and remain isolated by market.
        d["boosts"] = copy.deepcopy(d["boostRequests"])
        d["supportMessages"] = [x for x in (d.get("supportMessages") or []) if in_market(x)]
        d["support"] = [x for x in (d.get("support") or []) if in_market(x)]
        for field in ("submissions","payments","pendingPayments","boosts"):
            d[field] = [x for x in (d.get(field) or []) if in_market(x)]
        d["banners"] = [x for x in (d.get("banners") or []) if in_market(x)]
        d["banners"] += copy.deepcopy((stored.get("countryBanners") or {}).get(code) or [])
        d["broadcasts"] = [x for x in (d.get("broadcasts") or []) if in_market(x)]
        d["users"] = [u for u in (d.get("users") or []) if _country_code(u.get("countryCode") or "UG") == code]
        d["notifications"] = [x for x in (d.get("notifications") or []) if _country_code(x.get("countryCode") or "UG") == code]
        # Payment attempts are first stored in pendingPayments. Include them in
        # the owner payment view and merge them by reference so totals/statuses
        # reflect verified server records instead of browser-only snapshots.
        payment_rows = {str(x.get("id") or x.get("referenceId") or ""): x for x in (d.get("payments") or []) if isinstance(x,dict)}
        for rec in (d.get("pendingPayments") or []):
            if not isinstance(rec,dict): continue
            rid=str(rec.get("id") or rec.get("referenceId") or "")
            if not rid: continue
            row=dict(payment_rows.get(rid) or {})
            row.update({"id":rid,"referenceId":rec.get("referenceId") or rid,"productId":rec.get("productId"),"sellerId":rec.get("sellerId"),"phone":rec.get("phone"),"network":rec.get("network"),"amount":rec.get("amount"),"currency":rec.get("currency"),"status":rec.get("status"),"createdAt":rec.get("createdAt"),"countryCode":code})
            payment_rows[rid]=row
        d["payments"] = list(payment_rows.values())
        d.pop("countrySettings", None); d.pop("countryLists", None); d.pop("countryAds", None); d.pop("countryBanners", None)
        # Provider secrets NEVER leave the server. Keep them in the stored settings
        # so the payment and notification endpoints can still use them.
        try:
            st = _provider_settings(d.get("settings") or {})
            secret_names = {"onesignalRestKey", "mtnSubscriptionKey", "mtnApiUser", "mtnApiKey",
                            "airtelClientId", "airtelClientSecret", "bankApiKey", "bankApiUrl", "bankStatusUrl", "bankHealthUrl", "apiKeys",
                            "ownerPin", "pin", "ownerPassword", "ownerSecret"}
            st["mtnConfigured"] = bool(st.get("mtnSubscriptionKey") and st.get("mtnApiUser") and st.get("mtnApiKey"))
            st["airtelConfigured"] = bool(st.get("airtelClientId") and st.get("airtelClientSecret"))
            st["bankConfigured"] = bool(st.get("bankApiUrl"))
            if any(k in st for k in secret_names):
                st = dict(st)
                st["mtnConfigured"] = bool(st.get("mtnSubscriptionKey") and st.get("mtnApiUser") and st.get("mtnApiKey"))
                st["airtelConfigured"] = bool(st.get("airtelClientId") and st.get("airtelClientSecret"))
                st["bankConfigured"] = bool(st.get("bankApiUrl"))
                for k in secret_names: st.pop(k, None)
                d["settings"] = st
            # This legacy app stores account passwords in its shared user list.
            # Never include password or credential fields in the public shop feed.
            users = d.get("users")
            if isinstance(users, list): d = dict(d); d["users"] = [_safe_user(u) if isinstance(u,dict) else u for u in users]
            if "authSessions" in d: d = dict(d); d.pop("authSessions",None)
            if "notificationReads" in d: d = dict(d); d.pop("notificationReads",None)
            if "notificationDeletes" in d: d = dict(d); d.pop("notificationDeletes",None)
        except Exception:
            pass
        # Tell every browser which ids are deleted so stale copies never come back
        try:
            if "_deletedIds" in d:
                d = dict(d); d["deletedIds"] = sorted(d.get("_deletedIds") or []); del d["_deletedIds"]
        except Exception:
            pass
        # A public product catalogue is public; account, payment, chat, and draft
        # records are scoped to the signed-in account (or the verified owner).
        uid=str((actor or {}).get("id") or ""); is_owner=(actor or {}).get("role")=="owner"
        d.pop("notificationReads",None); d.pop("notificationDeletes",None)
        if not is_owner:
            d=dict(d)
            d["products"]=[p for p in (d.get("products") or []) if p.get("status")=="live" or (uid and str(p.get("sellerId") or "")==uid)]
            d["chats"]=[c for c in (d.get("chats") or []) if uid and uid in (str(c.get("buyerId") or ""),str(c.get("sellerId") or ""))]
            d["boostRequests"]=[x for x in (d.get("boostRequests") or []) if str(x.get("sellerId") or "")==uid]
            d["supportMessages"]=[x for x in (d.get("supportMessages") or []) if str(x.get("userId") or "")==uid]
            read_ids=set(str(x) for x in ((stored.get("notificationReads") or {}).get(uid) or []))
            deleted_ids=set(str(x) for x in ((stored.get("notificationDeletes") or {}).get(uid) or []))
            d["notifications"]=[copy.deepcopy(n) for n in (d.get("notifications") or []) if uid and (str(n.get("userId") or "")==uid or str(n.get("kind") or "").lower()=="broadcast") and str(n.get("id") or "") not in deleted_ids]
            for n in d["notifications"]:
                if str(n.get("kind") or "").lower()=="broadcast": n["read"]=str(n.get("id") or "") in read_ids
            for field in ("payments","pendingPayments","submissions","support"):
                d[field]=[x for x in (d.get(field) or []) if uid and uid in (str(x.get("userId") or ""),str(x.get("sellerId") or ""),str(x.get("buyerId") or ""))]
            saved=d.get("saved") or {}; d["saved"]={uid:saved.get(uid,[])} if uid and uid in saved else {}
            d["users"]=[_public_user(u) for u in (d.get("users") or []) if isinstance(u,dict)]
            if actor and isinstance(actor.get("user"),dict):
                d["users"]=[u for u in d["users"] if str(u.get("id"))!=uid]+[_safe_user(actor["user"])]
        else:
            d=dict(d); d["users"]=[_safe_user(u) for u in (d.get("users") or []) if isinstance(u,dict)]
        # Older storefront components read the support queue from `support`;
        # expose the same country- and account-filtered records under both names.
        d["support"] = copy.deepcopy(d.get("supportMessages") or [])
        d["boosts"] = copy.deepcopy(d.get("boostRequests") or [])
        return d

def load():
    # Production Render deployments use PostgreSQL (including on the free tier);
    # local development keeps the simple JSON-file fallback.
    global _MEM
    if DATABASE_URL:
        _db_init()
        with _db_connect() as conn:
            row=conn.execute("SELECT payload FROM km_state WHERE id=1").fetchone()
            if row:
                payload=row[0]
                if isinstance(payload,str): payload=json.loads(payload)
                _MEM=_normalize(payload)
            else:
                _MEM=_normalize({})
                conn.execute("INSERT INTO km_state (id,payload) VALUES (1,%s::jsonb) ON CONFLICT (id) DO NOTHING",(json.dumps(_MEM,ensure_ascii=False,separators=(",",":")),))
        return _MEM
    if _MEM is not None:
        return _normalize(_MEM)
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, encoding="utf-8") as f: _MEM = _normalize(json.load(f))
    else:
        _MEM = _normalize({})
        save(_MEM)
    return _MEM

def _dedupe_notifs(ns):
    by_id = {}
    for n in (ns or []):
        if not isinstance(n, dict): continue
        i = n.get("id")
        if i in by_id:
            old = by_id[i]; old["read"] = bool(old.get("read") or n.get("read"))
            if str(n.get("createdAt") or "") >= str(old.get("createdAt") or ""):
                m = dict(n); m["read"] = old["read"]; by_id[i] = m
        else: by_id[i] = dict(n)
    seen = {}; out = []
    for n in sorted(by_id.values(), key=lambda x: str(x.get("createdAt") or "")):
        k = (n.get("type"), n.get("productId"), n.get("chatId"), n.get("title"), n.get("message"))
        if k in seen:
            prev = seen[k]; prev["read"] = bool(prev.get("read") or n.get("read"))
            if str(n.get("createdAt") or "") > str(prev.get("createdAt") or ""):
                for kk, vv in n.items():
                    if kk != "read": prev[kk] = vv
        else: seen[k] = n; out.append(n)
    return out

def save(data):
    # Persist first, then publish the in-memory snapshot. Never hide storage failures.
    global _MEM
    data=_normalize(data)
    try: data["notifications"]=_dedupe_notifs(data.get("notifications") or [])
    except Exception: pass
    if DATABASE_URL:
        _db_init()
        payload=json.dumps(data,ensure_ascii=False,separators=(",",":"))
        with _db_connect() as conn:
            conn.execute("INSERT INTO km_state (id,payload) VALUES (1,%s::jsonb) ON CONFLICT (id) DO UPDATE SET payload=EXCLUDED.payload",(payload,))
        _MEM = data
        return
    tmp=DATA_FILE+".tmp"
    with open(tmp,"w",encoding="utf-8") as f:
        json.dump(data,f,ensure_ascii=False,separators=(",",":"))
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp,DATA_FILE)
    _MEM = data

# ---------- Server verified accounts and permissions ----------
AUTH_DAYS = 30
PBKDF2_ITERATIONS = 100000
_LOGIN_ATTEMPTS = {}
def _password_record(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERATIONS).hex()
    return {"passwordSalt": salt, "passwordHash": digest, "passwordIterations": PBKDF2_ITERATIONS}
def _password_matches(user, password):
    if user.get("passwordHash") and user.get("passwordSalt"):
        iterations = int(user.get("passwordIterations") or PBKDF2_ITERATIONS)
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(user["passwordSalt"]), iterations).hex()
        return hmac.compare_digest(got, str(user.get("passwordHash")))
    # One-time compatibility for pre-auth accounts. Successful login migrates it to PBKDF2.
    return bool(user.get("password")) and hmac.compare_digest(str(user.get("password")), password)
def _safe_user(user):
    return {k:v for k,v in user.items() if str(k).lower() not in
            ("password", "passwordhash", "passwordsalt", "passworditerations", "pass", "pin", "token", "sessiontoken", "isowner", "admin")}
def _public_user(user):
    allowed={"id","name","location","accountType","avatar","createdAt","country","countryCode","verifiedId"}
    return {k:v for k,v in user.items() if k in allowed}
def _owner_identity():
    return _norm_phone(os.environ.get("OWNER_PHONE", "")), os.environ.get("OWNER_PASSWORD", "")
def _new_session(d, user):
    now = int(time.time())
    token = secrets.token_urlsafe(48)
    sessions = [s for s in (d.get("authSessions") or []) if int(s.get("expiresAt") or 0) > now]
    sessions.append({"tokenHash":hashlib.sha256(token.encode()).hexdigest(), "userId":str(user.get("id")),
                     "role":str(user.get("role") or "user"), "expiresAt":now + AUTH_DAYS*86400})
    d["authSessions"] = sessions[-10000:]
    return token
def _auth_context(handler):
    header = handler.headers.get("Authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token: return None
    token_hash = hashlib.sha256(token.encode()).hexdigest(); now = int(time.time())
    with LOCK:
        d = load()
        session = next((s for s in (d.get("authSessions") or []) if s.get("tokenHash") == token_hash and int(s.get("expiresAt") or 0) > now), None)
        if not session: return None
        user = next((u for u in (d.get("users") or []) if str(u.get("id")) == str(session.get("userId"))), None)
        if not user or user.get("blocked"): return None
        # Authority is read from the database, never from browser supplied role flags.
        return {"id":str(user.get("id")), "role":str(user.get("role") or "user"), "user":_safe_user(user)}
def _auth_user(handler, owner=False):
    actor = _auth_context(handler)
    if not actor:
        handler._send(401, {"ok":False,"error":"Sign in again to continue."}); return None
    if owner and actor.get("role") != "owner":
        handler._send(403, {"ok":False,"error":"Owner access is required for this action."}); return None
    return actor
def _login_rate_limited(handler):
    ip = handler.client_address[0] if handler.client_address else "unknown"; now = time.time()
    stamps = [x for x in _LOGIN_ATTEMPTS.get(ip, []) if now-x < 600]
    _LOGIN_ATTEMPTS[ip] = stamps
    if len(stamps) >= 12: return True
    stamps.append(now); return False
def _handle_auth(handler, route, body):
    if route == "/api/auth/register":
        if _login_rate_limited(handler): return handler._send(429,{"ok":False,"error":"Too many sign-up attempts. Try again later."})
        code = _country_code(body.get("countryCode") or handler.headers.get("X-KM-Country") or "UG")
        name = str(body.get("name") or "").strip()[:100]; phone = _normalize_country_phone(body.get("phone"), code); password = str(body.get("password") or "")
        if len(name) < 2 or len(phone) < 9 or len(phone) > 15 or not phone.isdigit(): return handler._send(400,{"ok":False,"error":"Enter your name and a valid phone number."})
        if len(password) < 10: return handler._send(400,{"ok":False,"error":"Use a password with at least 10 characters."})
        owner_phone, _ = _owner_identity()
        if owner_phone and phone == owner_phone: return handler._send(409,{"ok":False,"error":"That number is reserved for the owner account."})
        with LOCK:
            d=load(); users=d.setdefault("users",[])
            if any(_norm_phone(u.get("phone")) == phone for u in users): return handler._send(409,{"ok":False,"error":"An account with that phone already exists. Sign in instead."})
            available_locations=((d.get("countryLists") or {}).get(code) or {}).get("locations") or (d.get("locations") if code=="UG" else []) or COUNTRIES[code]["locations"]
            location=str(body.get("location") or available_locations[0])[:100]
            if location not in available_locations: location=available_locations[0]
            user={"id":"u-"+uuid.uuid4().hex,"name":name,"phone":phone,"whatsappNumber":_normalize_country_phone(body.get("whatsappNumber"),code) or phone,
                  "email":str(body.get("email") or "").strip()[:254],"location":location,
                  "accountType":"User","blocked":False,"country":COUNTRIES[code]["name"],"countryCode":code,"createdAt":_now_iso(),"role":"user"}
            user.update(_password_record(password)); users.append(user); token=_new_session(d,user); save(d)
        return handler._send(201,{"ok":True,"token":token,"user":_safe_user(user)})
    if route == "/api/auth/login":
        if _login_rate_limited(handler): return handler._send(429,{"ok":False,"error":"Too many sign-in attempts. Try again later."})
        code = _country_code(body.get("countryCode") or handler.headers.get("X-KM-Country") or "UG")
        phone = _normalize_country_phone(body.get("phone"), code); password = str(body.get("password") or "")
        if not phone or not password: return handler._send(400,{"ok":False,"error":"Enter your phone number and password."})
        owner_phone, owner_password = _owner_identity()
        configured_owner = bool(owner_phone and len(owner_password)>=12 and _norm_phone(body.get("phone"))==owner_phone and hmac.compare_digest(password,owner_password))
        if configured_owner: phone=owner_phone
        phone_candidates={_normalize_country_phone(body.get("phone"), market) for market in COUNTRIES}
        with LOCK:
            d=load(); users=d.setdefault("users",[]); user=next((u for u in users if _norm_phone(u.get("phone"))==phone),None)
            if user is None and not configured_owner:
                user=next((u for u in users if _norm_phone(u.get("phone")) in phone_candidates),None)
                if user: phone=_norm_phone(user.get("phone"))
            if configured_owner:
                if user is None:
                    user={"id":"owner-"+uuid.uuid4().hex,"name":"Kampala Mart Owner","phone":phone,"whatsappNumber":phone,"location":"Kampala",
                          "accountType":"Owner","blocked":False,"country":"Uganda","countryCode":"UG","createdAt":_now_iso()}; users.append(user)
                user["role"]="owner"; user["accountType"]="Owner"; user["blocked"]=False; user.update(_password_record(password))
            elif user and not (phone=="0732172222" and password=="1831") and _password_matches(user,password):
                if user.get("password"):
                    user.pop("password",None); user.update(_password_record(password))
                # Old browser-side owner flags never confer privileges.
                user.pop("isOwner",None); user["role"]="user"; user["accountType"]="User"
            else:
                return handler._send(401,{"ok":False,"error":"Phone number or password did not match."})
            if user.get("blocked"): return handler._send(403,{"ok":False,"error":"This account is blocked. Contact support."})
            token=_new_session(d,user); save(d)
        _LOGIN_ATTEMPTS.pop(handler.client_address[0] if handler.client_address else "unknown",None)
        return handler._send(200,{"ok":True,"token":token,"user":_safe_user(user)})
    actor = _auth_user(handler)
    if not actor: return
    if route == "/api/auth/me": return handler._send(200,{"ok":True,"user":actor["user"]})
    if route == "/api/auth/logout":
        token=handler.headers.get("Authorization","")[7:].strip(); digest=hashlib.sha256(token.encode()).hexdigest()
        with LOCK:
            d=load(); d["authSessions"]=[s for s in (d.get("authSessions") or []) if s.get("tokenHash")!=digest]; save(d)
        return handler._send(200,{"ok":True})
    return handler._send(404,{"ok":False,"error":"Unknown account endpoint."})

def _seller_write_scope(cur, data, actor, country="UG"):
    """Restrict browser shop snapshots to the signed-in user's own records."""
    uid=str(actor.get("id") or ""); old={str(p.get("id")):p for p in (cur.get("products") or []) if isinstance(p,dict)}
    clean={}
    if isinstance(data.get("products"),list):
        allowed=[]
        for item in data["products"]:
            if not isinstance(item,dict): continue
            pid=str(item.get("id") or ""); prior=old.get(pid)
            if prior and str(prior.get("sellerId") or "") != uid: continue
            if not prior and str(item.get("sellerId") or "") not in ("",uid): continue
            p=dict(item); p["sellerId"]=uid; p["countryCode"]=_country_code(prior.get("countryCode") if prior else country)
            if prior:
                for key in ("status","feePaid","feeAmount","listingFee","approvedAt","rejectedAt","sellerNotice","paymentReference","paymentStatus","paymentVerified","verified","autoApproved","createdAt","boosted","boostedUntilTs","boostUntil","boostPeriod","currency","country"):
                    if key in prior: p[key]=prior[key]
                p["updatedAt"]=int(time.time()*1000)
            else:
                code=_country_code(country)
                settings=_market_settings(cur,code)
                legacy_mode=settings.get("paymentMode") if str(settings.get("paymentMode") or "").lower() in ("free","paid") else None
                mode=str((settings.get("listingMode") or settings.get("feeMode") or legacy_mode or ("free" if settings.get("freeUploads") else "paid"))).lower()
                free=mode=="free"
                p["status"]="live" if free else "pending_verification"
                p["country"]=COUNTRIES[code]["name"]; p["currency"]=COUNTRIES[code]["currency"]
                p["feeCurrency"]="UGX" if code=="UG" else "USD"
                valid_locations=_market_locations(cur,code)
                if p.get("location") not in valid_locations: p["location"]=valid_locations[0]
                p["createdAt"]=_now_iso(); p["updatedAt"]=int(time.time()*1000); p["feePaid"]=0
                if not free:
                    fee=_listing_fee(p.get("price"),settings); p["feeAmount"]=fee; p["listingFee"]=fee
            allowed.append(p)
        if allowed: clean["products"]=allowed
    deleted=[]
    for pid in (data.get("deletedIds") or []):
        prior=old.get(str(pid))
        if prior and str(prior.get("sellerId") or "")==uid: deleted.append(pid)
    if deleted: clean["deletedIds"]=deleted
    old_users={str(u.get("id")):u for u in (cur.get("users") or []) if isinstance(u,dict)}
    own=old_users.get(uid)
    if own and isinstance(data.get("users"),list):
        for item in data["users"]:
            if not isinstance(item,dict) or str(item.get("id"))!=uid: continue
            profile=dict(own)
            for key in ("name","email","whatsappNumber","location","avatar","country","countryCode"):
                if key in item: profile[key]=item[key]
            profile["countryCode"]=own.get("countryCode") or "UG"; profile["country"]=own.get("country") or "Uganda"
            profile_code=_country_code(profile.get("countryCode"))
            allowed_locations=_market_locations(cur,profile_code)
            if profile.get("location") not in allowed_locations: profile["location"]=allowed_locations[0]
            clean["users"]=[profile]
            break
    # Users cannot create new conversations by bulk-snapshotting the whole shop.
    # The dedicated chat endpoint validates both participants and the live listing.
    if isinstance(data.get("support"),list) and not isinstance(data.get("supportMessages"),list):
        data["supportMessages"]=data["support"]
    if isinstance(data.get("boosts"),list) and not isinstance(data.get("boostRequests"),list):
        data["boostRequests"]=data["boosts"]
    for field in ("notifications","payments","submissions","reviews","support","supportMessages","saved","boosts","boostRequests"):
        if isinstance(data.get(field),list):
            prior_by_id={str(x.get("id")):x for x in (cur.get(field) or []) if isinstance(x,dict)}
            allowed=[]
            for item in data[field]:
                if not isinstance(item,dict): continue
                if field == "boostRequests":
                    product = next((p for p in (cur.get("products") or []) if str(p.get("id"))==str(item.get("productId") or "") and str(p.get("sellerId") or "")==uid),None)
                    if not product: continue
                elif uid not in (str(item.get("userId") or ""),str(item.get("sellerId") or ""),str(item.get("buyerId") or "")): continue
                item=dict(item); prior=prior_by_id.get(str(item.get("id") or ""))
                if field == "boostRequests":
                    item["sellerId"]=uid; item["countryCode"]=_country_code(product.get("countryCode") or country)
                    if prior:
                        for key in ("status","approvedAt","rejectedAt","verified","updatedAt"):
                            if key in prior: item[key]=prior[key]
                    else:
                        item["status"]="Pending"; item["createdAt"]=_now_iso()
                if field in ("payments","submissions"):
                    if prior:
                        for key in ("status","verified","approved","verifiedAt","approvedAt","verifiedBy"):
                            if key in prior: item[key]=prior[key]
                    else:
                        item["status"]="Pending"; item.pop("verified",None); item.pop("approved",None); item.pop("verifiedAt",None); item.pop("verifiedBy",None)
                if field=="notifications": item.pop("forOwner",None)
                if field in ("support","supportMessages"):
                    if not item.get("userId"): item["userId"]=uid
                    item["countryCode"]=_country_code(prior.get("countryCode") if prior else country)
                    if prior:
                        for key in ("status","reply","updatedAt","resolvedAt"):
                            if key in prior: item[key]=prior[key]
                    else:
                        item["status"]="Open"; item.pop("reply",None)
                allowed.append(item)
            clean[field]=allowed
    if "supportMessages" in clean:
        clean["supportMessages"]=_merge_list(cur.get("supportMessages") or [],clean["supportMessages"],set())
        clean.pop("support",None)
    if "boostRequests" in clean:
        clean["boostRequests"]=_merge_list(cur.get("boostRequests") or [],clean["boostRequests"],set())
        clean.pop("boosts",None)
    return clean

def _listing_fee(price, settings):
    defaults=_country_default_fees((settings or {}).get("countryCode") or "UG")
    try: amount=float(str(price or "0").replace(",",""))
    except Exception: amount=0
    tiers=(settings or {}).get("feeTiers") or []
    if not isinstance(tiers,list) or not tiers: tiers=[{"max":mx,"fee":fee} for mx,fee in defaults]
    valid=[]
    for tier in tiers:
        if not isinstance(tier,dict): continue
        try: fee=max(0,int(float(tier.get("fee") or 0)))
        except Exception: continue
        try: mx=float(tier["max"]) if tier.get("max") is not None else None
        except Exception: mx=None
        valid.append((mx,fee))
    valid.sort(key=lambda pair:(pair[0] is None,pair[0] or 0))
    return next((fee for mx,fee in valid if mx is None or amount<=mx),valid[-1][1] if valid else 0)

class H(SimpleHTTPRequestHandler):
    def log_message(self,*a): pass
    def _send(self,code,obj):
        b=json.dumps(obj,ensure_ascii=False).encode(); self.send_response(code); self.send_header("Content-Type","application/json; charset=utf-8"); self.send_header("Content-Length",str(len(b))); self.send_header("Cache-Control","no-store"); self.send_header("X-Content-Type-Options","nosniff"); self.send_header("Referrer-Policy","strict-origin-when-cross-origin"); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u=urlparse(self.path).path
        if u.startswith("/media/"):
            name=u[len("/media/"):]
            if not re.fullmatch(r"[0-9a-f]{32}\.(jpg|png|webp|gif)",name): return self._send(404,{"error":"not found"})
            if DATABASE_URL:
                media=_db_media_get(name)
                if not media: return self._send(404,{"error":"image not found"})
                mt,blob=media
            else:
                fp=os.path.join(DATA_DIR,"uploads",name)
                if not os.path.isfile(fp): return self._send(404,{"error":"image not found"})
                mt,_=mimetypes.guess_type(fp); mt=mt or "application/octet-stream"
                with open(fp,"rb") as f: blob=f.read()
            self.send_response(200); self.send_header("Content-Type",mt); self.send_header("X-Content-Type-Options","nosniff"); self.send_header("Cache-Control","public, max-age=31536000, immutable"); self.send_header("Content-Length",str(len(blob))); self.end_headers(); self.wfile.write(blob); return
        if u == "/api/auth/me":
            actor = _auth_user(self)
            if not actor: return
            return self._send(200,{"ok":True,"user":actor["user"]})
        if u == "/api/pay/test":
            if not _auth_user(self, owner=True): return
            try:
                with LOCK:
                    d = load(); code = _country_from_request(self)
                    settings = _provider_settings(_market_settings(d,code))
                res = {}
                if settings.get("mtnSubscriptionKey") and settings.get("mtnApiUser") and settings.get("mtnApiKey"):
                    try: tok, err = _mtn_token(settings); res["mtn"] = {"ok": bool(tok), "error": err}
                    except Exception as e: res["mtn"] = {"ok": False, "error": str(e)[:200]}
                if settings.get("airtelClientId") and settings.get("airtelClientSecret"):
                    try: tok, err = _airtel_token(settings); res["airtel"] = {"ok": bool(tok), "error": err}
                    except Exception as e: res["airtel"] = {"ok": False, "error": str(e)[:200]}
                if settings.get("bankApiUrl"):
                    _test_url=(settings.get("bankHealthUrl") or settings.get("bankApiUrl") or "").strip()
                    _status,_reply=_http("GET",_test_url,{"Authorization":"Bearer "+str(settings.get("bankApiKey") or "")},timeout=12)
                    res["bank"]={"ok":200<=_status<300,"status":_status,"note":"Bank endpoint replied to GET." if 200<=_status<300 else "Bank endpoint did not pass the GET check. Add a provider health/status URL if its payment endpoint does not allow GET."}
                ok = any(v.get("ok") for v in res.values())
                with LOCK:
                    d = load(); code=_country_from_request(self); d.setdefault("countrySettings", {}).setdefault(code, {})["apiVerified"] = bool(ok); save(d)
                return self._send(200, {"ok": ok, "providers": res, "apiVerified": bool(ok)})
            except Exception as e: return self._send(500, {"error": str(e)[:200]})

        if u == "/api/onesignal/status":
            if not _auth_user(self, owner=True): return
            try:
                with LOCK:
                    _d = load(); _st = _market_settings(_d,_country_from_request(self))
                return self._send(200, {"ok": True, "hasRestKey": bool(_st.get("onesignalRestKey")), "appId": _st.get("onesignalAppId") or _st.get("oneSignalAppId") or ""})
            except Exception as e: return self._send(500, {"error": str(e)[:200]})
        if u in ("/api/shop","/api/shop/"):
            try: return self._send(200, _get_shop(_auth_context(self), _country_from_request(self)))
            except Exception as e: return self._send(500, {"error": str(e)[:200]})
        if u=="/api/presence":
            try:
                now=time.time()
                with LOCK:
                    for k in list(PRESENCE.keys()):
                        if now-(PRESENCE[k].get("ts") or 0)>300: del PRESENCE[k]
                    return self._send(200, dict(PRESENCE))
            except Exception as e: return self._send(500, {"error": str(e)[:200]})
        if u == "/api/pay/status":
            actor = _auth_user(self)
            if not actor: return
            try:
                from urllib.parse import parse_qs
                q = parse_qs(urlparse(self.path).query)
                ref = (q.get("reference") or q.get("referenceId") or [""])[0]
                pid = (q.get("productId") or [""])[0]
                with LOCK:
                    d = load(); rec = None
                    for r in (d.get("pendingPayments") or []):
                        if (ref and str(r.get("referenceId")) == ref) or (pid and str(r.get("productId")) == str(pid)): rec = r; break
                    if not rec: return self._send(404, {"status": "not_found"})
                    code=_country_code(rec.get("countryCode") or "UG")
                    if code != _country_from_request(self): return self._send(404,{"status":"not_found"})
                    if actor.get("role") != "owner" and str(rec.get("sellerId")) != actor.get("id"):
                        return self._send(403,{"status":"forbidden","error":"This payment belongs to another account."})
                    if rec.get("status") == "pending":
                        settings=_market_settings(d,code)
                        st, _e = _provider_status(settings, rec)
                        if st == "SUCCESSFUL":
                            rec["status"] = "successful"; _flip_product_live(d, rec.get("productId"), "Payment verified automatically - your product is now live! No owner approval needed."); save(d)
                        elif st == "FAILED":
                            rec["status"] = "failed"; save(d)
                    return self._send(200, {"status": rec.get("status"), "referenceId": rec.get("referenceId"), "productId": rec.get("productId")})
            except Exception as e: return self._send(500, {"status": "error", "error": str(e)[:200]})
        if u in ("/api/health","/health"):
            try: d=load(); return self._send(200, {"ok":True,"storage":"render-postgres" if DATABASE_URL else "local-json","products":len(d.get("products") or [])})
            except Exception as e: return self._send(500, {"ok":False,"error":str(e)[:200]})
        if u.startswith("/api/"): return self._send(404,{"error":"unknown api route"})
        if u=="/": u="/index.html"
        fp=None
        for root in (BASE, PUBLIC):
            _fp=os.path.abspath(os.path.normpath(os.path.join(root,u.lstrip("/"))))
            if os.path.commonpath((root,_fp))==root and os.path.isfile(_fp): fp=_fp; break
        if fp is None: fp=os.path.join(BASE,"index.html")
        mt,_=mimetypes.guess_type(fp); mt=mt or "application/octet-stream"
        with open(fp,"rb") as f: data=f.read()
        self.send_response(200); self.send_header("Content-Type",mt); self.send_header("X-Content-Type-Options","nosniff"); self.send_header("Referrer-Policy","strict-origin-when-cross-origin"); self.send_header("Cache-Control","no-store" if fp.endswith((".html",".js",".json")) else "public, max-age=3600"); self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_PUT(self): self._write()
    def do_POST(self): self._write()
    def _write(self):
        u=urlparse(self.path).path
        if u == "/api/media":
            actor=_auth_user(self)
            if not actor: return
            try:
                n=int(self.headers.get("Content-Length") or 0)
                if n<=0 or n>12*1024*1024: return self._send(413,{"ok":False,"error":"Choose an image smaller than 8 MB."})
                body=json.loads(self.rfile.read(n)); raw=str(body.get("dataUrl") or "")
                header,encoded=raw.split(",",1); mime=header[5:].split(";",1)[0].lower()
                if ";base64" not in header or mime not in ("image/jpeg","image/png","image/webp","image/gif"):
                    return self._send(415,{"ok":False,"error":"Use a JPG, PNG, WebP, or GIF image."})
                if len(encoded)>11*1024*1024: return self._send(413,{"ok":False,"error":"Choose an image smaller than 8 MB."})
                blob=base64.b64decode(encoded,validate=True)
                if not blob or len(blob)>8*1024*1024: return self._send(413,{"ok":False,"error":"Choose an image smaller than 8 MB."})
                valid=(mime=="image/jpeg" and blob.startswith(b"\xff\xd8\xff")) or (mime=="image/png" and blob.startswith(b"\x89PNG\r\n\x1a\n")) or (mime=="image/gif" and blob[:6] in (b"GIF87a",b"GIF89a")) or (mime=="image/webp" and blob[:4]==b"RIFF" and blob[8:12]==b"WEBP")
                if not valid: return self._send(415,{"ok":False,"error":"The file is not a valid image."})
                ext={"image/jpeg":"jpg","image/png":"png","image/webp":"webp","image/gif":"gif"}[mime]
                name=uuid.uuid4().hex+"."+ext
                if DATABASE_URL:
                    _db_media_put(name,mime,blob,actor.get("id"))
                else:
                    folder=os.path.join(DATA_DIR,"uploads"); os.makedirs(folder,exist_ok=True)
                    tmp=os.path.join(folder,name+".tmp")
                    with open(tmp,"wb") as f: f.write(blob); f.flush(); os.fsync(f.fileno())
                    os.replace(tmp,os.path.join(folder,name))
                return self._send(201,{"ok":True,"url":"/media/"+name,"size":len(blob),"contentType":mime})
            except Exception as e: return self._send(400,{"ok":False,"error":"Image upload failed: "+str(e)[:120]})
        if u.startswith("/api/auth/"):
            try:
                n=int(self.headers.get("Content-Length") or 0)
                if n > 1024*1024: return self._send(413,{"ok":False,"error":"Request is too large."})
                body=json.loads(self.rfile.read(n) if n else b"{}")
                if not isinstance(body,dict): return self._send(400,{"ok":False,"error":"Invalid request."})
            except Exception: return self._send(400,{"ok":False,"error":"Invalid request."})
            return _handle_auth(self,u,body)
        if u=="/api/presence":
            actor = _auth_user(self)
            if not actor: return
            try:
                n=int(self.headers.get("Content-Length") or 0); raw=self.rfile.read(n) if n else b"{}"
                d=json.loads(raw or b"{}")
                if not isinstance(d,dict) or not d.get("id"): return self._send(400,{"error":"id required"})
                with LOCK: PRESENCE[actor["id"]]={"name":actor["user"].get("name") or "","avatar":actor["user"].get("avatar") or "","ts":time.time()}
                return self._send(200,{"ok":True})
            except Exception as e: return self._send(400,{"error":str(e)[:200]})

        if u == "/api/read":
            actor = _auth_user(self)
            if not actor: return
            code = _country_from_request(self)
            try:
                n=int(self.headers.get("Content-Length") or 0); raw=self.rfile.read(n) if n else b"{}"
                body=json.loads(raw or b"{}")
            except Exception: return self._send(400, {"error": "invalid json"})
            uid = actor["id"]
            with LOCK:
                d = load()
                if body.get("type") == "notifications":
                    ids = {str(x) for x in (body.get("ids") or [])}
                    if body.get("mode") == "delete":
                        delete_map=d.setdefault("notificationDeletes",{}); user_deleted=set(str(x) for x in (delete_map.get(uid) or []))
                        keep=[]
                        for item in (d.get("notifications") or []):
                            owns=(str(item.get("userId") or "")==uid or (actor.get("role")=="owner" and item.get("forOwner")))
                            if str(item.get("id") or "") in ids and owns: continue
                            if str(item.get("id") or "") in ids and str(item.get("kind") or "").lower()=="broadcast" and actor.get("role")!="owner":
                                user_deleted.add(str(item.get("id") or "")); continue
                            keep.append(item)
                        d["notifications"]=keep; delete_map[uid]=sorted(user_deleted)[-500:]
                        if actor.get("role")=="owner":
                            d["submissions"]=[x for x in (d.get("submissions") or []) if str(x.get("id") or "") not in ids]
                    else:
                        read_map=d.setdefault("notificationReads",{}); user_reads=set(str(x) for x in (read_map.get(uid) or []))
                        for x in (d.get("notifications") or []):
                            owns=(str(x.get("userId") or "")==uid or (actor.get("role")=="owner" and (x.get("forOwner") or str(x.get("userId") or "")=="owner")))
                            broadcast=str(x.get("kind") or "").lower()=="broadcast"
                            if (owns or (broadcast and actor.get("role")!="owner")) and _country_code(x.get("countryCode") or "UG")==code and (not ids or str(x.get("id")) in ids):
                                if broadcast and actor.get("role")!="owner": user_reads.add(str(x.get("id") or ""))
                                else: x["read"] = True
                        read_map[uid]=sorted(user_reads)
                elif body.get("type") == "chats":
                    read_chat_ids=set()
                    for c in (d.get("chats") or []):
                        if body.get("chatId") and str(c.get("id")) != str(body.get("chatId")): continue
                        if _country_code(c.get("countryCode") or "UG")!=code: continue
                        if actor.get("role")!="owner" and uid not in (str(c.get("buyerId") or ""),str(c.get("sellerId") or "")): continue
                        read_chat_ids.add(str(c.get("id")))
                        msgs = c.get("messages") or []
                        if msgs:
                            c.setdefault("lastReadBy", {})[uid] = msgs[-1].get("id") or msgs[-1].get("text") or ""
                    for notif in (d.get("notifications") or []):
                        if str(notif.get("userId") or "")==uid and str(notif.get("chatId") or "") in read_chat_ids:
                            notif["read"]=True
                save(d)
            return self._send(200, {"ok": True})
        if u == "/api/pay/initiate":
            actor = _auth_user(self)
            if not actor: return
            code = _country_from_request(self)
            try:
                n=int(self.headers.get("Content-Length") or 0); raw=self.rfile.read(n) if n else b"{}"
                data = json.loads(raw or b"{}")
            except Exception: return self._send(400, {"error": "invalid json"})
            phone = _normalize_country_phone(data.get("phone"), code)
            if len(phone) != 12: return self._send(400, {"ok": False, "error": "Enter a valid phone number for the selected country."})
            net = str(data.get("network") or ("BANK" if code != "UG" else "MTN")).upper()
            if code != "UG" and "BANK" not in net:
                return self._send(400,{"ok":False,"error":"For Kenya and Tanzania, choose bank payment. Mobile money is not enabled for this market."})
            with LOCK:
                d = load(); settings = _provider_settings(_market_settings(d,code))
                settings.setdefault("currency", COUNTRIES[code]["currency"])
                settings["countryCode"] = code
                if not settings.get("feeTiers"):
                    settings["feeTiers"] = [{"max":mx,"fee":fee} for mx,fee in _country_default_fees(code)]
                _legacy_listing_mode=settings.get("paymentMode") if str(settings.get("paymentMode") or "").lower() in ("free","paid") else None
                listing_mode=str(settings.get("listingMode") or settings.get("feeMode") or _legacy_listing_mode or ("free" if settings.get("freeUploads") else "paid")).lower()
                if listing_mode=="free":
                    return self._send(409,{"ok":False,"error":"Listings are currently free. No listing payment is due."})
                prod = None
                _mode = str(settings.get("payMode") or settings.get("paymentMode") or "manual").lower()
                if "auto" in _mode:
                    networks=settings.get("networks") if isinstance(settings.get("networks"),dict) else {"mtn":True,"airtel":True}
                    if code=="UG" and (("AIRTEL" in net and not networks.get("airtel",True)) or ("MTN" in net and not networks.get("mtn",True))):
                        return self._send(400,{"ok":False,"error":"This payment network is disabled by the owner for Uganda."})
                    if "BANK" in net: _creds=bool(settings.get("bankApiUrl"))
                    elif "AIRTEL" in net and code=="UG": _creds=bool(settings.get("airtelClientId") and settings.get("airtelClientSecret"))
                    elif code=="UG": _creds=bool(settings.get("mtnSubscriptionKey") and settings.get("mtnApiUser") and settings.get("mtnApiKey"))
                    else: _creds=False
                else: _creds=True
                if "auto" in _mode and not (settings.get("apiVerified") and _creds):
                    return self._send(400, {"ok": False, "error": "Automatic payment is ON but the API is not connected yet. The owner must add the API keys and press Test API Connection in Owner Panel first."})
                for p in (d.get("products") or []):
                    if str(p.get("id")) == str(data.get("productId")) and _country_code(p.get("countryCode") or "UG")==code: prod = p; break
                if not prod or str(prod.get("sellerId") or "") != actor.get("id"):
                    return self._send(403,{"ok":False,"error":"You can only pay for your own listing."})
                if prod.get("status") not in ("pending_verification","pending","draft"):
                    return self._send(409,{"ok":False,"error":"This listing is not waiting for payment or approval."})
                # Listing fees are calculated from the server's price tiers; never trust a browser amount.
                amount = prod.get("feeAmount") or prod.get("listingFee") or _listing_fee(prod.get("price"),settings)
                try: amount = int(float(str(amount or "0").replace(",", "")))
                except Exception: amount = 0
                if amount <= 0: return self._send(400, {"ok": False, "error": "Could not read the listing fee. Open the pay screen again."})
                if "AIRTEL" in net and code == "UG": ref, err = _airtel_pay(settings, phone, amount, data.get("productId"))
                elif "BANK" in net: ref, err = _bank_pay(settings, phone, amount, data.get("productId"))
                elif code == "UG": ref, err = _mtn_pay(settings, phone, amount, data.get("productId"))
                else: return self._send(400,{"ok":False,"error":"Choose bank payment for this country."})
                if err: return self._send(400, {"ok": False, "error": err})
                rec = {"id": ref, "referenceId": ref, "productId": data.get("productId"), "sellerId": actor.get("id"), "countryCode":code,"currency":settings.get("feeCurrency") or ("UGX" if code=="UG" else "USD"),"phone": phone, "network": net, "amount": amount, "status": "pending", "createdAt": _now_iso()}
                d.setdefault("pendingPayments", []).append(rec); save(d)
                return self._send(200, {"ok": True, "referenceId": ref, "message": "Check your phone - approve the payment prompt with your PIN."})
        if u == "/api/onesignal/key":
            if not _auth_user(self, owner=True): return
            try:
                n=int(self.headers.get("Content-Length") or 0); raw=self.rfile.read(n) if n else b"{}"
                body=json.loads(raw or b"{}")
            except Exception: return self._send(400, {"error": "invalid json"})
            _rk = str(body.get("restKey") or body.get("key") or "").strip()
            _app = str(body.get("appId") or "").strip()
            if not _rk and not _app: return self._send(400, {"ok": False, "error": "Enter an App ID or REST API Key."})
            with LOCK:
                _d = load(); code=_country_from_request(self); _st=_d.setdefault("countrySettings", {}).setdefault(code, {})
                if _rk: _st["onesignalRestKey"] = _rk
                if _app: _st["onesignalAppId"] = _app
                save(_d)
            return self._send(200, {"ok": True, "saved": True})
        if u == "/api/onesignal/send":
            if not _auth_user(self, owner=True): return
            try:
                n=int(self.headers.get("Content-Length") or 0); raw=self.rfile.read(n) if n else b"{}"
                body=json.loads(raw or b"{}")
            except Exception: return self._send(400, {"error": "invalid json"})
            _title = str(body.get("title") or "Kampala Mart")
            _title=_title[:120]; _msg = str(body.get("message") or "")[:2000]
            _ch = str(body.get("channel") or "push").lower()
            code = _country_from_request(self)
            if not _msg: return self._send(400, {"ok": False, "error": "Type a message first."})
            with LOCK:
                _d = load(); code=_country_from_request(self); _st = _market_settings(_d,code)
                _app = _st.get("onesignalAppId") or _st.get("oneSignalAppId") or ""
                _rest = _st.get("onesignalRestKey") or ""
            if not _app: return self._send(400, {"ok": False, "error": "Save your OneSignal App ID first (Owner Panel > Push & Broadcast)."})
            if not _rest: return self._send(400, {"ok": False, "error": "Save your OneSignal REST API Key first (Owner Panel > Push & Broadcast > Save REST Key)."})
            def _os_post(payload):
                req = urllib.request.Request("https://api.onesignal.com/notifications", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", "Authorization": "Basic " + _rest}, method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=25) as resp: return resp.status, json.loads(resp.read() or b"{}")
                except urllib.error.HTTPError as e:
                    try: return e.code, json.loads(e.read() or b"{}")
                    except Exception: return e.code, {"errors": [str(e)]}
                except Exception as e: return 0, {"errors": [str(e)[:200]]}
            _recipients = 0; _errors = []
            _origin=(os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or ("https://"+str(self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "localhost"))).rstrip("/")
            _icon = _origin + "/icon-192.png"
            if _ch in ("push", "both"):
                _code, _jt = _os_post({"app_id": _app, "filters":[{"field":"tag","key":"km_country","relation":"=","value":code}], "headings": {"en": "Kampala Mart"}, "contents": {"en": (_title + " - " + _msg) if _title else _msg}, "chrome_web_icon": _icon, "firefox_icon": _icon, "large_icon": _icon, "url": _origin})
                if _code < 300: _recipients += int(_jt.get("recipients") or 0)
                else: _errors += list(_jt.get("errors") or [str(_code)])
            if _ch in ("email", "both"):
                _code, _jt = _os_post({"app_id": _app, "filters":[{"field":"tag","key":"km_country","relation":"=","value":code}], "email_subject": _title, "email_body": "<div><b>Kampala Mart</b></div><h2>" + html_escape(_title) + "</h2><p>" + html_escape(_msg).replace(chr(10), "<br>") + "</p>"})
                if _code < 300: _recipients += int(_jt.get("recipients") or 0)
                else: _errors += list(_jt.get("errors") or [str(_code)])
            if _errors: return self._send(400, {"ok": False, "errors": _errors, "recipients": _recipients})
            return self._send(200, {"ok": True, "recipients": _recipients})
        
        if u == "/api/approve":
            if not _auth_user(self, owner=True): return
            try:
                n=int(self.headers.get("Content-Length") or 0); raw=self.rfile.read(n) if n else b"{}"
                body=json.loads(raw or b"{}")
            except Exception: return self._send(400, {"error": "invalid json"})
            pid = str(body.get("productId") or body.get("id") or "")
            if not pid: return self._send(400, {"ok": False, "error": "productId required"})
            with LOCK:
                d = load(); changed = False
                selected_country=_country_from_request(self)
                for p in (d.get("products") or []):
                    if str(p.get("id")) == pid and _country_code(p.get("countryCode") or "UG")==selected_country:
                        p["status"] = "live"
                        if not _collect_manual_listing_fee(d,p,selected_country): p["feePaid"] = 0
                        p["sellerNotice"] = "Approved - your product is now live!"
                        p["updatedAt"] = int(time.time()*1000); changed = True
                        sid = str(p.get("sellerId") or "")
                        if sid:
                            notifs = d.setdefault("notifications", [])
                            nid = "n-approve-" + pid
                            if not any(x.get("id") == nid for x in notifs):
                                notifs.insert(0, {"id": nid, "userId": sid, "sellerId": sid, "countryCode":_country_code(p.get("countryCode") or "UG"), "productId": pid, "type": "product", "title": "Your product is now live!", "message": "Approved - " + str(p.get("name") or "your product") + " is now live in Kampala Mart.", "read": False, "createdAt": _now_iso()})
                for sb in (d.get("submissions") or []):
                    if str(sb.get("productId")) == pid:
                        sb["status"] = "approved"; sb["updatedAt"] = int(time.time()*1000)
                d["notifications"] = [x for x in (d.get("notifications") or []) if not (str(x.get("id") or "").startswith("syn-approval-") and str(x.get("productId")) == pid)]
                if changed:
                    try: _dedupe_notifs(d)
                    except Exception: pass
                    _enrich(d); save(d)
            if not changed: return self._send(404,{"ok":False,"approved":False,"error":"This product was not found in the selected country shop. Switch to the country where the seller uploaded it, then approve it there."})
            return self._send(200, {"ok": True, "approved": True})
        if u == "/api/reject":
            if not _auth_user(self, owner=True): return
            try:
                n=int(self.headers.get("Content-Length") or 0); raw=self.rfile.read(n) if n else b"{}"
                body=json.loads(raw or b"{}")
            except Exception: return self._send(400, {"error": "invalid json"})
            pid = str(body.get("productId") or body.get("id") or "")
            reason = str(body.get("reason") or "Not approved")
            if not pid: return self._send(400, {"ok": False, "error": "productId required"})
            with LOCK:
                d = load(); changed = False
                selected_country=_country_from_request(self)
                for p in (d.get("products") or []):
                    if str(p.get("id")) == pid and _country_code(p.get("countryCode") or "UG")==selected_country:
                        p["status"] = "rejected"; p["sellerNotice"] = "Not approved: " + reason
                        p["updatedAt"] = int(time.time()*1000); changed = True
                        sid = str(p.get("sellerId") or "")
                        if sid:
                            notifs = d.setdefault("notifications", [])
                            nid = "n-reject-" + pid
                            if not any(x.get("id") == nid for x in notifs):
                                notifs.insert(0, {"id": nid, "userId": sid, "sellerId": sid, "countryCode":_country_code(p.get("countryCode") or "UG"), "productId": pid, "type": "product", "title": "Your product was not approved", "message": "Your product " + str(p.get("name") or "") + " was not approved. Reason: " + reason, "read": False, "createdAt": _now_iso()})
                for sb in (d.get("submissions") or []):
                    if str(sb.get("productId")) == pid:
                        sb["status"] = "rejected"; sb["updatedAt"] = int(time.time()*1000)
                d["notifications"] = [x for x in (d.get("notifications") or []) if not (str(x.get("id") or "").startswith("syn-approval-") and str(x.get("productId")) == pid)]
                if changed:
                    try: _dedupe_notifs(d)
                    except Exception: pass
                    _enrich(d); save(d)
            return self._send(200, {"ok": True, "rejected": changed})
        if u == "/api/chat":
            actor = _auth_user(self)
            if not actor: return
            code = _country_from_request(self)
            try:
                n=int(self.headers.get("Content-Length") or 0); raw=self.rfile.read(n) if n else b"{}"
                body=json.loads(raw or b"{}")
            except Exception: return self._send(400, {"error": "invalid json"})
            cid = str(body.get("chatId") or (body.get("chat") or {}).get("id") or "")
            msg = body.get("message") or {}
            if not cid or not isinstance(msg, dict) or not msg.get("id"):
                return self._send(400, {"ok": False, "error": "chatId + message.id required"})
            if str(msg.get("fromId") or "") != actor.get("id"):
                return self._send(403,{"ok":False,"error":"Message sender does not match the signed-in account."})
            with LOCK:
                d = load(); chats = d.setdefault("chats", [])
                ch = None
                for c in chats:
                    if str(c.get("id")) == cid and _country_code(c.get("countryCode") or "UG")==code: ch = c; break
                if ch is None:
                    inc = body.get("chat") or {}
                    if not isinstance(inc, dict) or not inc.get("id"):
                        return self._send(400, {"ok": False, "error": "chat not found"})
                    if actor.get("role")!="owner" and actor.get("id") not in (str(inc.get("buyerId") or ""),str(inc.get("sellerId") or "")):
                        return self._send(403,{"ok":False,"error":"You are not a participant in this conversation."})
                    if actor.get("role")!="owner":
                        product=next((p for p in (d.get("products") or []) if str(p.get("id"))==str(inc.get("productId") or "") and _country_code(p.get("countryCode") or "UG")==code),None)
                        is_support=(str(inc.get("productId") or "")=="support" and str(inc.get("sellerId") or "")=="owner")
                        if actor.get("id")!=str(inc.get("buyerId") or "") or not (is_support or (product and product.get("status")=="live" and str(product.get("sellerId") or "")==str(inc.get("sellerId") or ""))):
                            return self._send(403,{"ok":False,"error":"Start a conversation from a live product listing or open the official support chat."})
                    ch = dict(inc); ch["countryCode"] = code; ch.setdefault("messages", []); chats.append(ch)
                if actor.get("role")!="owner" and actor.get("id") not in (str(ch.get("buyerId") or ""),str(ch.get("sellerId") or "")):
                    return self._send(403,{"ok":False,"error":"You are not a participant in this conversation."})
                msgs = ch.setdefault("messages", [])
                added = False
                if not any(str(m.get("id")) == str(msg.get("id")) for m in msgs):
                    msg=dict(msg); msg["fromName"]=actor.get("user",{}).get("name") or "User"; msg["fromRole"]=actor.get("role"); msg["text"]=str(msg.get("text") or "")[:4000]
                    msgs.append(msg); ch["updatedAt"] = int(time.time()*1000); added = True
                    other = ""
                    try:
                        if str(msg.get("fromId")) == str(ch.get("buyerId")): other = str(ch.get("sellerId") or "")
                        else: other = str(ch.get("buyerId") or "")
                    except Exception: other = ""
                    if other:
                        notifs = d.setdefault("notifications", [])
                        nid = "n-chat-" + str(msg.get("id"))
                        if not any(x.get("id") == nid for x in notifs):
                            notifs.insert(0, {"id": nid, "userId": other, "forOwner": bool(other == "owner"), "countryCode":code,"type": "chat", "chatId": ch.get("id"), "productId": ch.get("productId"), "title": "New message from " + str(msg.get("fromName") or "someone"), "message": str(msg.get("text") or "")[:120], "read": False, "createdAt": _now_iso()})
                if added:
                    if str(ch.get("productId") or "") == "support":
                        queue=d.setdefault("supportMessages",[])
                        sid="support-chat-"+str(ch.get("id") or "")
                        entry=next((x for x in queue if isinstance(x,dict) and (str(x.get("id"))==sid or str(x.get("chatId") or "")==str(ch.get("id") or ""))),None)
                        if entry is None:
                            entry={"id":sid,"chatId":str(ch.get("id") or ""),"userId":str(ch.get("buyerId") or ""),"countryCode":code,"name":str(ch.get("buyerName") or actor.get("user",{}).get("name") or "Marketplace user"),"phone":"","topic":"Support chat","message":"","reply":"","status":"Open","date":_now_iso()}
                            queue.insert(0,entry)
                        entry["chatId"]=str(ch.get("id") or ""); entry["messages"]=copy.deepcopy(msgs); entry["updatedAt"]=_now_iso()
                        customer_msgs=[m for m in msgs if str(m.get("fromRole") or "")!="owner" and str(m.get("fromId") or "") not in ("owner",str(ch.get("sellerId") or "owner"))]
                        owner_msgs=[m for m in msgs if str(m.get("fromRole") or "") == "owner" or str(m.get("fromId") or "") in ("owner",str(ch.get("sellerId") or "owner"))]
                        if customer_msgs: entry["message"]=str(customer_msgs[-1].get("text") or "")[:4000]
                        if owner_msgs: entry["reply"]=str(owner_msgs[-1].get("text") or "")[:4000]
                        entry["status"]="Open" if str(msg.get("fromId"))==str(ch.get("buyerId") or "") else entry.get("status") or "Open"
                    try: _dedupe_notifs(d)
                    except Exception: pass
                    save(d)
            return self._send(200, {"ok": True, "added": added})
        if u == "/api/notify":
            if not _auth_user(self, owner=True): return
            try:
                n=int(self.headers.get("Content-Length") or 0); raw=self.rfile.read(n) if n else b"{}"
                body=json.loads(raw or b"{}")
            except Exception: return self._send(400, {"error": "invalid json"})
            msg = str(body.get("message") or body.get("text") or "").strip()
            if not msg: return self._send(400, {"ok": False, "error": "message required"})
            title = str(body.get("title") or "Kampala Mart")
            with LOCK:
                d = load(); now = int(time.time()*1000)
                market=_country_from_request(self)
                cutoff=time.time()-30
                for prior in (d.get("broadcasts") or []):
                    if str(prior.get("text") or "").strip()==msg and _country_code(prior.get("countryCode") or "UG")==market:
                        try:
                            stamp=datetime.fromisoformat(str(prior.get("at") or "").replace("Z","+00:00")).timestamp()
                            if stamp>=cutoff: return self._send(200,{"ok":True,"duplicate":True})
                        except Exception: pass
                d["broadcasts"] = (d.get("broadcasts") or []) + [{"id": "bc-" + str(now), "text": msg, "at": _now_iso(), "countryCode":market}]
                d["broadcasts"] = d["broadcasts"][-20:]
                notifs = d.setdefault("notifications", [])
                notifs.insert(0, {"id": "n-bc-" + str(now), "userId":"", "countryCode":market, "title": title, "message": msg, "time": "Just now", "read": False, "kind": "broadcast"})
                try: _dedupe_notifs(d)
                except Exception: pass
                save(d)
            return self._send(200, {"ok": True})
        if u not in ("/api/shop","/api/shop/"): return self._send(404,{"error":"not found"})
        actor = _auth_user(self)
        if not actor: return
        n=int(self.headers.get("Content-Length") or 0)
        if n>20*1024*1024: return self._send(413,{"ok":False,"error":"This shop update is too large. Upload product images through the photo picker and retry."})
        raw=self.rfile.read(n) if n else b"{}"
        try: data=json.loads(raw or b"{}")
        except Exception: return self._send(400,{"error":"invalid json"})
        if not isinstance(data,dict): return self._send(400,{"error":"shop must be an object"})
        with LOCK:
            cur=load()
            is_owner = actor.get("role") == "owner"
            country = _country_from_request(self)
            owner_block_changes = {}
            if is_owner and isinstance(data.get("users"), list):
                owner_block_changes = {
                    str(user.get("id")): bool(user.get("blocked"))
                    for user in data["users"]
                    if isinstance(user, dict) and user.get("id") is not None
                }
            if not is_owner and isinstance(data.get("products"),list):
                has_new=any(isinstance(item,dict) and not any(str(p.get("id"))==str(item.get("id") or "") for p in (cur.get("products") or [])) for item in data["products"])
                account_country=_country_code((actor.get("user") or {}).get("countryCode") or (actor.get("user") or {}).get("country"))
                if has_new and account_country!=country:
                    return self._send(403,{"ok":False,"error":"This seller account belongs to "+COUNTRIES[account_country]["name"]+". Switch to that country shop to publish listings."})
            if not is_owner:
                data=_seller_write_scope(cur,data,actor,country)
            else:
                country_settings = copy.deepcopy(cur.get("countrySettings") or {})
                incoming_settings = data.pop("settings", None)
                if isinstance(incoming_settings, dict):
                    old_settings = dict(country_settings.get(country) or {})
                    new_settings = dict(old_settings); new_settings.update(incoming_settings)
                    old_api = dict(old_settings.get("apiKeys") or {}); new_api = dict(incoming_settings.get("apiKeys") or {})
                    secret_keys = ("onesignalRestKey","mtnSubscriptionKey","mtnApiUser","mtnApiKey","airtelClientId","airtelClientSecret","bankApiKey","bankApiUrl","bankStatusUrl","bankHealthUrl")
                    for key in secret_keys:
                        if not new_settings.get(key) and old_settings.get(key): new_settings[key] = old_settings[key]
                        if not new_api.get(key) and old_api.get(key): new_api[key] = old_api[key]
                    # Product prices stay in local currency; listing and boost fees
                    # use UGX in Uganda and USD in Kenya/Tanzania.
                    new_settings["countryCode"] = country
                    new_settings["currency"] = COUNTRIES[country]["currency"]
                    new_settings["feeCurrency"] = "UGX" if country=="UG" else "USD"
                    _lm = str(incoming_settings.get("listingMode") or incoming_settings.get("feeMode") or new_settings.get("listingMode") or new_settings.get("feeMode") or "").lower()
                    if _lm in ("free","paid"):
                        new_settings["listingMode"]=_lm; new_settings["feeMode"]=_lm; new_settings["freeUploads"]=_lm=="free"
                    boost=(new_settings.get("boostConfig") if isinstance(new_settings.get("boostConfig"),dict) else new_settings.get("boost"))
                    boost=dict(boost or {}); boost["currency"]="UGX" if country=="UG" else "USD"; boost["feeMode"]="manual"
                    new_settings["boost"]=copy.deepcopy(boost); new_settings["boostConfig"]=copy.deepcopy(boost)
                    new_settings["networks"] = new_settings.get("networks") if isinstance(new_settings.get("networks"),dict) else {"mtn":True,"airtel":True}
                    if country!="UG": new_settings["networks"]={"bank":True}
                    if any(incoming_settings.get(key) and incoming_settings.get(key)!=old_settings.get(key) for key in secret_keys):
                        new_settings["apiVerified"] = False
                    if new_api: new_settings["apiKeys"] = new_api
                    country_settings[country] = new_settings
                if country_settings: data["countrySettings"] = country_settings
                country_lists = copy.deepcopy(cur.get("countryLists") or {})
                market_lists = dict(country_lists.get(country) or {})
                for key in ("categories", "locations"):
                    if isinstance(data.get(key), list): market_lists[key] = data.pop(key)
                if market_lists: country_lists[country] = market_lists
                if country_lists: data["countryLists"] = country_lists
                country_ads = copy.deepcopy(cur.get("countryAds") or {})
                if isinstance(data.get("ads"), dict): country_ads[country] = data.pop("ads")
                if country_ads: data["countryAds"] = country_ads
                country_banners=copy.deepcopy(cur.get("countryBanners") or {})
                if isinstance(data.get("banners"),list):
                    scoped=[]
                    for banner in data.pop("banners"):
                        if isinstance(banner,dict):
                            banner=dict(banner); banner["countryCode"]=country; scoped.append(banner)
                        elif isinstance(banner,str) and banner.strip(): scoped.append(banner.strip())
                    country_banners[country]=scoped
                if country_banners: data["countryBanners"]=country_banners
                for field in ("products","chats","broadcasts","notifications","reviews","submissions","payments","pendingPayments","boosts","boostRequests","support","supportMessages"):
                    if isinstance(data.get(field), list):
                        for item in data[field]:
                            if isinstance(item,dict): item.setdefault("countryCode", country)
                for product in (data.get("products") or []):
                    product["currency"] = COUNTRIES[country]["currency"]
                    product["feeCurrency"] = "UGX" if country=="UG" else "USD"
            if isinstance(data.get("products"),list) and len(data["products"])==0 and isinstance(cur.get("products"),list) and len(cur["products"])>0 and not data.get("allowEmpty"):
                return self._send(409,{"error":"refusing to overwrite live shop with empty products","products":len(cur["products"])})
            deleted = set()
            try:
                for x in (data.get("deletedIds") or []): deleted.add(x)
            except Exception: pass
            if is_owner and isinstance(data.get("support"),list):
                support_base=_merge_list(cur.get("supportMessages") or [], data.get("supportMessages") or [], set())
                data["supportMessages"] = _merge_list(support_base, data["support"], set())
            merged = _merge_shop(cur, data, deleted)
            if is_owner:
                # The public user snapshot is untrusted for role/password fields, but
                # the owner's explicit block/unblock action is an authoritative admin action.
                for user in (merged.get("users") or []):
                    uid = str(user.get("id"))
                    old_user = next((x for x in (cur.get("users") or []) if isinstance(x, dict) and str(x.get("id")) == uid), None)
                    if uid in owner_block_changes and old_user and old_user.get("role") != "owner":
                        user["blocked"] = owner_block_changes[uid]
                old_status={str(p.get("id")):str(p.get("status") or "").lower() for p in (cur.get("products") or []) if isinstance(p,dict)}
                for product in (merged.get("products") or []):
                    if isinstance(product,dict) and str(product.get("status") or "").lower()=="live" and old_status.get(str(product.get("id"))) not in ("live","sold"):
                        _collect_manual_listing_fee(merged,product,_country_code(product.get("countryCode") or country))
            if not is_owner:
                prior_boosts={str(x.get("id")) for x in (cur.get("boostRequests") or []) if isinstance(x,dict)}
                owner_notifs=merged.setdefault("notifications",[])
                for request in (merged.get("boostRequests") or []):
                    if str(request.get("id")) in prior_boosts or _country_code(request.get("countryCode") or "UG")!=country: continue
                    nid="n-boost-"+str(request.get("id"))
                    if not any(str(x.get("id"))==nid for x in owner_notifs):
                        owner_notifs.insert(0,{"id":nid,"userId":"owner","forOwner":True,"countryCode":country,"type":"boost","productId":request.get("productId"),"title":"New boost request: "+str(request.get("productTitle") or "Product"),"message":"A seller requested a "+str(request.get("period") or "boost")+" boost. Review it in Owner Panel > Boost.","read":False,"createdAt":_now_iso()})
                prior_support={str(x.get("id")) for x in (cur.get("supportMessages") or []) if isinstance(x,dict)}
                for request in (merged.get("supportMessages") or []):
                    if not isinstance(request,dict) or str(request.get("id")) in prior_support or _country_code(request.get("countryCode") or "UG")!=country: continue
                    nid="n-support-"+str(request.get("id"))
                    if not any(str(x.get("id"))==nid for x in owner_notifs):
                        owner_notifs.insert(0,{"id":nid,"userId":"owner","forOwner":True,"countryCode":country,"type":"support","title":"New support message: "+str(request.get("topic") or "Support"),"message":str(request.get("message") or "")[:180],"read":False,"createdAt":_now_iso()})
            if is_owner and data.get("allowEmpty") and isinstance(data.get("products"), list) and len(data["products"]) == 0:
                merged["products"] = []
            if is_owner:
                before_support={str(x.get("id")):x for x in (cur.get("supportMessages") or []) if isinstance(x,dict)}
                for item in (merged.get("supportMessages") or []):
                    if not isinstance(item,dict): continue
                    old=before_support.get(str(item.get("id")))
                    if old and item.get("reply") and item.get("reply")!=old.get("reply"):
                        nid="n-support-reply-"+str(item.get("id"))
                        if not any(str(n.get("id"))==nid for n in (merged.get("notifications") or [])):
                            merged.setdefault("notifications",[]).insert(0,{"id":nid,"userId":str(item.get("userId") or ""),"countryCode":_country_code(item.get("countryCode") or country),"type":"support","title":"Support replied","message":str(item.get("reply"))[:240],"read":False,"createdAt":_now_iso()})
                        chat_id=str(item.get("chatId") or "")
                        if chat_id:
                            for chat in (merged.get("chats") or []):
                                if str(chat.get("id") or "")==chat_id and _country_code(chat.get("countryCode") or country)==_country_code(item.get("countryCode") or country):
                                    msgs=chat.setdefault("messages",[])
                                    reply_text=str(item.get("reply") or "")[:4000]
                                    if not any(str(m.get("text") or "")==reply_text and str(m.get("fromRole") or "")=="owner" for m in msgs):
                                        owner=next((u for u in (merged.get("users") or []) if u.get("role")=="owner"),{})
                                        msgs.append({"id":"support-reply-"+str(item.get("id"))+"-"+str(int(time.time()*1000)),"fromId":str(owner.get("id") or "owner"),"fromRole":"owner","fromName":str(owner.get("name") or "Kampala Mart Support"),"text":reply_text,"time":"Now","kind":"text"})
                                    chat["updatedAt"]=int(time.time()*1000)
                before_boost={str(x.get("id")):x for x in (cur.get("boostRequests") or []) if isinstance(x,dict)}
                for item in (merged.get("boostRequests") or []):
                    if not isinstance(item,dict): continue
                    old=before_boost.get(str(item.get("id")))
                    if old and str(item.get("status") or "").lower()=="approved" and str(old.get("status") or "").lower()!="approved":
                        nid="n-boost-approved-"+str(item.get("id"))
                        if not any(str(n.get("id"))==nid for n in (merged.get("notifications") or [])):
                            merged.setdefault("notifications",[]).insert(0,{"id":nid,"userId":str(item.get("sellerId") or ""),"countryCode":_country_code(item.get("countryCode") or country),"type":"product","productId":item.get("productId"),"title":"Your boost was approved","message":str(item.get("productTitle") or "Your listing")+" is now boosted.","read":False,"createdAt":_now_iso()})
            _enrich(merged)
            save(merged)
        return self._send(200,{"ok":True,"products":len(merged.get("products") or [])})
if __name__=="__main__":
    port=int(os.environ.get("PORT","10000")); print("Kampala Mart server LIVE - /api/shop ready - storage: " + ("render-postgres" if DATABASE_URL else DATA_FILE), flush=True)
    try:
        threading.Thread(target=_pay_poller, daemon=True).start()
    except Exception: pass
    ThreadingHTTPServer(("0.0.0.0",port),H).serve_forever()
