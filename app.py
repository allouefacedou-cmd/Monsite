
from flask import (
    Flask, request, redirect, session,
    render_template_string, url_for, abort, send_file, jsonify
)
from markupsafe import Markup
from werkzeug.security import generate_password_hash, check_password_hash
import sqlite3
import os
import hashlib
import hmac
import time
import secrets
import sys
import re
import io
from PIL import Image, UnidentifiedImageError
from datetime import date, datetime, timedelta

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY")

if not app.secret_key:
    raise RuntimeError(
        "Configure SECRET_KEY avant de lancer le serveur."
    )

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=os.environ.get("RENDER") == "true",
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=20 * 1024 * 1024
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get(
    "DATABASE_PATH",
    os.path.join(BASE_DIR, "diallo_trading.db")
)

# Prix 模拟s : données indicatives.
PRICES = {
    "BTC": 95000.00,
    "ETH": 3200.00,
    "SOL": 180.00,
    "EUR/USD": 1.08
}


def connect_db():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    with connect_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                email TEXT UNIQUE,
                phone TEXT UNIQUE,
                auth_method TEXT NOT NULL DEFAULT 'email',
                password TEXT NOT NULL,
                balance REAL NOT NULL DEFAULT 10000,
                is_suspended INTEGER NOT NULL DEFAULT 0,
                last_login TEXT,
                login_count INTEGER NOT NULL DEFAULT 0,
                CHECK (
                    (auth_method='email'
                     AND email IS NOT NULL
                     AND length(trim(email)) > 0
                     AND phone IS NULL)
                    OR
                    (auth_method='phone'
                     AND phone IS NOT NULL
                     AND length(trim(phone)) > 0
                     AND email IS NULL)
                )
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS profiles (
                user_id INTEGER PRIMARY KEY,
                avatar TEXT DEFAULT '',
                referral_code TEXT UNIQUE,
                referred_by INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        profile_columns = [
            row["name"] for row in db.execute(
                "PRAGMA table_info(profiles)"
            ).fetchall()
        ]
        if "withdrawal_test_number" not in profile_columns:
            db.execute(
                "ALTER TABLE profiles ADD COLUMN withdrawal_test_number TEXT DEFAULT ''"
            )

        db.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                asset TEXT NOT NULL,
                operation TEXT NOT NULL,
                quantity REAL NOT NULL,
                price REAL NOT NULL,
                total REAL NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS withdrawal_demo (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                method TEXT NOT NULL,
                amount REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'En attente',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        columns = [
            row["name"] for row in db.execute(
                "PRAGMA table_info(withdrawal_demo)"
            ).fetchall()
        ]

        if "destination" not in columns:
            db.execute(
                "ALTER TABLE withdrawal_demo "
                "ADD COLUMN destination TEXT NOT NULL DEFAULT 'Portefeuille de simulation A'"
            )

        db.execute("""
            CREATE TABLE IF NOT EXISTS announcements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS assistant_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                sender TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS assistant_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                media_type TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(message_id)
                    REFERENCES assistant_messages(id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS simulated_participations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                participation_date TEXT NOT NULL,
                participation_no INTEGER NOT NULL,
                amount REAL NOT NULL DEFAULT 1.60,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, participation_date, participation_no)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS simulated_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                referrer_id INTEGER,
                participation_date TEXT NOT NULL,
                participation_no INTEGER NOT NULL,
                started_at INTEGER NOT NULL,
                ends_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'running',
                amount REAL NOT NULL DEFAULT 0.60,
                referral_bonus REAL NOT NULL DEFAULT 0.03,
                completed_at INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, participation_date, participation_no)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS admin_users (
                user_id INTEGER PRIMARY KEY
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS credit_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL DEFAULT 5.00,
                status TEXT NOT NULL DEFAULT 'pending',
                admin_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                processed_at TEXT
            )
        """)


        db.execute("""
            CREATE TABLE IF NOT EXISTS login_attempts (
                identifier_hash TEXT PRIMARY KEY,
                failures INTEGER NOT NULL DEFAULT 0,
                locked_until INTEGER NOT NULL DEFAULT 0,
                last_attempt INTEGER NOT NULL DEFAULT 0
            )
        """)

        columns = [
            row["name"]
            for row in db.execute("PRAGMA table_info(users)")
        ]

        if "is_suspended" not in columns:
            db.execute("""
                ALTER TABLE users
                ADD COLUMN is_suspended INTEGER NOT NULL DEFAULT 0
            """)

        user_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(users)")
        }

        if "last_login" not in user_columns:
            db.execute("ALTER TABLE users ADD COLUMN last_login TEXT")

        if "login_count" not in user_columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN login_count INTEGER NOT NULL DEFAULT 0"
            )

        users = db.execute("SELECT id FROM users").fetchall()

        for user in users:
            profile = db.execute(
                "SELECT user_id FROM profiles WHERE user_id=?",
                (user["id"],)
            ).fetchone()

            if not profile:
                code = secrets.token_hex(4).upper()
                db.execute("""
                    INSERT INTO profiles(user_id, referral_code)
                    VALUES (?, ?)
                """, (user["id"], code))


# Design général
SHELL = """
<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} | AKIRA FINANCE</title>
<style>
:root {
 --bg:#080d14;
 --panel:#171e28;
 --panel2:#171e28;
 --border:#303846;
 --green:#d8b56a;
 --yellow:#e65b55;
 --red:#e65b55;
 --muted:#8fa1b5;
 --white:#f1f5f9;
}
*{box-sizing:border-box}
body{
 margin:0;background:var(--bg);color:var(--white);
 font-family:Arial,sans-serif;
}
header{
 background:#10151e;border-bottom:1px solid var(--border);
 padding:17px 4%;display:flex;justify-content:space-between;
 align-items:center;gap:15px;flex-wrap:wrap;
}
.logo{font-size:21px;font-weight:bold;color:#e2c17e;letter-spacing:1px}
.logo:before{content:"";display:inline-block;width:19px;height:19px;border-radius:50%;vertical-align:-4px;margin-right:9px;background:radial-gradient(circle,#f8e5b0 0 25%,#c94d45 28% 65%,#171a20 68%);border:1px solid #d8b56a;box-shadow:0 0 12px #c94d4555}
.logo span{color:var(--yellow)}
.status{font-size:11px;color:var(--green)}
nav{
 display:flex;gap:8px;flex-wrap:wrap;
}
nav a{
 color:var(--muted);text-decoration:none;padding:10px 12px;
 border-radius:8px;font-size:13px;
}
nav a:hover,nav a.active{
 color:var(--green);background:#29251d;
}
main{max-width:1200px;margin:auto;padding:25px 18px 50px}
h1{font-size:27px;margin:5px 0 10px}
h2{font-size:19px;margin:25px 0 15px}
h3{font-size:15px}
.muted{color:var(--muted)}
.grid{
 display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));
 gap:15px;margin:20px 0;
}
.card{
 background:var(--panel);border:1px solid var(--border);
 padding:20px;border-radius:13px;margin-bottom:14px;
}
.balance{
 background:linear-gradient(120deg,#171e28,#10151e);
 border:1px solid #665638;
}
.big{font-size:30px;font-weight:bold;color:var(--green);margin:12px 0}
.yellow{color:var(--yellow)}
.green{color:var(--green)}
.red{color:var(--red)}
input,select{
 width:100%;padding:13px;margin:7px 0 13px;
 border-radius:8px;border:1px solid var(--border);
 background:#0b1018;color:white;
}
button,.btn{
 display:inline-block;border:0;border-radius:8px;
 padding:12px 17px;background:var(--green);
 color:#17130b;font-weight:bold;cursor:pointer;
 text-decoration:none;margin:4px 0;
}
.secondary{background:var(--yellow);color:#15120a}
.danger{background:#702c36;color:white}
.actions{display:flex;gap:10px;flex-wrap:wrap}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{
 padding:13px 9px;border-bottom:1px solid var(--border);
 text-align:left;
}
th{color:var(--muted)}
.table-wrap{overflow-x:auto}
.chart{
 height:260px;width:100%;display:block;
 background:#0b1018;border-radius:10px;
}
.market-price{font-size:22px;font-weight:bold;margin:12px 0}
form{margin:0}
.notice{
 padding:13px;border-radius:8px;background:#211e18;
 color:var(--green);margin:12px 0;
}

.announcement-card{
 margin:16px 0;
 position:relative;
}
.welcome-announcement{
 border:1px solid #c69b36;
 background:linear-gradient(135deg,#202719,#17232b);
 box-shadow:0 5px 22px rgba(198,155,54,.12);
}
.announcement-icon{
 font-size:30px;
 margin-bottom:10px;
}
.announcement-label{
 display:inline-block;
 color:#e8bd59;
 font-size:11px;
 font-weight:bold;
 letter-spacing:1px;
 margin-bottom:8px;
}

.error{background:#351d25;color:#ff9299}
footer{
 text-align:center;padding:25px;color:#63758a;
 border-top:1px solid var(--border);font-size:12px;
}
@media(max-width:600px){

 header{padding:14px}
 nav{width:100%;justify-content:space-between}
 nav a{padding:9px 7px;font-size:12px}
 main{padding:20px 13px}
 .big{font-size:26px}
}
</style>
</head>
<body>
<header>
 <div>
  <div class="logo">DIALLO <span>TRADING</span></div>
  <div class="status">● PLATEFORME FINANCIÈRE</div>
 </div>
 {% if logged %}
 <nav>
  <a href="/">Accueil</a>
  <a href="/trading">Trading</a>
  <a href="/retrait">Retrait</a>
  <a href="/inviter">Inviter</a>
  <a href="/compte">Mon compte</a>
  {% if admin %}<a href="/admin">Admin</a>{% endif %}
 </nav>
 {% endif %}
</header>
<main>{{ content }}</main>
<footer>
 AKIRA FINANCE © 2026 — 明 — 财务空间
 显示的余额均为虚拟余额，不会执行任何真实金融交易。
</footer>
</body>
</html>
"""


def page(title, template, **data):
    user_id = session.get("user_id")
    admin = False

    if user_id:
        with connect_db() as db:
            admin = db.execute(
                "SELECT 1 FROM admin_users WHERE user_id=?",
                (user_id,)
            ).fetchone() is not None

    content = render_template_string(
        template,
        csrf=session.get("csrf_token", ""),
        **data
    )

    return render_template_string(
        SHELL,
        title=title,
        content=Markup(content),
        logged=bool(user_id),
        admin=admin
    )


def csrf_ok():
    supplied = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")
    return bool(expected) and secrets.compare_digest(supplied, expected)


def login_attempt_key(auth_method, identifier):
    value = f"{auth_method}:{identifier.strip().casefold()}"
    return hmac.new(
        app.secret_key.encode(),
        value.encode(),
        hashlib.sha256
    ).hexdigest()


def login_is_locked(key):
    now = int(time.time())
    with connect_db() as db:
        row = db.execute(
            "SELECT locked_until FROM login_attempts WHERE identifier_hash=?",
            (key,)
        ).fetchone()
    return bool(row and row["locked_until"] > now)


