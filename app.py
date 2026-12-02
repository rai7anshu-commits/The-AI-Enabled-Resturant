import os,json,sqlite3,secrets,datetime as dt,requests
from flask import Flask,request,jsonify
E=os.environ.get
app=Flask(__name__,static_folder="static",static_url_path="")
DB=E("DB_PATH","data.db");NAME=E("RESTAURANT_NAME","Fernhollow")
MENU=json.load(open("menu.json",encoding="utf-8"))
def db():
    c=sqlite3.connect(DB);c.row_factory=sqlite3.Row;return c
with db() as c:
    c.executescript("""create table if not exists cust(id integer primary key,name,phone unique,email,bday,code unique,ref,created,expires,redeemed int default 0,points int default 0,rem7 int default 0,bdsent int default 0);
create table if not exists orders(id integer primary key,cust,tbl,items,total,created);
create table if not exists fb(id integer primary key,cust,rating,note,created);""")
def sms(to,body):  # swap this one function for MSG91/Fast2SMS etc.
    if E("TWILIO_SID"):
        requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{E('TWILIO_SID')}/Messages.json",
          auth=(E("TWILIO_SID"),E("TWILIO_TOKEN")),data={"From":E("TWILIO_FROM"),"To":to,"Body":body},timeout=15)
    else: print("[SMS dry-run]",to,body)
def err(m,c=400): return jsonify(error=m),c
@app.get("/api/config")
def config(): return jsonify(name=NAME,phone=E("RESTAURANT_PHONE",""),email=E("RESTAURANT_EMAIL",""),review=E("GOOGLE_REVIEW_URL",""))
@app.get("/api/menu")
def menu(): return jsonify(MENU)
@app.post("/api/join")
def join():
    d=request.json or {};n,p,e,b=[(d.get(k) or "").strip() for k in("name","phone","email","bday")]
    if not(n and p and e and b): return err("Please fill in every field.")
    if not d.get("consent"): return err("Please tick the box to receive texts and emails.")
    if len(''.join(ch for ch in p if ch.isdigit()))<10: return err("Please enter a valid phone number.")
    now=dt.datetime.utcnow();code=secrets.token_hex(3).upper()
    try:
        with db() as c:
            cur=c.execute("insert into cust(name,phone,email,bday,code,ref,created,expires) values(?,?,?,?,?,?,?,?)",
              (n,p,e,b,code,d.get("ref"),now.isoformat(),(now+dt.timedelta(days=14)).isoformat()))
            cid=cur.lastrowid
    except sqlite3.IntegrityError: return err("This phone number has already joined. See you soon!")
    sms(p,f"Hi {n}! Your free appetizer code at {NAME} is {code}. Valid for 14 days.")
    return jsonify(id=cid,code=code,expires=(now+dt.timedelta(days=14)).date().isoformat())
@app.post("/api/chat")
def chat():
    d=request.json or {};q=(d.get("message") or "").strip()[:500]
    if not q: return err("Please type a question.")
    if E("ANTHROPIC_API_KEY"):
        try:
            msgs=(d.get("history") or [])[-8:]+[{"role":"user","content":q}]
            r=requests.post("https://api.anthropic.com/v1/messages",timeout=30,
              headers={"x-api-key":E("ANTHROPIC_API_KEY"),"anthropic-version":"2023-06-01"},
              json={"model":E("ANTHROPIC_MODEL","claude-haiku-5-5"),"max_tokens":400,"messages":msgs,
              "system":f"You are the friendly menu assistant for {NAME}. Answer ONLY from this menu JSON. Be brief. For allergen/dietary questions use only the tags/allergens given; if unsure, say to ask staff. Recommend suitable dishes by name and price (INR).\n{json.dumps(MENU)}"})
            return jsonify(reply=r.json()["content"][0]["text"])
        except Exception: pass
    w=[x for x in q.lower().replace("?","").split() if len(x)>3]
    hits=[m for m in MENU if any(x in (m["name"]+m["desc"]+" ".join(m["tags"]+m["allergens"])).lower() for x in w)]
    return jsonify(reply="Here is what I found: "+"; ".join(f'{m["name"]} (₹{m["price"]}, allergens: {", ".join(m["allergens"])})' for m in hits) if hits else "I couldn't find that. Please ask our staff.")
@app.post("/api/order")
def order():
    d=request.json or {};P={m["id"]:m for m in MENU};items=[P[i] for i in d.get("items",[]) if i in P]
    if not items: return err("Your order is empty.")
    with db() as c: c.execute("insert into orders(cust,tbl,items,total,created) values(?,?,?,?,?)",
      (d.get("cust"),d.get("table"),", ".join(i["name"] for i in items),sum(i["price"] for i in items),dt.datetime.utcnow().isoformat()))
    return jsonify(ok=True)
@app.post("/api/feedback")
def feedback():
    d=request.json or {}
    with db() as c: c.execute("insert into fb(cust,rating,note,created) values(?,?,?,?)",(d.get("cust"),d.get("rating"),(d.get("note") or "")[:1000],dt.datetime.utcnow().isoformat()))
    return jsonify(ok=True)
@app.post("/api/redeem")
def redeem():
    if request.headers.get("X-Staff-Pin")!=E("STAFF_PIN","change-me"): return err("Wrong staff PIN.",401)
    code=((request.json or {}).get("code") or "").strip().upper()
    with db() as c:
        u=c.execute("select * from cust where code=?",(code,)).fetchone()
        if not u: return err("Code not found.",404)
        if u["redeemed"]: return err("Code already used.")
        if dt.datetime.fromisoformat(u["expires"])<dt.datetime.utcnow(): return err("Code expired.")
        c.execute("update cust set redeemed=1,points=points+10 where id=?",(u["id"],))
    sms(u["phone"],f"Thanks {u['name']}! You earned 10 points. Bring a friend for a special discount: {E('BASE_URL','')}/?ref={u['code']}")
    return jsonify(ok=True,name=u["name"],points=u["points"]+10)
@app.get("/api/cron")
def cron():
    if request.args.get("key")!=E("CRON_KEY","change-me"): return err("Forbidden",403)
    now=dt.datetime.utcnow();n=0
    with db() as c:
        for u in c.execute("select * from cust").fetchall():
            try:
                m,dd=map(int,u["bday"][5:].split("-"));b=dt.datetime(now.year,m,dd)
                if b<now.replace(hour=0,minute=0,second=0,microsecond=0): b=b.replace(year=now.year+1)
                if 0<=(b-now).days<=7 and u["bdsent"]!=now.year:
                    sms(u["phone"],f"{u['name']}, your birthday is coming up. We have a special gift waiting for you at {NAME}!");c.execute("update cust set bdsent=? where id=?",(now.year,u["id"]));n+=1
            except Exception: pass
            if not u["redeemed"] and not u["rem7"] and dt.datetime.fromisoformat(u["created"])+dt.timedelta(days=7)<=now<dt.datetime.fromisoformat(u["expires"]):
                sms(u["phone"],f"{u['name']}, we still owe you that free appetizer. Your reward is available for 7 more days. Code: {u['code']}");c.execute("update cust set rem7=1 where id=?",(u["id"],));n+=1
    return jsonify(sent=n)
@app.errorhandler(404)
def nf(e): return app.send_static_file("404.html"),404
@app.get("/")
def home(): return app.send_static_file("index.html")
