"""
ReCred Web Server - Flask
==========================
Railway environment variables needed:
  SECRET_KEY   = any random string  (set manually)
  DATABASE_URL = set automatically when you add PostgreSQL plugin
  PORT         = set automatically by Railway
"""

import os
import secrets
from datetime import datetime
from functools import wraps

from flask import (Flask, render_template, request,
                   redirect, url_for, session, flash, jsonify)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)

# ─── CONFIG ───────────────────────────────────────────────
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", secrets.token_hex(32))

db_url = os.environ.get("DATABASE_URL", "sqlite:///recred.db")
# Railway provides postgres:// — SQLAlchemy 2.x needs postgresql://
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"]    = db_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)

POINTS_PER_BOTTLE = 10


# ─── MODELS ───────────────────────────────────────────────
class User(db.Model):
    id             = db.Column(db.Integer, primary_key=True)
    name           = db.Column(db.String(100), nullable=False)
    email          = db.Column(db.String(120), unique=True, nullable=False)
    phone          = db.Column(db.String(20),  unique=True, nullable=False)
    password_hash  = db.Column(db.String(256), nullable=False)
    points_balance = db.Column(db.Integer, default=0)
    total_bottles  = db.Column(db.Integer, default=0)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)

    claims      = db.relationship("Claim",      backref="user", lazy=True)
    redemptions = db.relationship("Redemption", backref="user", lazy=True)

    def set_password(self, pw):
        self.password_hash = generate_password_hash(pw)

    def check_password(self, pw):
        return check_password_hash(self.password_hash, pw)


class Claim(db.Model):
    id         = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.String(100), unique=True, nullable=False)
    user_id    = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    bottles    = db.Column(db.Integer, nullable=False)
    points     = db.Column(db.Integer, nullable=False)
    claimed    = db.Column(db.Boolean, default=False)
    claimed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.Integer,  nullable=True)


class Offer(db.Model):
    id              = db.Column(db.Integer, primary_key=True)
    title           = db.Column(db.String(200), nullable=False)
    description     = db.Column(db.Text,        nullable=False)
    points_required = db.Column(db.Integer,     nullable=False)
    active          = db.Column(db.Boolean,     default=True)
    stock           = db.Column(db.Integer,     default=-1)   # -1 = unlimited
    created_at      = db.Column(db.DateTime,    default=datetime.utcnow)

    redemptions = db.relationship("Redemption", backref="offer", lazy=True)


class Redemption(db.Model):
    id              = db.Column(db.Integer, primary_key=True)
    user_id         = db.Column(db.Integer, db.ForeignKey("user.id"),  nullable=False)
    offer_id        = db.Column(db.Integer, db.ForeignKey("offer.id"), nullable=False)
    points_spent    = db.Column(db.Integer, nullable=False)
    redemption_code = db.Column(db.String(20), unique=True, nullable=False)
    used            = db.Column(db.Boolean, default=False)
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)


# ─── HELPERS ──────────────────────────────────────────────
def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    # FIX: use db.session.get() — query.get() removed in SQLAlchemy 2.x
    return db.session.get(User, uid)


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


# ─── ROUTES ───────────────────────────────────────────────
@app.route("/")
def index():
    return render_template("index.html", user=current_user())


@app.route("/claim")
def claim_page():
    """Entry point scanned from QR code on the machine."""
    bottles    = request.args.get("bottles", 0,    type=int)
    points     = request.args.get("points",  0,    type=int)
    exp        = request.args.get("exp",     None, type=int)
    session_id = request.args.get("session", None)

    if not session_id:
        session_id = secrets.token_hex(16)

    # Check expiry
    if exp and int(datetime.utcnow().timestamp()) > exp:
        return render_template("expired.html", user=current_user())

    # Upsert claim record
    claim = Claim.query.filter_by(session_id=session_id).first()
    if not claim:
        claim = Claim(session_id=session_id, bottles=bottles,
                      points=points, claimed=False, expires_at=exp)
        db.session.add(claim)
        db.session.commit()
    elif claim.claimed:
        flash("These points have already been claimed!", "warning")
        return redirect(url_for("dashboard"))

    # Save pending claim in flask session so login/register can complete it
    session["pending_claim"] = session_id

    user = current_user()
    if user:
        return redirect(url_for("process_claim", session_id=session_id))

    return render_template("claim.html", session_id=session_id,
                           bottles=claim.bottles, points=claim.points)