def record_login_failure(key):
    now = int(time.time())
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT failures, locked_until, last_attempt FROM login_attempts WHERE identifier_hash=?",
            (key,)
        ).fetchone()

        if row and row["locked_until"] > now:
            return

        failures = row["failures"] + 1 if row and row["locked_until"] == 0 and now - row["last_attempt"] <= 900 else 1
        locked_until = now + 300 if failures >= 5 else 0

        db.execute("""
            INSERT INTO login_attempts
                (identifier_hash, failures, locked_until, last_attempt)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(identifier_hash) DO UPDATE SET
                failures=excluded.failures,
                locked_until=excluded.locked_until,
                last_attempt=excluded.last_attempt
        """, (key, failures, locked_until, now))


def clear_login_failures(key):
    with connect_db() as db:
        db.execute(
            "DELETE FROM login_attempts WHERE identifier_hash=?",
            (key,)
        )


def require_login():
    if "user_id" not in session:
        return redirect("/connexion")
    return None


def current_user():
    with connect_db() as db:
        user = db.execute(
            "SELECT * FROM users WHERE id=?",
            (session["user_id"],)
        ).fetchone()

    if not user or user["is_suspended"]:
        session.clear()
        return None

    return user


def is_admin():
    with connect_db() as db:
        result = db.execute(
            "SELECT 1 FROM admin_users WHERE user_id=?",
            (session.get("user_id"),)
        ).fetchone()
    return result is not None


MESSENGER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stockage_messagerie")
os.makedirs(MESSENGER_DIR, mode=0o700, exist_ok=True)
os.chmod(MESSENGER_DIR, 0o700)

def save_message_attachment(upload, user_id, message_id, db):
    if not upload or not upload.filename:
        return None

    data = upload.read(20 * 1024 * 1024 + 1)
    if not data:
        raise ValueError("Fichier vide.")

    if len(data) > 20 * 1024 * 1024:
        raise ValueError("Fichier trop volumineux.")

    ext = os.path.splitext(upload.filename)[1].lower()

    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        if len(data) > 5 * 1024 * 1024:
            raise ValueError("Photo limitée à 5 Mo.")

        try:
            image = Image.open(io.BytesIO(data))
            image.verify()
            image = Image.open(io.BytesIO(data))
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise ValueError("Image invalide.")

        formats = {
            "JPEG": (".jpg", ".jpeg"),
            "PNG": (".png",),
            "WEBP": (".webp",)
        }
        if ext not in formats.get(image.format, ()):
            raise ValueError("Extension incompatible avec l'image.")

        media_type = "image/" + image.format.lower()
        final_ext = ".jpg" if image.format == "JPEG" else ext

    elif ext in (".mp4", ".webm"):
        if ext == ".mp4" and (len(data) < 12 or data[4:8] != b"ftyp"):
            raise ValueError("Fichier MP4 invalide.")
        if ext == ".webm" and not data.startswith(bytes.fromhex("1A45DFA3")):
            raise ValueError("Fichier WEBM invalide.")

        media_type = "video/mp4" if ext == ".mp4" else "video/webm"
        final_ext = ext

    else:
        raise ValueError("Format non autorisé.")

    filename = secrets.token_hex(24) + final_ext
    path = os.path.join(MESSENGER_DIR, filename)

    with open(path, "xb") as f:
        f.write(data)

    try:
        db.execute(
            """INSERT INTO assistant_attachments
               (message_id, user_id, filename, media_type)
               VALUES (?, ?, ?, ?)""",
            (message_id, user_id, filename, media_type)
        )
    except Exception:
        os.remove(path)
        raise

    return filename


