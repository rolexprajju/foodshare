import os, sqlite3
from datetime import datetime
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-demo-secret-before-deployment")
BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "foodshare.db")
UPLOAD = os.path.join(BASE, "static", "uploads")
os.makedirs(UPLOAD, exist_ok=True)
ALLOWED = {"png", "jpg", "jpeg", "webp"}

def connect():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
          email TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
          role TEXT NOT NULL CHECK(role IN ('donor','ngo','admin')),
          organisation TEXT DEFAULT '', created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS donations(
          id INTEGER PRIMARY KEY AUTOINCREMENT, donor_id INTEGER NOT NULL,
          title TEXT NOT NULL, category TEXT NOT NULL, quantity TEXT NOT NULL,
          servings INTEGER NOT NULL, description TEXT, address TEXT NOT NULL,
          city TEXT NOT NULL, collect_before TEXT NOT NULL, image TEXT DEFAULT '',
          status TEXT NOT NULL DEFAULT 'Available', ngo_id INTEGER,
          created_at TEXT NOT NULL, FOREIGN KEY(donor_id) REFERENCES users(id));
        """)
        admin = con.execute("SELECT id FROM users WHERE email=?", ("admin@foodshare.local",)).fetchone()
        if not admin:
            con.execute("INSERT INTO users(name,email,password,role,created_at) VALUES(?,?,?,?,?)",
                ("FoodShare Admin","admin@foodshare.local",generate_password_hash("FoodAdmin@123"),"admin",datetime.now().isoformat(timespec="minutes")))
        staff = con.execute("SELECT id FROM users WHERE email=?", ("ngo@foodshare.local",)).fetchone()
        if not staff:
            con.execute("INSERT INTO users(name,email,password,role,organisation,created_at) VALUES(?,?,?,?,?,?)",
                ("Demo Community Kitchen","ngo@foodshare.local",generate_password_hash("NgoDemo@123"),"ngo","Demo Community Kitchen",datetime.now().isoformat(timespec="minutes")))

def login_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not session.get("user_id"):
                return redirect(url_for("login"))
            if roles and session.get("role") not in roles:
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return deco

@app.context_processor
def inject_user():
    return {"current_user": session}

@app.route("/")
def index():
    with connect() as con:
        available = con.execute("SELECT d.*,u.name donor_name FROM donations d JOIN users u ON u.id=d.donor_id WHERE d.status='Available' ORDER BY d.id DESC LIMIT 6").fetchall()
        stats = con.execute("SELECT COUNT(*) total, COALESCE(SUM(servings),0) servings FROM donations WHERE status!='Cancelled'").fetchone()
    return render_template("index.html", donations=available, stats=stats)

@app.route("/register", methods=["GET","POST"])
def register():
    if request.method == "POST":
        name=request.form.get("name","").strip(); email=request.form.get("email","").strip().lower()
        password=request.form.get("password",""); role=request.form.get("role","donor")
        organisation=request.form.get("organisation","").strip()
        if not name or not email or len(password)<6 or role not in ("donor","ngo"):
            flash("Please complete all fields. Password must contain at least 6 characters.","error")
        else:
            try:
                with connect() as con:
                    cur=con.execute("INSERT INTO users(name,email,password,role,organisation,created_at) VALUES(?,?,?,?,?,?)",
                        (name,email,generate_password_hash(password),role,organisation,datetime.now().isoformat(timespec="minutes")))
                    session.update(user_id=cur.lastrowid,name=name,role=role,email=email)
                return redirect(url_for("dashboard"))
            except sqlite3.IntegrityError:
                flash("This email is already registered.","error")
    return render_template("register.html")

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method=="POST":
        email=request.form.get("email","").strip().lower(); password=request.form.get("password","")
        with connect() as con: user=con.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
        if user and check_password_hash(user["password"],password):
            session.update(user_id=user["id"],name=user["name"],role=user["role"],email=user["email"])
            return redirect(url_for("dashboard"))
        flash("Incorrect email or password.","error")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear(); return redirect(url_for("index"))

@app.route("/dashboard")
@login_required()
def dashboard():
    role=session["role"]
    with connect() as con:
        if role=="donor":
            rows=con.execute("SELECT * FROM donations WHERE donor_id=? ORDER BY id DESC",(session["user_id"],)).fetchall()
        elif role=="ngo":
            rows=con.execute("SELECT d.*,u.name donor_name FROM donations d JOIN users u ON u.id=d.donor_id WHERE d.status='Available' OR d.ngo_id=? ORDER BY d.id DESC",(session["user_id"],)).fetchall()
        else:
            rows=con.execute("SELECT d.*,u.name donor_name FROM donations d JOIN users u ON u.id=d.donor_id ORDER BY d.id DESC").fetchall()
            users=con.execute("SELECT id,name,email,role,created_at FROM users ORDER BY id DESC").fetchall()
            stats=con.execute("SELECT COUNT(*) total, SUM(status='Available') available, SUM(status='Completed') completed, COALESCE(SUM(servings),0) servings FROM donations").fetchone()
            return render_template("admin.html", donations=rows, users=users, stats=stats)
    return render_template("dashboard.html", donations=rows, role=role)

@app.route("/donate", methods=["GET","POST"])
@login_required("donor")
def donate():
    if request.method=="POST":
        title=request.form.get("title","").strip(); category=request.form.get("category","Other")
        quantity=request.form.get("quantity","").strip(); servings=request.form.get("servings","0")
        description=request.form.get("description","").strip(); address=request.form.get("address","").strip()
        city=request.form.get("city","").strip(); before=request.form.get("collect_before","").strip()
        if not all([title,quantity,address,city,before]) or not servings.isdigit() or int(servings)<1:
            flash("Please complete all required fields and enter valid servings.","error")
            return render_template("donate.html")
        image=""
        f=request.files.get("image")
        if f and f.filename:
            ext=f.filename.rsplit(".",1)[-1].lower()
            if ext not in ALLOWED:
                flash("Please upload PNG, JPG or WEBP image.","error"); return render_template("donate.html")
            filename=secure_filename(f"donation_{session['user_id']}_{int(datetime.now().timestamp())}.{ext}")
            f.save(os.path.join(UPLOAD,filename)); image=filename
        with connect() as con:
            con.execute("""INSERT INTO donations(donor_id,title,category,quantity,servings,description,address,city,collect_before,image,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(session["user_id"],title,category,quantity,int(servings),description,address,city,before,image,datetime.now().isoformat(timespec="minutes")))
        flash("Your food donation has been listed. Thank you!","success"); return redirect(url_for("dashboard"))
    return render_template("donate.html")

