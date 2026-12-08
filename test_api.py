"""End-to-end API test: the real server runs inside this test process, on a port the OS hands out,
and is driven through its JSON API.

Nothing is spawned: a child's crash, a full pipe, a console that is not utf-8 or a path with spaces
cannot break this test. The frozen exe is checked by its own --selftest, which the build runs.
Set CAFE_API_SUBPROCESS=1 to run the old child-process way; it now prints the child's own output,
its exit code and whether it is still alive when a request fails, so a failure explains itself."""
import http.client, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time, traceback
import urllib.request, urllib.error, http.cookiejar
from urllib.parse import urlparse
import testkit

for _f in (sys.stdout, sys.stderr):          # a Windows console is not utf-8; never crash on a print
    try:
        _f.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

INSTALL,SEED,PUB,LIC_PAYLOAD=testkit.make_install()   # a copy of the program with its own test license
DATA=tempfile.mkdtemp(prefix="cafe-api-")
os.environ["CAFE_DATA"]=DATA
os.environ["CAFE_MACHINE"]=testkit.FIXED_MACHINE
os.environ["PYTHONIOENCODING"]="utf-8"
os.environ["PYTHONUTF8"]="1"
os.environ["PYTHONUNBUFFERED"]="1"
os.environ.pop("CAFE_PORT",None)          # the port is chosen per run, never inherited
ENV=dict(os.environ)

SRV=None; SRV_THREAD=None; CHILD=None; BASE=None
SERVER_LOG=[]      # the server's own log lines and handler errors, kept so a failure can print them
CHILD_OUT=[]       # the child's stdout+stderr, only used in CAFE_API_SUBPROCESS mode

# a connection can be dropped by a machine that is busy, a proxy, or a server that is still coming up;
# these are the errors worth one more try before the test calls it a failure
RETRYABLE=(http.client.RemoteDisconnected,http.client.BadStatusLine,http.client.IncompleteRead,
           ConnectionResetError,ConnectionAbortedError,ConnectionRefusedError,BrokenPipeError,
           urllib.error.URLError)

def free_port():
    """An unused port, so the test never fights another program for a fixed number."""
    s=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1",0)); return s.getsockname()[1]
    finally:
        s.close()

def start_inprocess():
    """The real server, in a thread of this process. The port comes from the OS, so nothing is guessed."""
    global SRV,SRV_THREAD
    sys.path.insert(0,INSTALL)
    import cafe_server as CS
    CS.lic.PUBLIC_KEY=PUB                 # the key this install's license.json was signed with
    if not CS.activate():
        raise SystemExit("the test license did not activate: %r" % (CS.LIC,))
    class LoggedH(CS.H):                  # keep the handler's own log lines instead of dropping them
        def log_message(self,fmt,*a):
            try: SERVER_LOG.append((fmt % a).strip())
            except Exception: SERVER_LOG.append(str(fmt))
    SRV=CS.ThreadingHTTPServer(("127.0.0.1",0),LoggedH)
    SRV.daemon_threads=True
    def handle_error(request,client_address):   # a handler exception must be readable, never silent
        SERVER_LOG.append("handler error for %s: %s"
                          % (client_address,traceback.format_exc().strip().replace("\n"," | ")))
    SRV.handle_error=handle_error
    SRV_THREAD=threading.Thread(target=SRV.serve_forever,name="cafe-api-server",daemon=True)
    SRV_THREAD.start()
    return "http://127.0.0.1:%d" % SRV.server_address[1]

def start_subprocess():
    """The old way: a child process. Kept behind CAFE_API_SUBPROCESS=1 so it can still be reproduced."""
    global CHILD
    env=dict(ENV); env["CAFE_PORT"]=str(free_port())
    p=subprocess.Popen([sys.executable,"-u","cafe_server.py","--no-browser"],cwd=INSTALL,env=env,
                       stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,
                       encoding="utf-8",errors="replace",bufsize=1)
    CHILD=p
    def pump():
        try:
            for line in p.stdout: CHILD_OUT.append(line.rstrip())
        except Exception: pass
    threading.Thread(target=pump,daemon=True).start()
    def address():
        for line in list(CHILD_OUT):
            m=re.search(r"http://127\.0\.0\.1:(\d+)",line)
            if m: return "http://127.0.0.1:"+m.group(1)
        return None
    deadline=time.time()+90
    base=None
    while time.time()<deadline:
        base=address()
        if base: break
        if p.poll() is not None:      # it exited: give the pump a moment, then look once more
            time.sleep(0.3); base=address(); break
        time.sleep(0.05)
    if not base:
        diagnose("while waiting for the child to report its address",None)
        raise SystemExit("the server did not start on any port")
    return base

