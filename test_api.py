import json, os, subprocess, sys, time, urllib.request, http.cookiejar, tempfile
os.environ["CAFE_DATA"]=__import__("tempfile").mkdtemp()
os.environ["CAFE_PORT"]="8111"
p=subprocess.Popen([sys.executable,"cafe_server.py","--no-browser"]); time.sleep(1.5)
def client():
    cj=http.cookiejar.CookieJar(); op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    def call(n,d=None):
        r=urllib.request.Request("http://127.0.0.1:8111/api/"+n,json.dumps(d or {}).encode(),{"Content-Type":"application/json"})
        try: return json.load(op.open(r))
        except urllib.error.HTTPError as e: return {"HTTP":e.code,**json.load(e)}
    return call
try:
    a=client(); c=client()
    assert a("login",{"username":"admin","password":"x"})["HTTP"]==401
    print(a("login",{"username":"admin","password":"admin123"}))
    print(c("login",{"username":"cashier","password":"cashier123"}))
    pr=c("products"); print("cashier product keys",sorted(pr[0]))
    assert "cost" not in pr[0]
    print("cashier admin call:",c("report"))
    tea=[x for x in pr if x["name"]=="Tea"][0]
    print("sale",c("sale",{"items":[{"id":tea["id"],"qty":3}],"method":"cash"}))
    ing={i["name"]:i for i in a("ingredients")}
    print("tea stock",ing["Tea (loose)"]["stock"],"sugar",ing["Sugar"]["stock"])  # 5000-9, 20000-36
    assert ing["Tea (loose)"]["stock"]==4991 and ing["Sugar"]["stock"]==19964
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
finally:
    p.terminate()