HOME = """
<style>
.hv{max-width:1250px;margin:auto;color:#f4f0e7}
.hv *{box-sizing:border-box}
.hv-hero{
 position:relative;overflow:hidden;padding:27px;
 border:1px solid #4a3c28;border-radius:20px;
 background:radial-gradient(circle at 90% 10%,#572b29 0,transparent 32%),
 linear-gradient(135deg,#171a20,#0c111a 65%,#211b18);
 margin-bottom:18px
}
.hv-brand{display:flex;align-items:center;gap:12px}
.hv-emblem{
 width:48px;height:48px;flex-shrink:0;border-radius:50%;
 background:radial-gradient(circle,#f8e5b0 0 25%,#c94d45 27% 58%,#171a20 60%);
 border:2px solid #d8b56a;box-shadow:0 0 22px #c94d4540
}
.hv-brand strong{font-size:17px;letter-spacing:2px;color:#e5c786}
.hv-brand small{display:block;font-size:9px;color:#a8a092;letter-spacing:2px;margin-top:4px}
.hv-title{font-size:30px;font-weight:850;margin:27px 0 8px}
.hv-sub{font-size:13px;color:#b5b2aa;line-height:1.7}
.hv-status{display:inline-block;margin-top:17px;padding:8px 12px;border:1px solid #526447;border-radius:30px;background:#18251e;color:#c5d7a5;font-size:10px}
.hv-grid{display:grid;grid-template-columns:minmax(0,1.7fr) minmax(240px,.8fr);gap:15px}
.hv-card{background:linear-gradient(145deg,#171e28,#10151e);border:1px solid #303846;border-radius:16px;padding:19px;margin-bottom:15px;min-width:0}
.hv-label{font-size:10px;letter-spacing:1.2px;color:#a59c8c}
.hv-balance{font-size:35px;font-weight:850;color:#e8d09a;margin:13px 0;overflow-wrap:anywhere}
.hv-note{font-size:12px;line-height:1.8;color:#aeb7c3}
.hv-actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:18px}
.hv-btn{display:inline-block;padding:12px 16px;border-radius:9px;text-decoration:none;font-size:12px;font-weight:800}
.hv-primary{background:linear-gradient(120deg,#e7cb8d,#bd914b);color:#17130b}
.hv-secondary{border:1px solid #63533a;color:#e8d09a}
.hv-stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-bottom:15px}
.hv-stat{background:#151d28;border:1px solid #303846;border-radius:13px;padding:14px;min-width:0}
.hv-stat strong{display:block;font-size:22px;margin-top:9px;color:#f0e5ce;overflow-wrap:anywhere}
.hv-heading{font-size:14px;font-weight:800;margin:0 0 14px;color:#e8d09a}
.hv-list{display:flex;flex-direction:column;gap:9px}
.hv-row{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:13px;background:#101720;border:1px solid #293442;border-radius:11px}
.hv-row strong{font-size:13px;color:#f0eee8}
.hv-row small{display:block;font-size:10px;color:#9ba8b6;margin-top:5px}
.hv-tag{font-size:9px;color:#e8c986;border:1px solid #665638;padding:6px 8px;border-radius:20px;white-space:nowrap}
.hv-link{display:block;padding:15px;background:#111923;border:1px solid #303846;border-radius:11px;text-decoration:none;color:#eee8dc;font-size:12px;font-weight:750}
.hv-link span{display:block;color:#d7b875;font-size:10px;margin-top:7px}
.hv-notice{border-left:3px solid #c94d45}
.hv-notice h3{font-size:13px;color:#e8c986;margin:8px 0}
.hv-empty{font-size:12px;color:#9ba8b6;padding:10px 0}
.hv-date{font-size:10px;color:#8795a5;margin-top:8px}
.hv-foot{font-size:10px;line-height:1.8;color:#8995a4;margin:18px 0}
@media(max-width:760px){
 .hv-grid{grid-template-columns:1fr}
 .hv-stats{grid-template-columns:repeat(2,minmax(0,1fr))}
 .hv-title{font-size:25px}
}
@media(max-width:380px){
 .hv-stats{grid-template-columns:1fr}
 .hv-card{padding:14px}
 .hv-balance{font-size:28px}
 .hv-hero{padding:19px}
}
</style>

<div class="hv">
 <section class="hv-hero">
  <div class="hv-brand">
   <div class="hv-emblem"></div>
   <div>
    <strong>AKIRA FINANCE</strong>
    <small>SMART FINANCIAL EXPERIENCE</small>
   </div>
  </div>
  <h1 class="hv-title">Bienvenue, {{ user.username }}.</h1>
  <div class="hv-sub">您的金融账户空间。</div>
  <div class="hv-status">● ESPACE MEMBRE CONNECTÉ</div>
 </section>

 {% for n in notifications %}
 <section class="hv-card hv-notice">
  <div class="hv-label">NOTIFICATION PERSONNELLE</div>
  <h3>{{ n.title }}</h3>
  <p class="hv-note">{{ n.content }}</p>
  <div class="hv-date">{{ n.created_at }}</div>
 </section>
 {% endfor %}

 <div class="hv-grid">
  <main>
   <section class="hv-card">
    <div class="hv-label">SOLDE DU COMPTE</div>
    <div class="hv-balance">{{ "%.2f"|format(user.balance|float) }} USD</div>
    <p class="hv-note">应用程序中记录的内部余额，不代表存入银行或经纪商的真实资金。</p>
    <div class="hv-actions">
     <a class="hv-btn hv-primary" href="/trading">Explorer le terminal →</a>
     <a class="hv-btn hv-secondary" href="/compte">Mon compte</a>
    </div>
   </section>

   <div class="hv-stats">
    <div class="hv-stat"><div class="hv-label">IDENTIFIANT</div><strong>#{{ user.id }}</strong></div>
    <div class="hv-stat"><div class="hv-label">OPÉRATIONS</div><strong>{{ count }}</strong></div>
    <div class="hv-stat"><div class="hv-label">INSTRUMENTS</div><strong>{{ prices|length }}</strong></div>
   </div>

   <section class="hv-card">
    <h2 class="hv-heading">Marchés suivis</h2>
    <p class="hv-note">Retrouvez les instruments configurés dans votre espace. Les cotations en direct ne sont pas encore connectées.</p>
    <div class="hv-list" style="margin-top:13px">
     {% for name in prices %}
     <div class="hv-row">
      <div><strong>{{ name }}</strong><small>Instrument suivi</small></div>
      <span class="hv-tag">APERÇU</span>
     </div>
     {% else %}
     <div class="hv-empty">Aucun instrument configuré.</div>
     {% endfor %}
    </div>
   </section>

   <section class="hv-card">
    <h2 class="hv-heading">Activités récentes</h2>
    <p class="hv-note">Vos cinq dernières opérations simulées.</p>
    <div class="hv-list" style="margin-top:13px">
     {% for item in recent_transactions %}
     <div class="hv-row">
      <div>
       <strong>{{ item.asset }}</strong>
       <small>{{ item.operation }} · Quantité : {{ item.quantity }} · {{ item.created_at }}</small>
      </div>
      <span class="hv-tag">${{ "%.2f"|format(item.total|float) }}</span>
     </div>
     {% else %}
     <div class="hv-empty">Aucune activité pour le moment.</div>
     {% endfor %}
    </div>
   </section>

   <section class="hv-card">
    <h2 class="hv-heading">Annonces et actualités</h2>
    {% for a in announcements %}
    <div class="hv-row" style="display:block">
     <div class="hv-label">INFORMATION</div>
     <h3 style="font-size:13px;color:#e8c986">{{ a.title }}</h3>
     <p class="hv-note">{{ a.content }}</p>
     <div class="hv-date">{{ a.created_at }}</div>
    </div>
    {% else %}
    <div class="hv-empty">Aucune annonce pour le moment.</div>
    {% endfor %}
   </section>
  </main>

  <aside>
   <section class="hv-card">
    <h2 class="hv-heading">Espace personnel</h2>
    <div class="hv-row"><div><strong>{{ user.username }}</strong><small>Nom du compte</small></div></div>
    <div class="hv-row"><div><strong>#{{ user.id }}</strong><small>Référence membre</small></div></div>
   </section>

   <section class="hv-card">
    <h2 class="hv-heading">Accès rapides</h2>
    <div class="hv-list">
     <a class="hv-link" href="/trading">Terminal de trading<span>Consulter les instruments →</span></a>
     <a class="hv-link" href="/compte">Paramètres du compte<span>Profil et informations →</span></a>
     <a class="hv-link" href="/inviter">Espace invitation<span>Programme de parrainage →</span></a>
    </div>
   </section>
  </aside>
 </div>

 <p class="hv-foot">
  AKIRA FINANCE — Les soldes affichés sont des données internes à l'application.
  显示的价格仅供参考，不会执行任何真实金融交易。
 </p>
</div>
"""
TRADING = """
<style>
.dt-terminal{
 color:#e8eef7;
 width:100%;
 max-width:100%;
 min-width:0;
 margin:0 auto;
}
.dt-terminal *{box-sizing:border-box}
.dt-terminal img,
.dt-terminal canvas,
.dt-terminal table{
 max-width:100%;
}
.dt-terminal .dt-grid,
.dt-terminal .dt-panel{
 min-width:0;
}
.dt-top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:18px}
.dt-kicker{font-size:11px;letter-spacing:1.5px;color:#8fa1b5;font-weight:800}
.dt-heading{font-size:25px;font-weight:850;margin:5px 0}
.dt-sub{font-size:12px;color:#8fa1b5}
.dt-live{font-size:11px;color:#d8b56a;border:1px solid #665638;background:#211e18;padding:8px 11px;border-radius:20px}
.dt-grid{display:grid;grid-template-columns:minmax(0,1.7fr) minmax(260px,1fr);gap:14px}
.dt-panel{background:linear-gradient(145deg,#111d2a,#10151e);border:1px solid #303846;border-radius:15px;padding:16px;margin-bottom:14px;min-width:0}
.dt-panel h3{font-size:14px;margin:0 0 14px}
.dt-muted{color:#8fa1b5;font-size:12px}
.dt-market-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:9px;margin-bottom:14px}
.dt-market{background:#101b27;border:1px solid #303846;border-radius:12px;padding:12px 9px;min-width:0}
.dt-market strong{display:block;font-size:13px;margin-bottom:8px}
.dt-price{font-size:15px;font-weight:800;overflow-wrap:anywhere}
.dt-market small{display:block;color:#8fa1b5;font-size:10px;margin-top:5px}
.dt-chart-head{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
.dt-select{background:#0b1018;color:#e8eef7;border:1px solid #303846;border-radius:8px;padding:9px;max-width:100%}
.dt-periods{display:flex;gap:5px;flex-wrap:wrap;margin:13px 0}
.dt-period{border:1px solid #303846;background:#171e28;color:#aebdce;padding:7px 10px;border-radius:7px;font-size:11px;cursor:pointer}
.dt-period.active{background:#342d20;border-color:#d8b56a;color:#d8b56a}
.dt-chart-wrap{width:100%;height:300px;position:relative}
#dtChart{width:100%;height:100%;display:block}
.dt-asset-list{display:flex;flex-direction:column;gap:8px}
.dt-asset{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:11px;background:#10151e;border:1px solid #303846;border-radius:10px;text-align:left;color:#e8eef7;width:100%;cursor:pointer}
.dt-asset.active{border-color:#d8b56a;background:#211e18}
.dt-asset small{display:block;color:#8fa1b5;font-size:10px;margin-top:4px}
.dt-asset b{font-size:12px}
.dt-balance{background:linear-gradient(120deg,#211e18,#171e28);border:1px solid #665638;border-radius:13px;padding:15px;margin-bottom:14px}
.dt-balance small{color:#c9b990;font-size:11px}
.dt-balance strong{display:block;font-size:27px;margin-top:5px;color:#f0e5ce}
.dt-form label{display:block;font-size:12px;color:#aebdce;margin:12px 0 6px}
.dt-form input,.dt-form select{width:100%;background:#0b1018;border:1px solid #303846;color:#f1f5f9;padding:12px;border-radius:9px;font-size:14px}
.dt-actions{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin-top:14px}
.dt-actions button{border:0;border-radius:9px;padding:13px 8px;font-weight:850;cursor:pointer;color:#17130b;background:#d8b56a}
.dt-actions .sell{background:#ff626b;color:#21090c}
.dt-notice{padding:11px;border-radius:9px;background:#142b25;border:1px solid #28634c;color:#e8d09a;font-size:12px;margin-top:12px}
.dt-history{
 width:100%;
 max-width:100%;
 overflow-x:auto;
 -webkit-overflow-scrolling:touch;
}
.dt-history table{width:100%;border-collapse:collapse;min-width:440px;font-size:12px}
.dt-history th,.dt-history td{padding:12px 10px;text-align:left;border-bottom:1px solid #303846}
.dt-history th{color:#8fa1b5;font-size:10px;letter-spacing:.7px}
.dt-buy{color:#d8b56a;font-weight:800}
.dt-sell{color:#ff737b;font-weight:800}
.dt-disclaimer{font-size:11px;color:#8fa1b5;line-height:1.6;margin:10px 2px}
@media(max-width:720px){
 .dt-terminal{width:100%;max-width:100%;margin:0}
 .dt-panel{padding:13px}
 .dt-grid{grid-template-columns:minmax(0,1fr);gap:10px}
 .dt-market-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
 .dt-chart-wrap{height:250px}
 .dt-heading{font-size:22px}
}
</style>

<div class="dt-terminal">
 <div class="dt-top">
  <div>
   <div class="dt-kicker">AKIRA FINANCE / TERMINAL</div>
   <div class="dt-heading">Marchés & portefeuille</div>
   <div class="dt-sub">Espace de suivi des actifs et opérations</div>
  </div>
  <div class="dt-live">● SYSTÈME DISPONIBLE</div>
 </div>

 <div class="dt-balance">
  <small>SOLDE DISPONIBLE</small>
  <strong>{{ "%.2f"|format(user.balance|float) }} USD</strong>
  <small>Solde 虚拟 non convertible et non 可提取</small>
 </div>

 <div class="dt-market-grid">
  {% for name, price in prices.items() %}
  <div class="dt-market">
   <strong>{{ name }}</strong>
   <div class="dt-price">{{ "%.4f"|format(price|float) }}</div>
   <small>Prix indicatif · USD</small>
  </div>
  {% endfor %}
 </div>

 <div class="dt-grid">
  <div>
   <section class="dt-panel">
    <div class="dt-chart-head">
     <div>
      <div class="dt-kicker">GRAPHIQUE DU MARCHÉ</div>
      <h3 id="dtChartTitle">BTC / USD</h3>
     </div>
     <select id="dtChartAsset" class="dt-select" onchange="dtSelectAsset(this.value)">
      {% for name, price in prices.items() %}
      <option value="{{ name }}">{{ name }}</option>
      {% endfor %}
     </select>
    </div>

    <div class="dt-periods">
     <button type="button" class="dt-period active" data-count="24">1H</button>
     <button type="button" class="dt-period" data-count="36">4H</button>
     <button type="button" class="dt-period" data-count="48">1J</button>
     <button type="button" class="dt-period" data-count="60">1S</button>
    </div>

    <div class="dt-chart-wrap">
     <canvas id="dtChart"></canvas>
    </div>
    <p class="dt-muted">Graphique généré localement à titre illustratif. Il ne représente pas les cotations du marché.</p>
   </section>

   <section class="dt-panel">
    <h3>Dernières opérations</h3>
    <div class="dt-history">
     <table>
      <thead>
       <tr><th>ACTIF</th><th>TYPE</th><th>QUANTITÉ</th><th>PRIX</th><th>VALEUR</th><th>DATE</th></tr>
      </thead>
      <tbody>
       {% for t in history %}
       <tr>
        <td><strong>{{ t.asset }}</strong></td>
        <td class="{{ 'dt-buy' if t.operation == 'buy' else 'dt-sell' }}">{{ 'ACHAT' if t.operation == 'buy' else 'VENTE' }}</td>
        <td>{{ "%.6f"|format(t.quantity|float) }}</td>
        <td>{{ "%.4f"|format(t.price|float) }}</td>
        <td>{{ "%.2f"|format(t.total|float) }} $</td>
        <td>{{ t.created_at }}</td>
       </tr>
       {% else %}
       <tr><td colspan="6" class="dt-muted">Aucune opération enregistrée.</td></tr>
       {% endfor %}
      </tbody>
     </table>
    </div>
   </section>
  </div>

  <div>
   <section class="dt-panel">
    <h3>Liste des marchés</h3>
    <div class="dt-asset-list">
     {% for name, price in prices.items() %}
     <button type="button" class="dt-asset {% if loop.first %}active{% endif %}" onclick="dtSelectAsset('{{ name }}')">
      <span><b>{{ name }}</b><small>Marché</small></span>
      <b>{{ "%.4f"|format(price|float) }} $</b>
     </button>
     {% endfor %}
    </div>
   </section>

   <section class="dt-panel">

    <h3>Trades quotidiens</h3>
    <p class="dt-muted">
     Chaque trade dure 60 secondes. Les crédits affichés sont fictifs.
    </p>

    <div class="dt-balance">
     <small>TRADES UTILISÉS AUJOURD'HUI</small>
     <strong>{{ used_today }} / {{ daily_limit }}</strong>
     <small>{{ referral_count }} filleul(s) personnel(s)</small>
    </div>

    <p class="dt-muted">
     Récompense fixe : +0,60 USD fictif par trade terminé.
     Bonus du parrain : +0,03 USD fictif.
    </p>

    <div class="dt-panel">
     <div class="dt-balance">
      <small>TEMPS RESTANT</small>
      <strong id="tradeTimer">01:00</strong>
     </div>

     <p id="tradeStatus" class="dt-notice">
      Prêt à commencer votre trade.
     </p>

     <div class="dt-actions">
      <button type="button" id="startTrade"
       {% if used_today >= daily_limit %}disabled{% endif %}>
       {% if used_today >= daily_limit %}
        LIMITE QUOTIDIENNE ATTEINTE
       {% else %}
        DÉMARRER UN TRADE
       {% endif %}
      </button>
     </div>
    </div>

    <input type="hidden" id="tradeCsrf" value="{{ csrf }}">


   </section>
  </div>
 </div>

<p class="dt-disclaimer">AKIRA FINANCE 是一个金融模拟平台。所有余额和操作均为虚拟内容，不可兑换现金或提现。显示的价格仅供参考。本平台不会执行任何真实金融交易。</p>
</div>

<script>
(function(){
 const canvas = document.getElementById("dtChart");
 if (!canvas) return;

 const ctx = canvas.getContext("2d");
 const assetSelect = document.getElementById("dtChartAsset");
 const title = document.getElementById("dtChartTitle");
 const prices = {{ prices|tojson }};

 let selectedAsset = assetSelect.value;
 let candleCount = 24;
 let candles = [];
 let pointerX = null;

 const info = document.createElement("div");
 info.style.cssText = "display:flex;flex-wrap:wrap;gap:8px 15px;padding:10px 0;color:#aebdce;font-size:11px;line-height:1.5";
 canvas.parentElement.insertBefore(info, canvas);

 function formatPrice(value) {
  return selectedAsset === "EUR/USD"
   ? value.toFixed(5)
   : value.toFixed(2);
 }

 function generateData() {
  let seed = Array.from(selectedAsset).reduce((a,c)=>a+c.charCodeAt(0),17);
  seed += candleCount * 13;

  function rnd() {
   seed = (seed * 9301 + 49297) % 233280;
   return seed / 233280;
  }

  let value = Number(prices[selectedAsset]) || 100;
  candles = [];

  for (let i=0; i<candleCount; i++) {
   const open = value;
   const volatility = Math.max(Math.abs(value)*0.009, 0.00001);
   const close = Math.max(0.000001, open+(rnd()-.49)*volatility*2);
   const high = Math.max(open,close)+rnd()*volatility*.6;
   const low = Math.max(0.000001,Math.min(open,close)-rnd()*volatility*.6);

   candles.push({
    open, close, high, low,
    volume: 15+rnd()*85
   });

   value = close;
  }
 }

 function updateInfo(c) {
  info.replaceChildren();

  [
   ["O",c.open],["H",c.high],["B",c.low],["C",c.close]
  ].forEach(([label,value])=>{
   const span=document.createElement("span");
   span.textContent=label+" "+formatPrice(value);
   span.style.color=label==="C" && c.close>=c.open ? "#d8b56a" :
                    label==="C" ? "#ff737b" : "#aebdce";
   info.appendChild(span);
  });
 }

 function draw() {
  const w=canvas.clientWidth;
  const h=canvas.clientHeight;
  if (!w || !h) return;

  const ratio=window.devicePixelRatio||1;
  canvas.width=Math.round(w*ratio);
  canvas.height=Math.round(h*ratio);
  ctx.setTransform(ratio,0,0,ratio,0,0);
  ctx.clearRect(0,0,w,h);

  const left=8;
  const right=w-62;
  const top=20;
  const bottom=h-67;
  const volumeTop=bottom+12;
  const volumeBottom=h-19;
  const chartHeight=bottom-top;

  const min=Math.min(...candles.map(c=>c.low));
  const max=Math.max(...candles.map(c=>c.high));
  const range=Math.max(max-min,0.000001);
  const y=v=>top+(max-v)/range*chartHeight;

  const step=(right-left)/candles.length;
  const candleWidth=Math.max(2,Math.min(12,step*.62));

  ctx.font="10px sans-serif";
  ctx.lineWidth=1;

  for(let i=0;i<=4;i++){
   const value=max-range*i/4;
   const gy=top+chartHeight*i/4;

   ctx.strokeStyle="#303846";
   ctx.beginPath();
   ctx.moveTo(left,gy);
   ctx.lineTo(right,gy);
   ctx.stroke();

   ctx.fillStyle="#91a2b5";
   ctx.fillText(formatPrice(value),right+5,gy+3);
  }

  const latest=candles[candles.length-1].close;
  const latestY=y(latest);

  ctx.save();
  ctx.setLineDash([4,4]);
  ctx.strokeStyle="#d8b56a";
  ctx.beginPath();
  ctx.moveTo(left,latestY);
  ctx.lineTo(right,latestY);
  ctx.stroke();
  ctx.restore();

  candles.forEach((c,i)=>{
   const x=left+i*step+step/2;
   const up=c.close>=c.open;
   const color=up?"#d8b56a":"#ff626b";

   ctx.strokeStyle=color;
   ctx.fillStyle=color;

   ctx.beginPath();
   ctx.moveTo(x,y(c.high));
   ctx.lineTo(x,y(c.low));
   ctx.stroke();

   const bodyTop=y(Math.max(c.open,c.close));
   const bodyBottom=y(Math.min(c.open,c.close));

   ctx.fillRect(
    x-candleWidth/2,
    bodyTop,
    candleWidth,
    Math.max(2,bodyBottom-bodyTop)
   );

   const barHeight=c.volume/100*(volumeBottom-volumeTop);
   ctx.globalAlpha=.48;
   ctx.fillRect(
    x-candleWidth/2,
    volumeBottom-barHeight,
    candleWidth,
    barHeight
   );
   ctx.globalAlpha=1;
  });

  ctx.fillStyle="#d8b56a";
  ctx.fillRect(right+2,latestY-8,57,16);
  ctx.fillStyle="#17130b";
  ctx.font="bold 9px sans-serif";
  ctx.fillText(formatPrice(latest),right+4,latestY+3);

  ctx.strokeStyle="#303846";
  ctx.beginPath();
  ctx.moveTo(left,volumeTop);
  ctx.lineTo(right,volumeTop);
  ctx.stroke();

  ctx.fillStyle="#91a2b5";
  ctx.font="10px sans-serif";
  ctx.fillText("VOLUME",left,h-3);

  ctx.fillText("DÉBUT",left,bottom+30);
  ctx.fillText("FIN",right-18,bottom+30);

  if(pointerX!==null){
   const index=Math.max(0,Math.min(candles.length-1,
    Math.floor((pointerX-left)/step)));
   const c=candles[index];
   const x=left+index*step+step/2;

   ctx.save();
   ctx.setLineDash([3,4]);
   ctx.strokeStyle="#aebdce";
   ctx.beginPath();
   ctx.moveTo(x,top);
   ctx.lineTo(x,volumeBottom);
   ctx.stroke();
   ctx.restore();

   updateInfo(c);
  } else {
   updateInfo(candles[candles.length-1]);
  }
 }

 function selectAsset(name) {
  if (!(name in prices)) return;
  selectedAsset=name;
  assetSelect.value=name;
  title.textContent=name+" / USD";
  pointerX=null;
  generateData();
  draw();

  document.querySelectorAll(".dt-asset").forEach(button=>{
   button.classList.toggle("active",button.textContent.includes(name));
  });
 }

 window.dtSelectAsset=selectAsset;

 assetSelect.addEventListener("change",()=>{
  selectAsset(assetSelect.value);
 });

 canvas.addEventListener("pointermove",event=>{
  const rect=canvas.getBoundingClientRect();
  pointerX=event.clientX-rect.left;
  draw();
 });

 canvas.addEventListener("pointerleave",()=>{
  pointerX=null;
  draw();
 });

 document.querySelectorAll(".dt-period").forEach(button=>{
  button.addEventListener("click",()=>{
   document.querySelectorAll(".dt-period").forEach(b=>b.classList.remove("active"));
   button.classList.add("active");
   candleCount=Number(button.dataset.count);
   pointerX=null;
   generateData();
   draw();
  });
 });

 generateData();
 draw();
 window.addEventListener("resize",draw);
})();
</script>

<script>
(function(){
 const button = document.getElementById("startTrade");
 const timer = document.getElementById("tradeTimer");
 const status = document.getElementById("tradeStatus");
 const csrf = document.getElementById("tradeCsrf");

 if(!button || !timer || !status || !csrf) return;

 let tradeId = null;
 let endsAt = null;
 let interval = null;
 let finishing = false;
 let finished = false;

 function postData(url, data){
  const body = new URLSearchParams(data);
  return fetch(url, {
   method:"POST",
   headers:{"Content-Type":"application/x-www-form-urlencoded"},
   body:body,
   credentials:"same-origin"
  }).then(response => response.json());
 }

 function abandon(){
  if(!tradeId || finishing || finished) return;

  const body = new URLSearchParams({
   csrf_token:csrf.value,
   trade_id:String(tradeId)
  });

  if(navigator.sendBeacon){
   navigator.sendBeacon(
    "/trading/abandon",
    new Blob([body.toString()], {
     type:"application/x-www-form-urlencoded"
    })
   );
  }
 }

 function showTime(){
  const remaining = Math.max(
   0, Math.ceil(endsAt - Date.now()/1000)
  );

  const minutes = Math.floor(remaining/60);
  const seconds = remaining%60;

  timer.textContent =
   String(minutes).padStart(2,"0") + ":" +
   String(seconds).padStart(2,"0");

  if(remaining <= 0){
   clearInterval(interval);
   completeTrade();
  }
 }

 async function completeTrade(){
  if(finishing || finished || !tradeId) return;

  finishing = true;
  status.textContent = "Validation du trade...";

  try{
   const result = await postData("/trading/finish", {
    csrf_token:csrf.value,
    trade_id:String(tradeId)
   });

   if(!result.ok){
    status.textContent = result.message || "Validation impossible.";
    finishing = false;
    return;
   }

   finished = true;
   tradeId = null;
   timer.textContent = "00:00";
   status.textContent =
    "Trade terminé : +0,60 USD fictif. Rechargez la page pour voir votre solde.";
   button.disabled = true;
   button.textContent = "TRADE TERMINÉ";
  }catch(error){
   status.textContent =
    "Erreur de connexion. Aucun crédit n'est confirmé.";
   finishing = false;
  }
 }

 button.addEventListener("click", async function(){
  if(tradeId || button.disabled) return;

  button.disabled = true;
  status.textContent = "Démarrage du trade...";

  try{
   const result = await postData("/trading/start", {
    csrf_token:csrf.value
   });

   if(!result.ok){
    status.textContent = result.message || "Démarrage impossible.";
    button.textContent = "INDISPONIBLE";
    return;
   }

   tradeId = result.trade_id;
   endsAt = result.ends_at;
   finishing = false;
   finished = false;

   status.textContent =
    "Trade en cours. Ne quittez pas cette page.";
   button.textContent = "TRADE EN COURS";

   showTime();
   interval = setInterval(showTime, 250);
  }catch(error){
   status.textContent = "Erreur de connexion au serveur.";
   button.disabled = false;
  }
 });

 window.addEventListener("pagehide", abandon);

 document.addEventListener("visibilitychange", function(){
  if(document.visibilityState === "hidden"){
   abandon();
  }
 });
})();
</script>

"""