@app.route("/process_claim/<session_id>")
@login_required
def process_claim(session_id):
    user  = current_user()
    claim = Claim.query.filter_by(session_id=session_id).first()

    if not claim:
        flash("Invalid claim.", "error")
        return redirect(url_for("dashboard"))
    if claim.claimed:
        flash("Already claimed.", "warning")
        return redirect(url_for("dashboard"))

    claim.claimed    = True
    claim.claimed_at = datetime.utcnow()
    claim.user_id    = user.id
    user.points_balance += claim.points
    user.total_bottles  += claim.bottles
    db.session.commit()

    session.pop("pending_claim", None)
    flash(f"🎉 {claim.points} points from {claim.bottles} bottles added to your account!", "success")
    return redirect(url_for("dashboard"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name     = request.form["name"].strip()
        email    = request.form["email"].strip().lower()
        phone    = request.form["phone"].strip()
        password = request.form["password"]

        if User.query.filter_by(email=email).first():
            flash("Email already registered.", "error")
            return redirect(url_for("register"))
        if User.query.filter_by(phone=phone).first():
            flash("Phone already registered.", "error")
            return redirect(url_for("register"))

        u = User(name=name, email=email, phone=phone)
        u.set_password(password)
        db.session.add(u)
        db.session.commit()
        session["user_id"] = u.id

        pending = session.get("pending_claim")
        if pending:
            return redirect(url_for("process_claim", session_id=pending))
        flash("Account created! Welcome to ReCred.", "success")
        return redirect(url_for("dashboard"))

    return render_template("register.html", user=None)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email    = request.form["email"].strip().lower()
        password = request.form["password"]
        u = User.query.filter_by(email=email).first()
        if u and u.check_password(password):
            session["user_id"] = u.id
            pending = session.get("pending_claim")
            if pending:
                return redirect(url_for("process_claim", session_id=pending))
            flash("Welcome back!", "success")
            return redirect(url_for("dashboard"))
        flash("Invalid email or password.", "error")
    return render_template("login.html", user=None)


@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out.", "success")
    return redirect(url_for("index"))


@app.route("/dashboard")
@login_required
def dashboard():
    user   = current_user()
    claims = (Claim.query
              .filter_by(user_id=user.id, claimed=True)
              .order_by(Claim.claimed_at.desc()).limit(15).all())
    redems = (Redemption.query
              .filter_by(user_id=user.id)
              .order_by(Redemption.created_at.desc()).limit(10).all())
    return render_template("dashboard.html",
                           user=user, claims=claims, redemptions=redems)


@app.route("/offers")
@login_required
def offers():
    user   = current_user()
    active = Offer.query.filter_by(active=True).order_by(Offer.points_required).all()
    return render_template("offers.html", user=user, offers=active)


@app.route("/redeem/<int:offer_id>", methods=["POST"])
@login_required
def redeem(offer_id):
    user  = current_user()
    # FIX: use db.get_or_404() — Model.query.get_or_404() removed in Flask-SQLAlchemy 3.x
    offer = db.get_or_404(Offer, offer_id)

    if not offer.active:
        flash("Offer not available.", "error")
        return redirect(url_for("offers"))
    if offer.stock == 0:
        flash("Offer out of stock.", "error")
        return redirect(url_for("offers"))
    if user.points_balance < offer.points_required:
        flash(f"You need {offer.points_required - user.points_balance} more points.", "error")
        return redirect(url_for("offers"))

    code = secrets.token_urlsafe(6).upper()
    r    = Redemption(user_id=user.id, offer_id=offer.id,
                      points_spent=offer.points_required,
                      redemption_code=code)
    user.points_balance -= offer.points_required
    if offer.stock > 0:
        offer.stock -= 1
    db.session.add(r)
    db.session.commit()

    flash(f"✅ Redeemed: {offer.title}  |  Your code: {code}", "success")
    return redirect(url_for("dashboard"))


@app.route("/api/stats")
def api_stats():
    total_users   = User.query.count()
    total_bottles = (db.session.query(db.func.sum(Claim.bottles))
                     .filter_by(claimed=True).scalar() or 0)
    total_points  = (db.session.query(db.func.sum(Claim.points))
                     .filter_by(claimed=True).scalar() or 0)
    return jsonify(
        total_users=total_users,
        total_bottles=total_bottles,
        total_points=total_points,
        co2_saved_g=int(total_bottles) * 25,
    )


# ─── DB INIT & SEED ───────────────────────────────────────
def seed_offers():
    if Offer.query.count() == 0:
        seeds = [
            ("Plant a Tree 🌳",   "We plant a tree in your name",        100),
            ("Eco Bag 👜",        "Premium reusable eco-friendly bag",    300),
            ("₹50 Store Credit",  "₹50 credit at partner stores",         500),
            ("₹100 Store Credit", "₹100 credit at partner stores",        900),
            ("₹500 Store Credit", "₹500 credit at partner stores",       4500),
        ]
        for title, desc, req_pts in seeds:
            db.session.add(Offer(title=title, description=desc, points_required=req_pts))
        db.session.commit()
        print("[ReCred] Offers seeded.")


with app.app_context():
    db.create_all()
    seed_offers()


# ─── ENTRY POINT ──────────────────────────────────────────
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