@app.route("/claim/<int:donation_id>", methods=["POST"])
@login_required("ngo")
def claim(donation_id):
    with connect() as con:
        cur=con.execute("UPDATE donations SET status='Claimed',ngo_id=? WHERE id=? AND status='Available'",(session["user_id"],donation_id))
        if cur.rowcount: flash("Donation claimed. Please coordinate pickup with the donor.","success")
        else: flash("This donation is no longer available.","error")
    return redirect(url_for("dashboard"))

@app.route("/status/<int:donation_id>", methods=["POST"])
@login_required("admin","ngo")
def update_status(donation_id):
    status=request.form.get("status")
    allowed={"Claimed","Picked Up","Completed","Cancelled"}
    with connect() as con:
        if session["role"]=="admin":
            if status in allowed: con.execute("UPDATE donations SET status=? WHERE id=?",(status,donation_id))
        else:
            if status in {"Picked Up","Completed"}:
                con.execute("UPDATE donations SET status=? WHERE id=? AND ngo_id=?",(status,donation_id,session["user_id"]))
    flash("Donation status updated.","success"); return redirect(url_for("dashboard"))

@app.route("/donations")
def donations():
    with connect() as con:
        rows=con.execute("SELECT d.*,u.name donor_name FROM donations d JOIN users u ON u.id=d.donor_id WHERE d.status='Available' ORDER BY d.id DESC").fetchall()
    return render_template("donations.html",donations=rows)

@app.errorhandler(403)
def forbidden(e): return render_template("message.html",title="Access denied",message="You do not have permission to view this page."),403

if __name__=="__main__":
    init_db()
    app.run(debug=True)