INVITE = """
<h1>Programme de parrainage</h1>
<p class="muted">Partage ton code d'invitation avec tes amis.</p>
<div class="card">
 <p>Ton code personnel</p>
 <div class="big yellow">{{ code }}</div>
 <p class="muted">Lien d'invitation</p>
 <input id="refLink" value="{{ link }}" readonly>
 <button onclick="copyLink()">COPIER LE LIEN</button>
 <p id="copyMsg" class="green"></p>
</div>
<div class="grid">
 <div class="card">
  <p class="muted">Inscriptions parrainées</p>
  <div class="big">{{ referrals|length }}</div>
 </div>
</div>
<h2>Mes invitations</h2>
<div class="card">
 {% for person in referrals %}
 <p>{{ person.username }} — membre #{{ person.id }}</p>
 {% else %}
 <p class="muted">Aucune inscription issue de ton code pour le moment.</p>
 {% endfor %}
</div>
<script>
function copyLink(){
 const field=document.getElementById("refLink");
 field.select();field.setSelectionRange(0,99999);
 navigator.clipboard.writeText(field.value)
 .then(()=>document.getElementById("copyMsg").textContent="Lien copié.");
}
</script>
"""

ACCOUNT = """
<style>
.account-page{max-width:850px;margin:auto;padding-bottom:25px}
.account-top{display:flex;align-items:center;gap:15px;padding:20px;
background:linear-gradient(130deg,#172c35,#171e28);
border:1px solid #303846;border-radius:18px}
.account-avatar{width:65px;height:65px;border-radius:50%;
background:#211e18;display:grid;place-items:center;
font-size:27px;color:#d8b56a;font-weight:bold;flex-shrink:0}
.account-id{font-size:12px;color:#8fa1b5;margin-top:7px}
.account-status{display:inline-block;padding:5px 9px;
border-radius:20px;background:#29251d;color:#d8b56a;font-size:11px}
.account-balance{background:linear-gradient(120deg,#211e18,#171e28);
border:1px solid #665638;border-radius:18px;padding:23px;margin-top:16px}
.account-balance .amount{font-size:34px;font-weight:bold;
color:#d8b56a;margin:14px 0}
.account-label{font-size:12px;color:#b5b2aa}
.account-grid{display:grid;grid-template-columns:repeat(2,1fr);
gap:12px;margin:17px 0}
.account-stat{background:#171e28;border:1px solid #303846;
border-radius:13px;padding:17px}
.account-stat .symbol{font-size:22px}
.account-stat strong{display:block;margin-top:10px;font-size:17px}
.account-stat small{color:#8fa1b5}
.account-section{font-size:17px;margin:25px 0 13px}
.account-menu{display:grid;grid-template-columns:repeat(2,1fr);gap:11px}
.account-menu a{background:#171e28;border:1px solid #303846;
border-radius:12px;padding:16px 12px;text-decoration:none;
color:#f1f5f9;display:block}
.account-menu a span{font-size:22px;display:block;margin-bottom:9px}
.account-menu small{color:#8fa1b5}
.account-form{background:#171e28;border:1px solid #303846;
border-radius:15px;padding:19px;margin-top:15px}
.account-bottom{display:grid;grid-template-columns:repeat(4,1fr);
gap:5px;background:#171e28;border:1px solid #303846;
border-radius:13px;padding:12px 5px;margin-top:25px;text-align:center}
.account-bottom a{text-decoration:none;color:#8fa1b5;font-size:11px}
.account-bottom span{display:block;font-size:20px;margin-bottom:5px}
.account-bottom a.current{color:#d8b56a}
@media(max-width:480px){
.account-page{padding-bottom:15px}
.account-top{padding:15px}
.account-balance .amount{font-size:29px}
.account-grid{gap:9px}
.account-stat{padding:13px}
.account-menu{gap:9px}
.account-bottom{position:sticky;bottom:5px;z-index:5;
box-shadow:0 0 15px #0008}
}
</style>

<div class="account-page">

 <div class="account-top">
  <div class="account-avatar">
   {{ user.username[:1]|upper }}
  </div>
  <div style="min-width:0">
   <h2 style="margin:0 0 7px">{{ user.username }}</h2>
   <div class="muted" style="font-size:12px;overflow-wrap:anywhere">
    {{ user.email if user.auth_method == 'email' else user.phone }}
   </div>
   <div class="account-id">ID MEMBRE : #{{ user.id }}</div>
   <div style="margin-top:9px">
    <span class="account-status">● Compte actif</span>
   </div>
  </div>
 </div>

 <div class="account-balance">
  <div class="account-label">SOLDE DU COMPTE</div>
  <div class="amount">
   ${{ "%.2f"|format(user.balance) }}
  </div>
  <div class="account-label">
   Portefeuille · USDT
  </div>
 </div>

 <h2 class="account-section">Vue d'ensemble</h2>

 <div class="account-grid">
  <div class="account-stat">
   <span class="symbol">💰</span>
   <strong>${{ "%.2f"|format(user.balance) }}</strong>
   <small>Solde du compte</small>
  </div>
  <div class="account-stat">
   <span class="symbol">🆔</span>
   <strong>#{{ user.id }}</strong>
   <small>Identifiant membre</small>
  </div>
  <div class="account-stat">
   <span class="symbol">📊</span>
   <strong>Interne</strong>
   <small>Type de portefeuille</small>
  </div>
  <div class="account-stat">
   <span class="symbol">🛡️</span>
   <strong>Protégé</strong>
   <small>Session sécurisée</small>
  </div>
 </div>

 <h2 class="account-section">Services du compte</h2>

 <div class="account-menu">
  <a href="/trading">
   <span>📈</span>
   Trading
   <small>Marchés suivis</small>
  </a>
  <a href="/inviter">
   <span>👥</span>
   Parrainage
   <small>Inviter des membres</small>
  </a>
  <a href="/profil">
   <span>👤</span>
   Mon profil
   <small>Modifier mes informations</small>
  </a>
  <a href="/securite">
   <span>🔐</span>
   Sécurité
   <small>Gestion du compte</small>
  </a>
 </div>

 <h2 class="account-section" id="profil">
  Informations personnelles
 </h2>

 <div class="account-form">
  {% if message %}
   <div class="notice">{{ message }}</div>
  {% endif %}

  <form method="POST">
   <input type="hidden" name="csrf_token" value="{{ csrf }}">

   <label>Nom d'utilisateur</label>
   <input name="username" value="{{ user.username }}"
    required maxlength="40">

   <label>Méthode d'identification</label>
   <input value="{{ 'Adresse e-mail' if user.auth_method == 'email' else 'Téléphone fictif de test' }}" readonly>

   <label>Identifiant du compte</label>
   <input value="{{ user.email if user.auth_method == 'email' else user.phone }}" readonly>

   <button type="submit" style="width:100%">
    ENREGISTRER LES MODIFICATIONS
   </button>
  </form>
 </div>

 <h2 class="account-section" id="securite">Sécurité</h2>

 <div class="account-form">
  <p>🔒 Mot de passe protégé par hachage.</p>
  <p class="muted" style="font-size:12px">
   Ne partage jamais ton mot de passe.
  </p>
  <form method="POST" action="/deconnexion">
   <input type="hidden" name="csrf_token" value="{{ csrf }}">
   <button class="danger" style="width:100%">
    SE DÉCONNECTER
   </button>
  </form>
 </div>

 <div class="account-bottom">
  <a href="/"><span>⌂</span>Accueil</a>
  <a href="/trading"><span>📈</span>Trading</a>
  <a href="/inviter"><span>♧</span>Inviter</a>
  <a href="/compte" class="current"><span>●</span>Compte</a>
 </div>

</div>
"""