def http_status(url,timeout=5):
    """A real HTTP response: send a GET and read the status line. A bare TCP connect is not enough -
    a socket that accepts and then closes says nothing about the server behind it."""
    u=urlparse(url)
    conn=http.client.HTTPConnection(u.hostname,u.port,timeout=timeout)
    try:
        conn.request("GET",u.path or "/")
        r=conn.getresponse()
        r.read()
        return r.status
    finally:
        conn.close()

def wait_ready(base):
    """Wait until the server answers a real request, then report the status it answered with."""
    deadline=time.time()+60
    last=None
    while time.time()<deadline:
        try:
            return http_status(base+"/api/me")
        except Exception as e:
            last=e
            if SRV_THREAD is not None and not SRV_THREAD.is_alive():
                break
            if CHILD is not None and CHILD.poll() is not None:
                break
            time.sleep(0.05)
    diagnose("before the first request",last)
    raise SystemExit("the server never answered a real HTTP request at %s: %r" % (base,last))

def diagnose(where,exc):
    """Print the server's own reason for a failure: its output, its exit code, whether it is alive."""
    lines=["","--- the server did not answer (%s)" % where,
           "    %s: %s" % (type(exc).__name__ if exc else "no exception",exc)]
    if CHILD is not None:
        rc=CHILD.poll()
        lines.append("    child process: %s" % ("still running" if rc is None else "exited with code %s" % rc))
        tail=CHILD_OUT[-30:]
        lines.append("    child output (last %d lines):" % len(tail))
        lines+=["    | "+l for l in (tail or ["<the child printed nothing>"])]
    if SRV_THREAD is not None:
        lines.append("    server thread: %s" % ("alive" if SRV_THREAD.is_alive() else "not running"))
    tail=SERVER_LOG[-30:]
    lines.append("    server log (last %d lines):" % len(tail))
    lines+=["    | "+l for l in (tail or ["<no log lines>"])]
    text="\n".join(lines)
    print(text,file=sys.stderr)
    try: sys.stderr.flush()
    except Exception: pass
    return text

def open_retry(op,req,timeout=60,tries=3):
    """Retry a request twice on a dropped connection before failing (a busy Windows machine can close
    a kept-alive connection between two requests)."""
    last=None
    for i in range(tries):
        try:
            return op.open(req,timeout=timeout)
        except urllib.error.HTTPError:   # a real answer, even an unhappy one: never sent twice
            raise
        except RETRYABLE as e:
            last=e
            if i+1<tries: time.sleep(0.25)
    raise last

def shutdown():
    global SRV
    if CHILD is not None:
        try:
            CHILD.terminate()
            try: CHILD.wait(timeout=15)
            except subprocess.TimeoutExpired: CHILD.kill()
        except Exception:
            pass
        try: CHILD.stdout.close()
        except Exception:
            pass
    if SRV is not None:
        try: SRV.shutdown()
        except Exception:
            pass
        try: SRV.server_close()
        except Exception:
            pass
        SRV=None

BASE=start_subprocess() if os.environ.get("CAFE_API_SUBPROCESS")=="1" else start_inprocess()
print("server ready at %s (status %s)" % (BASE,wait_ready(BASE)))

def client():
    cj=http.cookiejar.CookieJar()
    op=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(cj))
    def call(n,d=None):
        r=urllib.request.Request(BASE+"/api/"+n,json.dumps(d or {}).encode("utf-8"),{"Content-Type":"application/json"})
        try: return json.load(open_retry(op,r))
        except urllib.error.HTTPError as e: return {"HTTP":e.code,**json.load(e)}
    return call