AUTH = """
<div class="card" style="max-width:480px;margin:30px auto">
 <h1>{{ heading }}</h1>
 {% if message %}<div class="notice error">{{ message }}</div>{% endif %}
 <form method="POST">
  <input type="hidden" name="csrf_token" value="{{ csrf }}">

  {% if register %}
  <label>Nom complet</label>
  <input name="username" type="text"
   placeholder="Ton nom complet"
   required maxlength="40" autocomplete="name">

  <input type="hidden" name="auth_method" value="phone">
  <label>Numéro de téléphone</label>
  <input name="identifier" type="tel"
   placeholder="+224 6XX XX XX XX"
   required maxlength="20" autocomplete="tel">
  {% else %}
  <label>Méthode d'identification</label>
  <select name="auth_method" required>
   <option value="email">Adresse e-mail</option>
   <option value="phone">Téléphone</option>
  </select>
  <label>Identifiant</label>
  <input name="identifier" type="text"
   placeholder="E-mail ou numéro de téléphone"
   required maxlength="254">
  {% endif %}

  <label>Mot de passe</label>
  <input name="password" type="password"
   {% if register %}minlength="8"{% endif %}
   required autocomplete="{% if register %}new-password{% else %}current-password{% endif %}">

  {% if register %}
  <label>Confirmer le mot de passe</label>
  <input name="password_confirm" type="password"
   minlength="8" required autocomplete="new-password">
  <input type="hidden" name="ref" value="{{ ref }}">
  {% endif %}

  <button type="submit">{{ heading }}</button>
 </form>

 <p>
 {% if register %}
 Déjà inscrit ? <a href="/connexion">Connexion</a>
 {% else %}
 Nouveau membre ? <a href="/inscription">Créer un compte</a>
 {% endif %}
 </p>
</div>
"""


@app.before_request
def prepare_csrf():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)


@app.route("/")
def home():
    if "user_id" not in session:
        return redirect("/connexion")

    user = current_user()
    if not user:
        return redirect("/connexion")

    with connect_db() as db:
        count = db.execute(
            "SELECT COUNT(*) FROM transactions WHERE user_id=?",
            (user["id"],)
        ).fetchone()[0]

        recent_transactions = db.execute(
            """SELECT asset, operation, quantity, price, total, created_at
               FROM transactions
               WHERE user_id=?
               ORDER BY id DESC LIMIT 5""",
            (user["id"],)
        ).fetchall()

        announcements = db.execute(
            "SELECT * FROM announcements ORDER BY id DESC LIMIT 5"
        ).fetchall()

        notifications = db.execute(
            """SELECT * FROM notifications
               WHERE user_id=? ORDER BY id DESC LIMIT 5""",
            (user["id"],)
        ).fetchall()

    return page(
        "Accueil", HOME,
        user=user,
        count=count,
        prices=PRICES,
        announcements=announcements,
        notifications=notifications,
        recent_transactions=recent_transactions
    )


def normalize_phone(value):
    value = (value or "").strip()
    digits = re.sub(r"\D", "", value)

    if len(digits) == 9:
        return "+224" + digits

    if len(digits) == 12 and digits.startswith("224"):
        return "+" + digits

    if value.startswith("+") and re.fullmatch(r"\+[1-9][0-9]{7,14}", "+" + digits):
        return "+" + digits

    return None


@app.route("/inscription", methods=["GET", "POST"])
def inscription():
    message = ""
    ref = request.args.get("ref", "").strip().upper()

    if request.method == "POST":
        if not csrf_ok():
            message = "Session expirée. Recharge la page et réessaie."
        else:
            username = request.form.get("username", "").strip()
            identifier = request.form.get("identifier", "")
            phone = normalize_phone(identifier)
            password = request.form.get("password", "")
            password_confirm = request.form.get("password_confirm", "")
            ref = request.form.get("ref", "").strip().upper()

            if not username or len(username) > 40:
                message = "Entre un nom valide."
            elif not phone:
                message = "Entre un numéro valide, par exemple +224 6XX XX XX XX."
            elif len(password) < 8:
                message = "Le mot de passe doit contenir au moins 8 caractères."
            elif password != password_confirm:
                message = "Les deux mots de passe ne correspondent pas."
            else:
                try:
                    with connect_db() as db:
                        cursor = db.execute("""
                            INSERT INTO users(
                                username, email, phone, auth_method,
                                password, balance
                            )
                            VALUES(?, NULL, ?, 'phone', ?, 1.0)
                        """, (
                            username,
                            phone,
                            generate_password_hash(password)
                        ))

                        new_id = cursor.lastrowid
                        referred_by = None

                        if ref:
                            sponsor = db.execute("""
                                SELECT user_id FROM profiles
                                WHERE referral_code=?
                            """, (ref,)).fetchone()

                            if sponsor and sponsor["user_id"] != new_id:
                                referred_by = sponsor["user_id"]

                        code = secrets.token_hex(6).upper()

                        db.execute("""
                            INSERT INTO profiles(
                                user_id, referral_code, referred_by
                            )
                            VALUES(?,?,?)
                        """, (new_id, code, referred_by))

                        db.execute("""
                            INSERT INTO notifications(
                                user_id, title, content
                            )
                            VALUES(?,?,?)
                        """, (
                            new_id,
                            "Bienvenue sur AKIRA FINANCE",
                            "Votre compte de démonstration a été créé avec succès. Votre solde est virtuel et sans valeur monétaire réelle."
                        ))

                    session.clear()
                    session["user_id"] = new_id
                    session["csrf_token"] = secrets.token_urlsafe(32)
                    return redirect("/")

                except sqlite3.IntegrityError:
                    message = "Ce numéro de téléphone possède déjà un compte."
                except sqlite3.Error:
                    app.logger.exception("Erreur SQLite pendant l'inscription")
                    message = "Impossible de créer le compte actuellement. Réessaie plus tard."

    return page(
        "Inscription", AUTH,
        heading="Créer un compte",
        message=message,
        register=True,
        ref=ref
    )


@app.route("/connexion", methods=["GET", "POST"])
def connexion():
    message = "Ton compte a été créé. Tu peux maintenant te connecter." if request.args.get("inscription") == "ok" else ""

    if request.method == "POST":
        if not csrf_ok():
            abort(400)

        auth_method = request.form.get("auth_method", "")
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "")
        if auth_method == "email":
            identifier = identifier.lower()
            normalized_identifier = identifier
        elif auth_method == "phone":
            if re.fullmatch(r"TEST-[0-9]{6,12}", identifier.upper()):
                normalized_identifier = identifier.upper()
            else:
                normalized_identifier = normalize_phone(identifier) or identifier
        else:
            normalized_identifier = identifier.casefold()

        attempt_key = login_attempt_key(auth_method, normalized_identifier)
        locked = login_is_locked(attempt_key)

        user = None

        if not locked and auth_method == "email":
            identifier = identifier.lower()
            if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", identifier):
                with connect_db() as db:
                    user = db.execute("""
                        SELECT * FROM users
                        WHERE auth_method='email' AND email=?
                    """, (identifier,)).fetchone()

        elif not locked and auth_method == "phone":
            if re.fullmatch(r"TEST-[0-9]{6,12}", identifier.upper()):
                phone = identifier.upper()
            else:
                phone = normalize_phone(identifier)

            if phone:
                with connect_db() as db:
                    user = db.execute("""
                        SELECT * FROM users
                        WHERE auth_method='phone' AND phone=?
                    """, (phone,)).fetchone()

        if locked:
            message = "Trop de tentatives. Réessaie dans quelques minutes."
        elif user and check_password_hash(user["password"], password):
            if user["is_suspended"]:
                message = "Ce compte est temporairement suspendu."
            else:
                with connect_db() as db:
                    db.execute("""
                        UPDATE users
                        SET last_login=CURRENT_TIMESTAMP,
                            login_count=COALESCE(login_count, 0)+1
                        WHERE id=?
                    """, (user["id"],))

                clear_login_failures(attempt_key)
                session.clear()
                session["user_id"] = user["id"]
                session["csrf_token"] = secrets.token_urlsafe(32)
                return redirect("/")
        else:
            record_login_failure(attempt_key)
            message = "Identifiant, méthode ou mot de passe incorrect."

    return page(
        "Connexion", AUTH,
        heading="Connexion", message=message,
        register=False, ref=""
    )



@app.route("/trading")
def trading():
    result = require_login()
    if result:
        return result

    user = current_user()
    if not user:
        return redirect("/connexion")

    today = date.today().isoformat()

    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")

        # Tout trade encore actif à la réouverture est abandonné.
        db.execute("""
            UPDATE simulated_trades
            SET status='abandoned'
            WHERE user_id=? AND status='running'
        """, (user["id"],))

        referral_count = db.execute("""
            SELECT COUNT(*) FROM profiles WHERE referred_by=?
        """, (user["id"],)).fetchone()[0]

        if referral_count >= 20:
            daily_limit = 3
        elif referral_count >= 10:
            daily_limit = 2
        else:
            daily_limit = 1

        used_today = db.execute("""
            SELECT COUNT(*) FROM simulated_trades
            WHERE user_id=? AND participation_date=?
        """, (user["id"], today)).fetchone()[0]

        reward_history = db.execute("""
            SELECT amount, created_at
            FROM simulated_trades
            WHERE user_id=? AND status='completed'
            ORDER BY id DESC LIMIT 20
        """, (user["id"],)).fetchall()

        history = db.execute("""
            SELECT * FROM transactions
            WHERE user_id=?
            ORDER BY id DESC LIMIT 20
        """, (user["id"],)).fetchall()

    return page(
        "Trading", TRADING, user=current_user(),
        prices=PRICES, history=history, message="",
        referral_count=referral_count,
        daily_limit=daily_limit,
        used_today=used_today,
        reward_history=reward_history
    )


@app.route("/trading/start", methods=["POST"])
def start_simulated_trade():
    result = require_login()
    if result:
        return jsonify(ok=False, message="Connexion requise."), 401

    user = current_user()
    if not user:
        return jsonify(ok=False, message="Compte indisponible."), 401

    if not csrf_ok():
        abort(400)

    today = date.today().isoformat()

    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")

        balance_row = db.execute(
            "SELECT balance FROM users WHERE id=?",
            (user["id"],)
        ).fetchone()

        if not balance_row or float(balance_row["balance"]) < 5.00:
            return jsonify(
                ok=False,
                message="Solde insuffisant. Il faut au moins 5 USD virtuels pour commencer. Envoyez une demande à l'administrateur."
            ), 403

        referral_count = db.execute("""
            SELECT COUNT(*) FROM profiles WHERE referred_by=?
        """, (user["id"],)).fetchone()[0]

        if referral_count >= 20:
            daily_limit = 3
        elif referral_count >= 10:
            daily_limit = 2
        else:
            daily_limit = 1

        active = db.execute("""
            SELECT id FROM simulated_trades
            WHERE user_id=? AND status='running'
        """, (user["id"],)).fetchone()

        if active:
            return jsonify(
                ok=False,
                message="Un trade est déjà en cours."
            ), 409

        used = db.execute("""
            SELECT COUNT(*) FROM simulated_trades
            WHERE user_id=? AND participation_date=?
        """, (user["id"], today)).fetchone()[0]

        if used >= daily_limit:
            return jsonify(
                ok=False,
                message="Limite quotidienne atteinte."
            ), 409

        profile = db.execute("""
            SELECT referred_by FROM profiles WHERE user_id=?
        """, (user["id"],)).fetchone()

        referrer_id = profile["referred_by"] if profile else None
        if referrer_id == user["id"]:
            referrer_id = None

        now = int(datetime.now().timestamp())
        ends_at = now + 60
        next_number = used + 1

        cursor = db.execute("""
            INSERT INTO simulated_trades(
                user_id, referrer_id, participation_date,
                participation_no, started_at, ends_at,
                amount, referral_bonus
            ) VALUES(?,?,?,?,?,?,?,?)
        """, (
            user["id"], referrer_id, today,
            next_number, now, ends_at,
            0.60, 0.03 if referrer_id else 0
        ))

        return jsonify(
            ok=True,
            trade_id=cursor.lastrowid,
            ends_at=ends_at,
            seconds=60
        )


@app.route("/trading/finish", methods=["POST"])
def finish_simulated_trade():
    result = require_login()
    if result:
        return jsonify(ok=False, message="Connexion requise."), 401

    user = current_user()
    if not user:
        return jsonify(ok=False, message="Compte indisponible."), 401

    if not csrf_ok():
        abort(400)

    try:
        trade_id = int(request.form.get("trade_id", "0"))
    except (ValueError, TypeError):
        abort(400)

    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")

        trade = db.execute("""
            SELECT * FROM simulated_trades
            WHERE id=? AND user_id=?
        """, (trade_id, user["id"])).fetchone()

        if not trade or trade["status"] != "running":
            return jsonify(
                ok=False,
                message="Trade introuvable ou déjà terminé."
            ), 409

        now = int(datetime.now().timestamp())

        if now < trade["ends_at"]:
            return jsonify(
                ok=False,
                message="Le chronomètre n'est pas terminé.",
                remaining=trade["ends_at"] - now
            ), 400

        updated = db.execute("""
            UPDATE simulated_trades
            SET status='completed', completed_at=?
            WHERE id=? AND user_id=? AND status='running'
        """, (now, trade_id, user["id"]))

        if updated.rowcount != 1:
            return jsonify(
                ok=False,
                message="Ce trade a déjà été traité."
            ), 409

        db.execute("""
            UPDATE users SET balance=balance+?
            WHERE id=?
        """, (0.60, user["id"]))

        bonus = 0.0
        if trade["referrer_id"]:
            bonus = 0.03
            db.execute("""
                UPDATE users SET balance=balance+?
                WHERE id=?
            """, (bonus, trade["referrer_id"]))

        return jsonify(
            ok=True,
            reward=0.60,
            referral_bonus=bonus,
            message="Trade terminé : +0,60 USD fictif."
        )


@app.route("/trading/abandon", methods=["POST"])
def abandon_simulated_trade():
    result = require_login()
    if result:
        return jsonify(ok=False), 401

    user = current_user()
    if not user:
        return jsonify(ok=False), 401

    if not csrf_ok():
        abort(400)

    try:
        trade_id = int(request.form.get("trade_id", "0"))
    except (ValueError, TypeError):
        abort(400)

    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            UPDATE simulated_trades
            SET status='abandoned'
            WHERE id=? AND user_id=? AND status='running'
        """, (trade_id, user["id"]))

    return jsonify(ok=True)


@app.route("/inviter")
def inviter():
    result = require_login()
    if result:
        return result

    user = current_user()

    with connect_db() as db:
        profile = db.execute(
            "SELECT * FROM profiles WHERE user_id=?",
            (user["id"],)
        ).fetchone()

        referrals = db.execute("""
            SELECT u.id,u.username
            FROM users u
            JOIN profiles p ON p.user_id=u.id
            WHERE p.referred_by=?
        """, (user["id"],)).fetchall()

    link = request.host_url.rstrip("/") + "/inscription?ref=" + profile["referral_code"]

    return page(
        "Inviter", INVITE,
        code=profile["referral_code"],
        link=link, referrals=referrals
    )



WITHDRAWAL = """
<h1>Demande de retrait virtuelle</h1>
<p class="muted">Gestion de vos demandes de retrait simulées.</p>

<div class="grid">
 <div class="card">
  <h2>🟠 Orange Money</h2>
 </div>
 <div class="card">
  <h2>🔵 PayPal</h2>
 </div>
 <div class="card">
  <h2>📱 Mobile Money</h2>
 </div>
 <div class="card">
  <h2>💳 Autres moyens</h2>
 </div>
</div>