try:
    a=client(); c=client()
    assert a("login",{"username":"admin","password":"x"})["HTTP"]==401, "a wrong password must be refused"
    print(a("login",{"username":"admin","password":"admin123"}))
    print(c("login",{"username":"cashier","password":"cashier123"}))
    pr=c("products"); print("cashier product keys",sorted(pr[0]))
    assert "cost" not in pr[0], "the cashier product list must not carry cost"
    assert c("sale",{"items":[{"id":pr[0]["id"],"qty":1}],"method":"cash"})["error"]=="default_password", "default password must block selling"
    print("password change:",c("change_password",{"old":"cashier123","new":"cashier999"}))
    print("cashier admin call:",c("report"))
    tea=[x for x in pr if x["name"]=="Tea"][0]
    print("sale",c("sale",{"items":[{"id":tea["id"],"qty":3}],"method":"cash"}))
    ing={i["name"]:i for i in a("ingredients")}
    print("tea stock",ing["Tea (loose)"]["stock"],"sugar",ing["Sugar"]["stock"])  # 5000-9, 20000-36
    assert ing["Tea (loose)"]["stock"]==4991 and ing["Sugar"]["stock"]==19964, ("sale must deduct ingredients", ing["Tea (loose)"]["stock"], ing["Sugar"]["stock"])
    print("cashier ingredient keys has cost?", "cost" in c("ingredients")[0])
    print(a("stock_in",{"ingredient_id":ing["Tea (loose)"]["id"],"qty":1000,"cost_total":400}))
    print(a("stock_out",{"ingredient_id":ing["Sugar"]["id"],"qty":500,"kind":"waste"}))
    print(a("expense_add",{"category":"Rent","amount":100}))
    today=time.strftime("%Y-%m-%d")
    r=a("report",{"from":today,"to":today}); print({k:r[k] for k in("revenue","cogs","gross","expenses","waste","net","paid_out")})
    big=c("sale",{"items":[{"id":tea["id"],"qty":9999}]}); print("oversell",big)
    sid=c("sales")[0]["id"]; print("cashier void",c("sale_void",{"id":sid})); print("admin void",a("sale_void",{"id":sid}))
    print("stock after void",{i["name"]:i["stock"] for i in a("ingredients")}["Tea (loose)"])
    print([ (s["user"],s["minutes"],s["open"],s["actions"]) for s in a("shifts")])
    print("drawer",c("drawer_set",{"kind":"open","amount":100}),c("sale",{"items":[{"id":tea["id"],"qty":1}],"order_type":"takeaway"}),c("drawer_set",{"kind":"close","amount":160}))
    print([(s["user"],s["drawer_open"],s["cash_sales"],s["drawer_expected"],s["drawer_diff"]) for s in a("shifts")])
    c("logout"); print("after logout",c("me"))
    print([ (s["user"],s["open"]) for s in a("shifts")])
    print(len(a("logs")),"log rows")

    # ---------- POS order layer (cashier flow) ----------
    print("--- POS order layer")
    q=client(); print(q("login",{"username":"cashier","password":"cashier999"}))
    pr2=q("products"); tea=[x for x in pr2 if x["name"]=="Tea"][0]
    assert q("order_save",{"table":"7","items":[{"id":tea["id"],"qty":1}]}).get("error")=="no_float", "float gate"
    assert "error" not in q("drawer_set",{"kind":"open","amount":500}), "the drawer must open"
    assert q("order_save",{"table":"","items":[{"id":tea["id"],"qty":1}]}).get("error")=="no_table"
    assert q("order_save",{"table":"7","items":[]}).get("error")=="empty_cart"
    o=q("order_save",{"table":"7","items":[{"id":tea["id"],"qty":2}],"note":"no sugar"})
    assert o["no"]==1001 and o["total"]==30.0 and o["status"]=="open", o
    assert o["added"]==[{"name":"Tea","qty":2}], o["added"]
    o2=q("order_save",{"order_id":o["id"],"table":"7","items":[{"id":tea["id"],"qty":3}],"note":"no sugar"})
    assert o2["total"]==45.0 and o2["added"]==[{"name":"Tea","qty":1}], (o2["total"],o2["added"])
    stock=lambda: [i for i in q("ingredients") if i["name"]=="Tea (loose)"][0]["stock"]
    before=stock()
    paid=q("order_pay",{"order_id":o["id"],"tendered":100})
    assert paid["change"]==55.0, paid
    assert q("orders")==[], "paid order leaves the board"
    h=q("sales")[0]
    assert (h["order_no"],h["table_no"],h["tendered"],h["change_due"])==(1001,7,100.0,55.0), h
    assert stock()==before-9, ("stock deducted at payment", before, stock())
    assert q("payment_undo",{"order_id":o["id"]})["status"]=="open"
    assert stock()==before, "undo returns stock"
    hu=q("sales")[0]; assert hu["status"]=="undone" and hu["table_no"]==7, hu
    v=q("order_void",{"order_id":o["id"]}); assert v["status"]=="void", v
    s=q("shift_summary")
    assert s["open"]==500 and s["paid"]==0 and s["voids"]==0 and s["open_orders"]==0, s
    o3=q("order_save",{"table":"3","items":[{"id":tea["id"],"qty":1}]}); assert o3["no"]==1002, o3["no"]
    p3=q("order_pay",{"order_id":o3["id"],"tendered":15}); assert p3["change"]==0.0, p3
    s=q("shift_summary")
    assert (s["paid"],s["net"],s["expected"],s["paid_count"])==(15.0,15.0,515.0,1), s
    closed=q("shift_close",{"counted":515,"owner":520})
    assert closed["counted"]==515.0 and closed["diff"]==0.0 and closed["owner"]==520.0, closed
    assert q("order_save",{"table":"5","items":[{"id":tea["id"],"qty":1}]}).get("error")=="shift_closed", "no selling after the drawer is counted"
    print("shift closed", {k:closed[k] for k in ("open","paid","voids","net","expected","counted","diff","owner")})

    # ---------- backup restore guard ----------
    print("--- restore guard")
    DATA_DIR=os.environ["CAFE_DATA"]
    def leftovers():
        """Temp files a restore or a backup download must never leave behind."""
        return sorted(n for n in os.listdir(DATA_DIR) if ".restore" in n or n=="_backup.tmp")
    def live_orders():
        """Every sale row as it stands, so a refused restore can be proven not to have touched it."""
        return sorted(json.dumps(s, sort_keys=True) for s in a("sales"))
    def plain_sqlite():
        """A plain (unencrypted) SQLite file with the right table names and the wrong columns:
        the kind of file that must be refused, not accepted and then break the program."""
        import sqlite3
        p=os.path.join(tempfile.gettempdir(),"cafe-not-a-backup.db")
        try: os.remove(p)
        except OSError: pass
        c=sqlite3.connect(p)
        for t in ("sales","users","products","sale_items"):
            c.execute("CREATE TABLE %s(id INTEGER PRIMARY KEY)" % t)
        c.commit(); c.close()
        with open(p,"rb") as f: return f.read()
    cj=http.cookiejar.CookieJar()
    op=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(cj))
    def rawcall(n,body,ctype="application/json"):
        r=urllib.request.Request(BASE+"/api/"+n,body,{"Content-Type":ctype})
        try: return json.load(open_retry(op,r))
        except urllib.error.HTTPError as e: return {"HTTP":e.code,**json.load(e)}
    rawcall("login",json.dumps({"username":"cashier","password":"cashier999"}).encode())
    assert rawcall("restore",b"x"*5000,"application/octet-stream").get("HTTP")==401, "cashier cannot restore"
    rawcall("logout",b"{}")
    rawcall("login",json.dumps({"username":"admin","password":"admin123"}).encode())
    before=live_orders()
    junk=rawcall("restore",b"x"*5000,"application/octet-stream")
    assert junk.get("HTTP")==400 and junk.get("error")=="bad_file", junk
    assert junk.get("message"), "a refused restore must carry a message for the user: %r" % (junk,)
    plain=rawcall("restore",plain_sqlite(),"application/octet-stream")
    assert plain.get("HTTP")==400 and plain.get("error")=="bad_file", plain
    assert not leftovers(), ("a refused restore left a temp file behind", leftovers())
    assert live_orders()==before, ("a refused restore changed the live data", before, live_orders())
    dl=op.open(BASE+"/api/backup",timeout=60); dl.read()
    assert not leftovers(), ("the backup download left a copy of the database in data/", leftovers())
    print("refused restores: junk and plain-sqlite, no temp files, data intact (%d sales)" % len(before))
    dbp=os.path.join(os.environ["CAFE_DATA"],"cafe.db")
    good=open(dbp,"rb").read()
    ok=rawcall("restore",good,"application/octet-stream"); assert ok.get("ok") is True, ok
    rows=a("sales"); assert rows and any(r["order_no"]==1002 for r in rows), "data survived restore"
    assert not leftovers(), ("a successful restore left a temp file behind", leftovers())
    print("restore ok, sales rows", len(a("sales")))

    # ---------- the offer shown on an empty shop while older copies exist ----------
    print("--- restore offer")
    assert a("restore_offer")=={"offer":False}, "a shop with sales must never be offered a restore"
    bad=rawcall("restore_snapshot",json.dumps({"name":"../cafe.db"}).encode())
    assert bad.get("HTTP")==400 and bad.get("error")=="bad_file", bad
    bdir=tempfile.mkdtemp(prefix="cafe-offer-")
    os.environ["CAFE_BACKUP_DIR"]=bdir
    with open(os.path.join(bdir,"cafe-20260101-101010-001.db"),"wb") as f: f.write(good)
    if os.environ.get("CAFE_API_SUBPROCESS")!="1":
        import cafe_server as CS
        class _Empty:
            """A connection on a shop that has not sold anything yet."""
            def execute(self, sql, *args):
                class R:
                    def fetchone(self): return (0,)
                return R()
        off=CS.snapshot_offer(_Empty())
        assert off.get("offer") is True and off.get("name")=="cafe-20260101-101010-001.db", off
        assert off.get("when")=="2026-01-01 10:10:10" and off.get("count")==1 and off.get("path")==bdir, off
        os.environ.pop("CAFE_BACKUP_DIR",None)
        assert isinstance(CS.snapshot_offer(_Empty()),dict), "no backup folder must not raise"
        print("offer on an empty shop:", off["when"], off["name"], "| with sales: none | bad name refused")
    else:
        os.environ.pop("CAFE_BACKUP_DIR",None)
        print("offer endpoint checked over HTTP; the empty-shop branch needs in-process mode")

    # ---------- the table floor ----------
    print("--- table floor")
    q=client(); q("login",{"username":"cashier","password":"cashier999"})
    assert "error" not in q("drawer_set",{"kind":"open","amount":500}), "a second shift must open"
    fl=a("tables")
    assert len(fl["tables"])==12 and [x["name"] for x in fl["tables"]][:3]==["1","2","3"], fl["tables"][:3]
    assert all(x["order"] is None for x in fl["tables"]), "a fresh floor has no busy table"
    pick=lambda n: [x for x in a("tables")["tables"] if x["name"]==n][0]
    t3,t5,t7,t12=pick("3"),pick("5"),pick("7"),pick("12")
    pr3=q("products"); tea=[x for x in pr3 if x["name"]=="Tea"][0]
    o3=q("order_save",{"table_id":t3["id"],"items":[{"id":tea["id"],"qty":1}]})
    assert o3["table_no"]=="3" and o3["table_id"]==t3["id"], o3
    busy=pick("3")
    assert busy["order"] and busy["order"]["total"]==15.0 and busy["order"]["qty"]==1, busy
    assert q("order_save",{"table_id":t3["id"],"items":[{"id":tea["id"],"qty":1}]}).get("error")=="table_busy"
    moved=q("order_move",{"order_id":o3["id"],"table_id":t5["id"]})
    assert moved["table_no"]=="5", moved
    names={x["name"]:(x["order"] or {}).get("id") for x in a("tables")["tables"]}
    assert names["3"] is None and names["5"]==o3["id"], names
    o7=q("order_save",{"table_id":t7["id"],"items":[{"id":tea["id"],"qty":2}]})
    assert q("order_move",{"order_id":o3["id"],"table_id":t7["id"]}).get("error")=="table_busy", "no silent wipe"
    merged=q("order_move",{"order_id":o3["id"],"table_id":t7["id"],"merge":True})
    assert merged["id"]==o7["id"] and merged["total"]==45.0, merged
    assert [i["qty"] for i in merged["items"]]==[2,1], merged["items"]
    assert all(x["id"]!=o3["id"] for x in a("orders")), "the merged order leaves the board"
    a("table_save",{"id":t7["id"],"name":"7A","seats":2})
    assert pick("7A")["id"]==t7["id"], "the table was renamed"
    assert [o for o in a("orders") if o["id"]==o7["id"]][0]["table_no"]=="7A", "the order follows its table"
    assert a("table_delete",{"id":t7["id"]}).get("error")=="table_busy", "a busy table cannot be deleted"
    a("table_delete",{"id":t12["id"]})
    assert all(x["id"]!=t12["id"] for x in a("tables")["tables"]), "an empty table can be deleted"
    assert q("table_save",{"name":"99"}).get("error")=="forbidden", "only the owner manages the floor"
    assert a("table_save",{"name":"7A"}).get("error")=="name_taken", "table names are unique"
    paid=q("order_pay",{"order_id":o7["id"],"tendered":50})
    assert paid["change"]==5.0, paid
    row=[s for s in a("sales") if s["order_no"]==o7["no"]][0]
    assert row["table_no"]=="7A" and row["total"]==45.0, row
    print("floor: open on 3, moved to 5, merged into 7A (45.0), paid with change, rename followed, deletes guarded")
except RETRYABLE as e:          # a dropped connection: say why, with the server's own output
    diagnose("during the API run",e)
    raise
finally:
    shutdown()
    shutil.rmtree(DATA,ignore_errors=True)