<div class="card">
 <h2>Soumettre une demande</h2>
 <p class="muted">
  Les soldes affichés sont virtuels.
  Aucune somme réelle ne sera envoyée ou reçue.
 </p>
 <form method="POST">
  <input type="hidden" name="csrf_token" value="{{ csrf }}">

  <label>Choisir un moyen de paiement</label>
  <select name="method" required>
   <option value="">Sélectionner un moyen</option>
   <option>Orange Money</option>
   <option>PayPal</option>
   <option>Mobile Money</option>
   <option>Autres</option>
  </select>

  <label>Indicatif téléphonique</label>
  <select name="phone_country_code" required>
   <option value="+224">+224 (Guinée)</option>
  </select>

  <label>Numéro de téléphone de test</label>
  <input type="text" name="phone_number"
         placeholder="9 chiffres fictifs"
         pattern="[0-9]{9}" maxlength="9" required>
  <small class="muted">
   Utilisez uniquement un numéro fictif pour cette simulation.
  </small>

  <label>Montant demandé (USD virtuels)</label>
  <input type="number" name="amount" min="50" max="1000"
         step="0.01" placeholder="Montant en USD" required>

  <button type="submit">Soumettre la demande simulée</button>
 </form>
 {% if message %}
 <div class="notice">{{ message }}</div>
 {% endif %}
</div>

<div class="card">
 <h2>Historique de mes demandes</h2>
 {% if history %}
 <div class="table-wrap">
  <table>
   <tr>
    <th>Moyen de paiement</th>
    <th>Indicatif</th>
    <th>Téléphone</th>
    <th>Montant virtuel</th>
    <th>Date</th>
    <th>Statut</th>
   </tr>
   {% for item in history %}
   <tr>
    <td>{{ item.method }}</td>
    <td>{{ item.phone_country_code or "—" }}</td>
    <td>{{ item.phone_number or "—" }}</td>
    <td>${{ "%.2f"|format(item.amount) }}</td>
    <td>{{ item.created_at }}</td>
    <td>{{ item.status }}</td>
   </tr>
   {% endfor %}
  </table>
 </div>
 {% else %}
 <p class="muted">Vous n'avez encore aucune demande.</p>
 {% endif %}
</div>
"""

@app.route("/retrait", methods=["GET", "POST"])
def retrait():
    result = require_login()
    if result:
        return result

    user = current_user()
    if not user:
        return redirect("/connexion")

    message = ""

    # Migration automatique des colonnes de téléphone
    with connect_db() as db:
        cols = [r[1] for r in db.execute(
            "PRAGMA table_info(withdrawal_demo)"
        )]
        if "phone_country_code" not in cols:
            db.execute(
                "ALTER TABLE withdrawal_demo ADD COLUMN phone_country_code TEXT"
            )
        if "phone_number" not in cols:
            db.execute(
                "ALTER TABLE withdrawal_demo ADD COLUMN phone_number TEXT"
            )

    if request.method == "POST":
        if not csrf_ok():
            abort(400)

        method = request.form.get("method", "")
        phone_country_code = request.form.get(
            "phone_country_code", ""
        ).strip()
        phone_number = request.form.get("phone_number", "").strip()

        allowed = [
            "Orange Money", "PayPal",
            "Mobile Money", "Autres"
        ]

        try:
            amount = float(request.form.get("amount", ""))
        except (ValueError, TypeError):
            amount = 0

        if method not in allowed:
            message = "支付方式无效。"
        elif phone_country_code != "+224":
            message = "请选择有效的测试电话区号。"
        elif not re.fullmatch(r"[0-9]{9}", phone_number):
            message = "请输入9位数字的虚拟测试号码。"
        elif not 50 <= amount <= 1000:
            message = "金额必须在50至1,000美元之间。"
        else:
            with connect_db() as db:
                account = db.execute(
                    "SELECT balance FROM users WHERE id=?",
                    (user["id"],)
                ).fetchone()

                balance = float(account["balance"] or 0) if account else 0

                if balance < 50:
                    message = "账户余额不足50美元，无法提交申请。"
                elif amount > balance:
                    message = "申请金额超过账户可用余额。"
                else:
                    db.execute("""
                        INSERT INTO withdrawal_demo
                        (user_id, method, amount, phone_country_code,
                         phone_number, status)
                        VALUES (?, ?, ?, ?, ?, 'En attente')
                    """, (
                        user["id"], method, amount,
                        phone_country_code, phone_number
                    ))
                    return redirect("/retrait?success=1")

    if request.args.get("success") == "1":
        message = (
            "申请已成功记录。此记录仅用于模拟，"
            "不会进行任何真实付款或资金转账。"
        )

    with connect_db() as db:
        history = db.execute("""
            SELECT method, amount, status, created_at,
                   phone_country_code, phone_number
            FROM withdrawal_demo
            WHERE user_id=?
            ORDER BY id DESC
        """, (user["id"],)).fetchall()

    return page(
        "Retrait", WITHDRAWAL,
        message=message, history=history
    )


@app.route("/compte", methods=["GET", "POST"])
def compte():
    result = require_login()
    if result:
        return result

    user = current_user()
    if not user:
        return redirect("/connexion")

    message = ""

    if request.method == "POST":
        if not csrf_ok():
            abort(400)

        username = request.form.get("username", "").strip()

        if not username or len(username) > 40:
            message = "Nom invalide."
        else:
            with connect_db() as db:
                db.execute(
                    "UPDATE users SET username=? WHERE id=?",
                    (username, user["id"])
                )
            message = "Nom mis à jour."

    user = current_user()

    return page(
        "Mon compte", ACCOUNT,
        user=user, message=message
    )


@app.route("/profil", methods=["GET", "POST"])
def profil():
    result = require_login()
    if result:
        return result

    user = current_user()
    if not user:
        return redirect("/connexion")

    message = ""

    if request.method == "POST":
        if not csrf_ok():
            abort(400)

        username = request.form.get("username", "").strip()

        if not username or len(username) > 40:
            message = "Nom invalide."
        else:
            with connect_db() as db:
                db.execute(
                    "UPDATE users SET username=? WHERE id=?",
                    (username, user["id"])
                )
            message = "Nom mis à jour."

        user = current_user()

    template = """
    <h1>Mon profil</h1>
    <p class="muted">Gérer tes informations personnelles.</p>
    <div class="card">
      {% if message %}<div class="notice">{{ message }}</div>{% endif %}
      <form method="POST">
        <input type="hidden" name="csrf_token" value="{{ csrf }}">
        <label>Nom d'utilisateur</label>
        <input name="username" value="{{ user.username }}" required maxlength="40">

        <label>Méthode d'identification</label>
        <input value="{{ 'Adresse e-mail' if user.auth_method == 'email' else 'Téléphone fictif de test' }}" readonly>

        <label>Identifiant du compte</label>
        <input value="{{ user.email if user.auth_method == 'email' else user.phone }}" readonly>

        <button type="submit">ENREGISTRER</button>
      </form>
    </div>
    <a class="btn" href="/compte">RETOUR À MON COMPTE</a>
    """
    return page("Mon profil", template, user=user, message=message)


@app.route("/securite")
def securite():
    result = require_login()
    if result:
        return result

    user = current_user()
    if not user:
        return redirect("/connexion")

    template = """
    <h1>Sécurité du compte</h1>
    <p class="muted">Informations sur la protection de ton compte.</p>
    <div class="card">
      <h3>🔒 Mot de passe</h3>
      <p>Ton mot de passe est protégé par hachage.</p>
      <h3>🛡️ Session</h3>
      <p>Tu es connecté avec ton compte membre #{{ user.id }}.</p>
      <p class="muted">Ne partage jamais ton mot de passe.</p>
    </div>
    <div class="card">
      <form method="POST" action="/deconnexion">
        <input type="hidden" name="csrf_token" value="{{ csrf }}">
        <button class="danger" type="submit">SE DÉCONNECTER</button>
      </form>
    </div>
    <a class="btn" href="/compte">RETOUR À MON COMPTE</a>
    """
    return page("Sécurité", template, user=user)


@app.route("/deconnexion", methods=["POST"])
def deconnexion():
    if not csrf_ok():
        abort(400)

    session.clear()
    return redirect("/connexion")


ADMIN = """
<h1>Administration</h1>
<p class="muted">Gestion réservée aux administrateurs autorisés.</p>

<div class="grid">
 <div class="card">
  <p class="muted">Membres inscrits</p>
  <div class="big">{{ total }}</div>
 </div>
</div>

<div class="card">
 <h2>Publier une annonce</h2>
 <form method="POST">
  <input type="hidden" name="csrf_token" value="{{ csrf }}">
  <input name="title" placeholder="Titre de l'annonce" required>
  <input name="content" placeholder="Contenu de l'annonce" required>
  <button name="action" value="announce">PUBLIER</button>
 </form>
</div>

<div class="card">
 <h2>🔔 Envoyer une notification</h2>
 <p class="muted">Diffuser un message à tous les membres actifs.</p>
 <form method="POST">
  <input type="hidden" name="csrf_token" value="{{ csrf }}">
  <input type="hidden" name="action" value="notify_all">
  <label>Titre de la notification</label>
  <input name="notification_title" maxlength="100"
         placeholder="Titre du message" required>
  <label>Contenu du message</label>
  <textarea name="notification_content" maxlength="1000"
            placeholder="Écrivez votre message..." required></textarea>
  <button type="submit"
          onclick="return confirm('Envoyer cette notification à tous les membres actifs ?')">
   ENVOYER À TOUS LES MEMBRES
  </button>
 </form>
</div>

<div class="card">
 <h2>Créditer un compte</h2>
 <p class="muted">Crédit de 模拟 : non convertible et non 可提取.</p>
 <form method="POST">
  <input type="hidden" name="csrf_token" value="{{ csrf }}">
  <input type="hidden" name="action" value="credit">
  <label>Membre bénéficiaire</label>
  <select name="target" required>
   <option value="">Choisir un membre</option>
   {% for m in members %}
   <option value="{{ m.id }}">{{ m.username }} — {{ m.login_identifier }} — Solde : {{ "%.2f"|format(m.balance) }}</option>
   {% endfor %}
  </select>
  <label>Montant 虚拟 à ajouter</label>
  <input type="number" name="amount" min="0.01" max="1000000" step="0.01" required>
  <label>Motif</label>
  <input name="reason" maxlength="200" placeholder="Bonus de 模拟" required>
  <button type="submit">CRÉDITER LE COMPTE</button>
 </form>
</div>

<div class="card">
 <h2>Rechercher un membre</h2>
 <form method="GET">
  <input name="q" placeholder="Nom, e-mail ou identifiant de test" value="{{ q }}">
  <button>RECHERCHER</button>
 </form>
 <div class="table-wrap">
 <table>
 <tr><th>ID</th><th>Nom</th><th>Identifiant</th><th>Inscription</th><th>Solde 虚拟</th><th>Dernière connexion</th><th>Connexions</th><th>État</th><th>Action</th></tr>
 {% for u in users %}
 <tr>
  <td>{{ u.id }}</td><td>{{ u.username }}</td><td>{{ u.login_identifier }}</td><td>{{ u.created_at or "Date inconnue" }}</td><td>{{ "%.2f"|format(u.balance) }}</td><td>{{ u.last_login or "Jamais" }}</td><td>{{ u.login_count }}</td>
  <td>{{ "Suspendu" if u.is_suspended else "Actif" }}</td>
  <td>
   {% if u.id != session_user %}
   <form method="POST">
    <input type="hidden" name="csrf_token" value="{{ csrf }}">
    <input type="hidden" name="target" value="{{ u.id }}">
    <button class="{{ 'secondary' if u.is_suspended else 'danger' }}"
     name="action" value="toggle">
     {{ "Réactiver" if u.is_suspended else "Suspendre" }}
    </button>
   </form>
   {% endif %}
  </td>
 </tr>
 {% endfor %}
 </table>
 </div>
</div>
<div class="card">
 <h2>Demandes de crédit virtuel</h2>
 <p class="muted">Demandes de 5 USD virtuels à examiner par l'administration.</p>
 <div class="table-wrap">
  <table>
   <tr>
    <th>Date</th>
    <th>Membre</th>
    <th>Solde actuel</th>
    <th>Montant demandé</th>
    <th>Statut</th>
    <th>Actions</th>
   </tr>
   {% for r in credit_requests %}
   <tr>
    <td>{{ r.created_at }}</td>
    <td>{{ r.username }}</td>
    <td>{{ "%.2f"|format(r.balance) }} USD</td>
    <td>{{ "%.2f"|format(r.amount) }} USD</td>
    <td>{{ r.status }}</td>
    <td>
     {% if r.status == "pending" %}
     <form method="POST">
      <input type="hidden" name="csrf_token" value="{{ csrf }}">
      <input type="hidden" name="request_id" value="{{ r.id }}">
      <button name="action" value="approve_credit_request"
       onclick="return confirm('Approuver cette demande et ajouter 5 USD virtuels ?')">
       APPROUVER
      </button>
      <button class="danger" name="action" value="reject_credit_request"
       onclick="return confirm('Refuser cette demande ?')">
       REFUSER
      </button>
     </form>
     {% else %}
      —
     {% endif %}
    </td>
   </tr>
   {% else %}
   <tr><td colspan="6">Aucune demande de crédit.</td></tr>
   {% endfor %}
  </table>
 </div>
</div>

<div class="card">
 <h2>Historique des crédits 虚拟</h2>
 <div class="table-wrap">
 <table>
  <tr><th>Date</th><th>Membre</th><th>金额（USD $）</th><th>Motif</th><th>Administrateur</th></tr>
  {% for c in credits %}
  <tr>
   <td>{{ c.created_at }}</td>
   <td>{{ c.member_name }}</td>
   <td>{{ "%.2f"|format(c.amount) }}</td>
   <td>{{ c.reason }}</td>
   <td>{{ c.admin_name }}</td>
  </tr>
  {% else %}
  <tr><td colspan="5">Aucun crédit enregistré.</td></tr>
  {% endfor %}
 </table>
 </div>
</div>

<div class="card">
 <h2>Demandes de retrait</h2>
 <p class="muted">Historique des demandes simulées.</p>
 <div class="table-wrap">
  <table>
   <tr>
    <th>Membre</th>
    <th>Indicatif</th>
    <th>Téléphone</th>
    <th>Moyen</th>
    <th>Montant virtuel</th>
    <th>Date</th>
    <th>Statut</th>
   </tr>
   {% for w in withdrawals %}
   <tr>
    <td>{{ w.member_name }}</td>
    <td>{{ w.phone_country_code or "—" }}</td>
    <td>{{ w.phone_number or "—" }}</td>
    <td>{{ w.method }}</td>
    <td>${{ "%.2f"|format(w.amount) }}</td>
    <td>{{ w.created_at }}</td>
    <td>{{ w.status }}</td>
   </tr>
   {% else %}
   <tr><td colspan="7">Aucune demande enregistrée.</td></tr>
   {% endfor %}
  </table>
 </div>
</div>

"""


@app.route("/admin", methods=["GET", "POST"])
def admin():
    result = require_login()
    if result:
        return result

    if not is_admin():
        abort(403)

    if request.method == "POST":
        if not csrf_ok():
            abort(400)

        action = request.form.get("action")

        with connect_db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS admin_credits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    member_id INTEGER NOT NULL,
                    admin_id INTEGER NOT NULL,
                    amount REAL NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            if action == "announce":
                title = request.form.get("title", "").strip()
                content = request.form.get("content", "").strip()

                if title and content:
                    db.execute("""
                        INSERT INTO announcements(title,content)
                        VALUES(?,?)
                    """, (title[:100], content[:1000]))

            elif action == "notify_all":
                title = request.form.get("notification_title", "").strip()
                content = request.form.get("notification_content", "").strip()

                if not title or not content or len(title) > 100 or len(content) > 1000:
                    abort(400)

                db.execute("""
                    INSERT INTO notifications (user_id, title, content)
                    SELECT id, ?, ?
                    FROM users
                    WHERE is_suspended=0
                """, (title, content))

            elif action == "credit":
                import math
                try:
                    target = int(request.form.get("target", "0"))
                    amount = float(request.form.get("amount", "0"))
                except (ValueError, TypeError):
                    abort(400)

                reason = request.form.get("reason", "").strip()

                if (target <= 0 or not math.isfinite(amount)
                        or amount <= 0 or amount > 1000000
                        or not reason or len(reason) > 200):
                    abort(400)

                member = db.execute(
                    "SELECT id, is_suspended FROM users WHERE id=?",
                    (target,)
                ).fetchone()

                if not member or member["is_suspended"]:
                    abort(400)

                db.execute(
                    "UPDATE users SET balance=balance+? WHERE id=?",
                    (amount, target)
                )
                db.execute("""
                    INSERT INTO admin_credits
                    (member_id, admin_id, amount, reason)
                    VALUES (?, ?, ?, ?)
                """, (target, session["user_id"], amount, reason))

            elif action == "approve_credit_request":
                try:
                    request_id = int(request.form.get("request_id", "0"))
                except (ValueError, TypeError):
                    abort(400)

                credit_request = db.execute("""
                    SELECT id, user_id, amount
                    FROM credit_requests
                    WHERE id=? AND status='pending'
                """, (request_id,)).fetchone()

                if not credit_request or float(credit_request["amount"]) != 5.00:
                    abort(400)

                member = db.execute("""
                    SELECT id, is_suspended
                    FROM users WHERE id=?
                """, (credit_request["user_id"],)).fetchone()

                if not member or member["is_suspended"]:
                    abort(400)

                updated = db.execute("""
                    UPDATE credit_requests
                    SET status='approved', admin_id=?, processed_at=CURRENT_TIMESTAMP
                    WHERE id=? AND status='pending'
                """, (session["user_id"], request_id))

                if updated.rowcount != 1:
                    abort(409)

                amount = float(credit_request["amount"])

                db.execute(
                    "UPDATE users SET balance=balance+? WHERE id=?",
                    (amount, credit_request["user_id"])
                )

                db.execute("""
                    INSERT INTO admin_credits
                    (member_id, admin_id, amount, reason)
                    VALUES (?, ?, ?, ?)
                """, (
                    credit_request["user_id"],
                    session["user_id"],
                    amount,
                    "Demande de crédit virtuel approuvée"
                ))

            elif action == "reject_credit_request":
                try:
                    request_id = int(request.form.get("request_id", "0"))
                except (ValueError, TypeError):
                    abort(400)

                updated = db.execute("""
                    UPDATE credit_requests
                    SET status='rejected', admin_id=?, processed_at=CURRENT_TIMESTAMP
                    WHERE id=? AND status='pending'
                """, (session["user_id"], request_id))

                if updated.rowcount != 1:
                    abort(400)

            elif action == "toggle":
                try:
                    target = int(request.form.get("target", "0"))
                except ValueError:
                    target = 0

                if target and target != session["user_id"]:
                    db.execute("""
                        UPDATE users
                        SET is_suspended=CASE
                        WHEN is_suspended=1 THEN 0 ELSE 1 END
                        WHERE id=?
                    """, (target,))

        return redirect("/admin")

    q = request.args.get("q", "").strip()

    with connect_db() as db:
        total = db.execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]

        users = db.execute("""
            SELECT
                users.id, users.username, users.email, users.phone,
                users.auth_method,
                CASE
                    WHEN users.auth_method='email' THEN users.email
                    ELSE users.phone
                END AS login_identifier,
                users.balance, users.is_suspended,
                users.last_login, users.login_count,
                profiles.created_at
            FROM users
            LEFT JOIN profiles ON profiles.user_id=users.id
            WHERE users.username LIKE ?
               OR users.email LIKE ?
               OR users.phone LIKE ?
            ORDER BY users.id DESC LIMIT 100
        """, (f"%{q}%", f"%{q}%", f"%{q}%")).fetchall()

    with connect_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS admin_credits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                member_id INTEGER NOT NULL,
                admin_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        members = db.execute("""
            SELECT id, username, email, phone, auth_method,
                   CASE
                       WHEN auth_method='email' THEN email
                       ELSE phone
                   END AS login_identifier,
                   balance
            FROM users ORDER BY username
        """).fetchall()

        credits = db.execute("""
            SELECT c.amount, c.reason, c.created_at,
                   m.username AS member_name,
                   a.username AS admin_name
            FROM admin_credits c
            JOIN users m ON m.id=c.member_id
            JOIN users a ON a.id=c.admin_id
            ORDER BY c.id DESC LIMIT 30
        """).fetchall()

        credit_requests = db.execute("""
            SELECT r.id, r.user_id, r.amount, r.status,
                   r.created_at, u.username, u.balance
            FROM credit_requests r
            JOIN users u ON u.id=r.user_id
            ORDER BY r.id DESC LIMIT 100
        """).fetchall()

        columns = [row[1] for row in db.execute(
            "PRAGMA table_info(withdrawal_demo)"
        )]

        if "phone_country_code" not in columns:
            db.execute(
                "ALTER TABLE withdrawal_demo ADD COLUMN phone_country_code TEXT"
            )
        if "phone_number" not in columns:
            db.execute(
                "ALTER TABLE withdrawal_demo ADD COLUMN phone_number TEXT"
            )


        withdrawals = db.execute("""
            SELECT w.method, w.amount, w.status, w.created_at,
                   w.phone_country_code, w.phone_number,
                   u.username AS member_name
            FROM withdrawal_demo w
            JOIN users u ON u.id = w.user_id
            ORDER BY w.id DESC
            LIMIT 100
        """).fetchall()

    return page(
        "Administration", ADMIN,
        total=total, users=users, q=q,
        members=members, credits=credits, withdrawals=withdrawals,
        credit_requests=credit_requests,
        session_user=session["user_id"]
    )


def create_admin(identifier):
    identifier = identifier.strip()

    if identifier.startswith("TEST-"):
        user = None
        with connect_db() as db:
            user = db.execute("""
                SELECT id FROM users
                WHERE auth_method='phone' AND phone=?
            """, (identifier.upper(),)).fetchone()
    else:
        with connect_db() as db:
            user = db.execute("""
                SELECT id FROM users
                WHERE auth_method='email' AND email=?
            """, (identifier.lower(),)).fetchone()

    if not user:
        print("Utilisateur introuvable. Vérifie son identifiant.")
        return

    with connect_db() as db:
        db.execute(
            "INSERT OR IGNORE INTO admin_users(user_id) VALUES(?)",
            (user["id"],)
        )

    print("Droits administrateur attribués.")


init_db()

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "admin":
        create_admin(sys.argv[2])
    else:
        app.run(
            host="127.0.0.1",
            port=5000,
            debug=False
        )













