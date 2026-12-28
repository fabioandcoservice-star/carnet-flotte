import hashlib
import hmac
import os
import re
import secrets
import threading
from datetime import date, timedelta
from functools import wraps
from types import SimpleNamespace
from flask import Flask, abort, g, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from . import audit, courriels, gps, ia, importer, offre, parc, rappels, rapport, superadmin, whatsapp
from .journal import NOMS, ecarts, noter, titre
from .models import Base, Boitier, Code, Doc, EtatGps, Evenement, Essai, Lien, Org, Position, Super, User, Vu, maintenant, moteur
from .schemas import ID, IMMUABLE, LIEES, SCHEMAS, STAFF_ECRIT, STAFF_LIT, Invalide, nettoyer

ROLES = ("admin", "equipe", "client", "conducteur")
FAUX = generate_password_hash("leurre-pour-temps-constant")
EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


class Refus(Exception):
    def __init__(self, message, code=400):
        self.message, self.code = message, code


def empreinte(j):
    return hashlib.sha256(j.encode()).hexdigest()


def url_base():
    return (os.getenv("BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or request.url_root).rstrip("/")


def creer_lien(s, user, jours):
    s.execute(delete(Lien).where(Lien.user_id == user.id))
    j = secrets.token_urlsafe(32)
    s.add(Lien(empreinte=empreinte(j), user_id=user.id, expire=maintenant() + timedelta(days=jours)))
    return j


def create_app(url=None, rappels_auto=None):
    app = Flask(__name__)
    prod = os.getenv("PRODUCTION") == "1"
    cle = os.getenv("SECRET_KEY")
    if prod and not cle:
        raise RuntimeError("SECRET_KEY manquante")
    app.config.update(SECRET_KEY=cle or secrets.token_hex(32), MAX_CONTENT_LENGTH=6 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=prod, PERMANENT_SESSION_LIFETIME=timedelta(days=30))
    if prod:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    db = app.moteur = moteur(url or os.getenv("DATABASE_URL", "sqlite:///flotte.db"))
    Base.metadata.create_all(db)
    with Session(db) as s:  # le premier administrateur créé est celui qui exploite la plateforme
        if not s.scalar(select(Super.user_id).limit(1)):
            if premier := s.scalar(select(User.id).where(User.role == "admin", User.actif).order_by(User.id).limit(1)):
                s.add(Super(user_id=premier))
                s.commit()
    if prod if rappels_auto is None else rappels_auto:
        rappels.demarrer(db)

    # ---------- session et sécurité
    @app.before_request
    def ouvrir():
        if request.endpoint in ("static", "sante", "gps_recevoir", "whatsapp_recevoir", "whatsapp_verifier"):
            return
        g.s = Session(db, expire_on_commit=False)
        g.u, g.sup, g.offre = None, False, None
        if session.get("u"):
            u = g.s.get(User, session["u"])
            if u and u.actif and u.session_v == session.get("v"):
                g.sup, g.offre = bool(g.s.get(Super, u.id)), offre.lire(g.s, u.org_id)
                if g.sup or offre.ouverte(g.offre):
                    g.u = u
                else:
                    session.clear()
            else:
                session.clear()
        if request.method not in ("GET", "HEAD"):
            jeton = request.headers.get("X-CSRF") or request.form.get("csrf") or ""
            if not session.get("csrf") or not hmac.compare_digest(jeton, session["csrf"]):
                raise Refus("Votre session a expiré. Rechargez la page.", 403)

    @app.teardown_request
    def fermer(_):
        if s := g.pop("s", None):
            s.close()

    @app.after_request
    def entetes(r):
        r.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https://tile.openstreetmap.org; "
                                                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if prod:
            r.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.endpoint != "static":
            r.headers["Cache-Control"] = "no-store"
        return r

    def csrf():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        return session["csrf"]
    app.jinja_env.globals["csrf"] = csrf
    app.jinja_env.globals["inscriptible"] = lambda: not prod or os.getenv("INSCRIPTION") == "ouverte" or bool(os.getenv("CODE_INSCRIPTION"))

    @app.errorhandler(Refus)
    def refus(e):
        if request.path.startswith("/api/"):
            return jsonify(erreur=e.message), e.code
        return render_template("page.html", titre="Action impossible", message=e.message), e.code

    @app.errorhandler(HTTPException)
    def http(e):
        m = {404: "Cette page n'existe pas.", 413: "Fichier trop lourd (6 Mo au maximum)."}.get(e.code, "La demande n'a pas pu aboutir.")
        if request.path.startswith("/api/"):
            return jsonify(erreur=m), e.code
        return render_template("page.html", titre="Oups", message=m), e.code

    @app.errorhandler(Exception)
    def panne(e):
        app.logger.exception("Erreur interne")
        if request.path.startswith("/api/"):
            return jsonify(erreur="Une erreur est survenue. Réessayez."), 500
        return render_template("page.html", titre="Une erreur est survenue", message="Réessayez dans un instant."), 500

    def acces(*roles):
        def deco(f):
            @wraps(f)
            def w(*a, **k):
                if not g.u:
                    raise Refus("Connectez-vous.", 401)
                if roles and g.u.role not in roles:
                    raise Refus("Votre accès ne permet pas cette action.", 403)
                return f(*a, **k)
            return w
        return deco

    def freiner(cle, maxi, minutes=15):
        """Limite le nombre d'essais par clé."""
        t0 = maintenant() - timedelta(minutes=minutes)
        g.s.execute(delete(Essai).where(Essai.quand < maintenant() - timedelta(days=1)))
        n = g.s.scalar(select(func.count()).select_from(Essai).where(Essai.cle == cle[:260], Essai.quand > t0))
        if n >= maxi:
            raise Refus("Trop d'essais. Patientez un quart d'heure.", 429)
        g.s.add(Essai(cle=cle[:260]))
        g.s.commit()

    def connecter(u):
        suite = session.get("suite")
        session.clear()
        session.permanent = True
        session.update(u=u.id, v=u.session_v)
        csrf()
        return redirect(suite or url_for("accueil"))

    def mdp_ok(m):
        if len(m) < 10 or len(m) > 200:
            raise Refus("Choisissez un mot de passe d'au moins 10 caractères.")
        return generate_password_hash(m)

    def email_ok(e):
        e = (e or "").strip().lower()
        if len(e) > 200 or not EMAIL.match(e):
            raise Refus("Adresse e-mail invalide.")
        return e

    # ---------- pages
    @app.get("/sante")
    def sante():
        with db.connect() as c:
            c.execute(text("select 1"))
        return "ok"

    @app.get("/")
    def accueil():
        if g.u:
            return render_template("app.html", u=g.u, sup=g.sup)
        return render_template("accueil.html", contact=os.getenv("CONTACT_EMAIL", ""))

    @app.route("/connexion", methods=["GET", "POST"])
    def connexion():
        err = None
        if request.method == "POST":
            e, m = request.form.get("email", "").strip().lower()[:200], request.form.get("mdp", "")[:200]
            freiner(f"ip:{request.remote_addr}", 60)
            freiner(f"cx:{request.remote_addr}:{e}", 8)
            u = g.s.scalar(select(User).where(User.email == e))
            if check_password_hash(u.mdp if u and u.mdp else FAUX, m) and u and u.mdp and u.actif:
                if not offre.ouverte(offre.lire(g.s, u.org_id)) and not g.s.get(Super, u.id):
                    raise Refus("L'espace de votre entreprise est suspendu. Contactez votre fournisseur.", 403)
                g.s.execute(delete(Essai).where(Essai.cle == f"cx:{request.remote_addr}:{e}"[:260]))
                g.s.commit()
                return connecter(u)
            err = "E-mail ou mot de passe incorrect."
        return render_template("page.html", vue="connexion", titre="Connexion", erreur=err), 401 if err else 200

    @app.post("/deconnexion")
    def deconnexion():
        session.clear()
        return redirect(url_for("connexion"))

    @app.route("/inscription", methods=["GET", "POST"])
    def inscription():
        ouverte, code, err = os.getenv("INSCRIPTION") == "ouverte", os.getenv("CODE_INSCRIPTION", ""), None
        if not ouverte and not code and prod:
            raise Refus("Les inscriptions sont fermées.", 403)
        if request.method == "POST":
            freiner(f"insc:{request.remote_addr}", 10)
            f = request.form
            try:
                if code and not ouverte and not hmac.compare_digest(f.get("code", "").strip().encode(), code.encode()):
                    raise Refus("Code d'inscription incorrect.")
                soc, nom, e = f.get("societe", "").strip()[:120], f.get("nom", "").strip()[:120], email_ok(f.get("email"))
                if not soc or not nom:
                    raise Refus("Indiquez votre entreprise et votre nom.")
                org = Org(nom=soc)
                u = User(org=org, email=e, nom=nom, role="admin", mdp=mdp_ok(f.get("mdp", "")))
                g.s.add_all([org, u])
                g.s.flush()
                g.s.add(Doc(org_id=org.id, coll="settings", id="main", data={"brand": soc, "cur": "EUR", "days": 30, "mailClients": ""}))
                if not g.s.scalar(select(Super.user_id).limit(1)):
                    g.s.add(Super(user_id=u.id))
                g.s.commit()
                return connecter(u)
            except IntegrityError:
                g.s.rollback()
                err = "Cette adresse a déjà un compte."
            except Refus as x:
                g.s.rollback()
                err = x.message
        return render_template("page.html", vue="inscription", titre="Créer votre espace", erreur=err, code=bool(code) and not ouverte), 400 if err else 200

    @app.route("/oublie", methods=["GET", "POST"])
    def oublie():
        if request.method == "POST":
            e = request.form.get("email", "").strip().lower()[:200]
            freiner(f"oubli:{request.remote_addr}", 5)
            freiner(f"oubli:{e}", 3, 60)
            u = g.s.scalar(select(User).where(User.email == e, User.actif))
            if u:
                j = creer_lien(g.s, u, 1)
                g.s.commit()
                threading.Thread(target=courriels.envoyer, args=(u.email, "Votre mot de passe", f"Bonjour {u.nom},\n\nChoisissez un nouveau mot de passe avec ce lien, valable 24 heures :\n{url_base()}/acces/{j}\n\nSi vous n'avez rien demandé, ignorez ce message.")).start()
            return render_template("page.html", titre="Vérifiez vos e-mails", message="Si un compte existe à cette adresse, un lien vient de partir. Sinon, demandez un nouveau lien à votre responsable.")
        return render_template("page.html", vue="oublie", titre="Mot de passe oublié")

    @app.route("/acces/<jeton>", methods=["GET", "POST"])
    def acces_lien(jeton):
        l = g.s.get(Lien, empreinte(jeton))
        u = g.s.get(User, l.user_id) if l and l.expire > maintenant() else None
        if not u or not u.actif:
            raise Refus("Ce lien n'est plus valable. Demandez-en un nouveau à votre responsable.", 410)
        err = None
        if request.method == "POST":
            try:
                u.mdp = mdp_ok(request.form.get("mdp", ""))
                u.session_v += 1
                g.s.delete(l)
                g.s.commit()
                return connecter(u)
            except Refus as x:
                g.s.rollback()
                err = x.message
        return render_template("page.html", vue="acces", titre=f"Bienvenue {u.nom}", erreur=err, email=u.email)

    @app.get("/manifest.webmanifest")
    def manifeste():
        r = jsonify(name="Carnet de flotte", short_name="Flotte", start_url="/", display="standalone", background_color="#0a2f38", theme_color="#0a2f38", lang="fr",
                    icons=[{"src": url_for("static", filename=f"icone-{n}.png"), "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any maskable"} for n in (192, 512)])
        r.mimetype = "application/manifest+json"
        return r

    # ---------- données
    def docs(coll):
        return g.s.scalars(select(Doc).where(Doc.org_id == g.u.org_id, Doc.coll == coll)).all()

    def lire(coll, id, verrou=False):
        return g.s.get(Doc, (g.u.org_id, coll, id), with_for_update=verrou or None)

    def a_moi(v):
        """Un client ou un conducteur ne touche que les véhicules de son client."""
        return bool(v) and (g.u.staff or (bool(g.u.client_id) and v.data.get("client") == g.u.client_id))

    def vue(d):
        x = dict(d.data)
        if not g.u.staff:
            if d.coll == "clients":
                x.pop("note", None)
            if d.coll == "settings":
                for k in ("mailClients", "waClients", "waAdmin"):
                    x.pop(k, None)
        if g.u.role == "conducteur":
            if d.coll == "vehicles":
                x.pop("value", None)
                x.pop("buyPrice", None)
                x["tasks"] = [{k: w for k, w in t.items() if k != "price"} for t in x.get("tasks") or []]
            if d.coll == "entries" and d.par != g.u.id:
                x.pop("cost", None)
            if d.coll == "clients":
                x = {"name": x.get("name")}
        return x | {"id": d.id, "_v": d.version, "_moi": d.par == g.u.id}

    @app.get("/api/etat")
    @acces()
    def etat():
        out = {}
        vs = {d.id for d in docs("vehicles") if a_moi(d)}
        for c in SCHEMAS:
            l = docs(c)
            if c == "remises":
                l = sorted(l, key=lambda d: d.data["quand"])[-500:]
            if not g.u.staff:
                if c in STAFF_LIT:
                    l = []
                elif c == "vehicles":
                    l = [d for d in l if d.id in vs]
                elif c == "clients":
                    l = [d for d in l if d.id == g.u.client_id]
                elif c != "settings":
                    l = [d for d in l if d.data.get("v") in vs]
            out[c] = [vue(d) for d in l]
        moi = {"nom": g.u.nom, "role": g.u.role, "vus": list(g.s.scalars(select(Vu.cle).where(Vu.user_id == g.u.id)))}
        if g.u.role == "admin":
            moi["comptes"] = len(g.s.scalars(select(User.id).where(User.org_id == g.u.org_id)).all())
        return jsonify(moi=moi, ia=ia.actif() and a_module("ia"), mail=courriels.actif(), wa=whatsapp.actif() and a_module("whatsapp"), modules=[m for m in offre.MODULES if a_module(m)], docs=out,
                       gps=gps.publics(g.s, g.u.org_id, vs) if g.u.role != "conducteur" and a_module("gps") else {})

    @app.post("/api/vu")
    @acces()
    def vu():
        k = (request.get_json(silent=True) or {}).get("cle")
        if k not in ("guide", "pas"):
            raise Refus("Demande invalide.")
        if not g.s.get(Vu, (g.u.id, k)):
            g.s.add(Vu(org_id=g.u.org_id, user_id=g.u.id, cle=k))
            try:
                g.s.commit()
            except IntegrityError:
                g.s.rollback()
        return jsonify(ok=True)

    def a_module(m):
        return m not in (g.offre.sans or [])

    def exiger(m):
        if not a_module(m):
            raise Refus(f"Le module « {offre.MODULES[m]} » n'est pas inclus dans votre offre.", 403)

    def place(n=1):
        mx = g.offre.max_vehicules
        if mx is not None and len(docs("vehicles")) + n > mx:
            raise Refus(f"Votre offre est limitée à {mx} véhicules. Contactez votre fournisseur pour l'augmenter.", 403)

    def verifier_ecriture(coll, id):
        if coll in ("campagnes", "scans", "pieces", "mouvements"):
            exiger("inventaire")
        if coll not in SCHEMAS or not ID.match(id):
            abort(404)
        if coll == "settings" and (g.u.role != "admin" or id != "main") or coll in STAFF_ECRIT and not g.u.staff:
            raise Refus("Votre accès ne permet pas cette action.", 403)

    @app.put("/api/<coll>/<id>")
    @acces()
    def ecrire(coll, id):
        verifier_ecriture(coll, id)
        corps = request.get_json(silent=True) or {}
        ancien, u = lire(coll, id, True), g.u
        try:
            data = nettoyer(SCHEMAS[coll], corps.get("data"))
        except Invalide as e:
            raise Refus(f"Donnée refusée. {e}.")
        if ancien and coll in IMMUABLE:
            raise Refus("Cet enregistrement est définitif.", 403)
        vehicule = None
        if coll in LIEES:
            v = vehicule = lire("vehicles", data["v"], coll in ("bookings", "remises"))
            if not a_moi(v):
                raise Refus("Véhicule introuvable.", 404)
            if not u.staff:
                if ancien and (ancien.par != u.id or not a_moi(lire("vehicles", ancien.data["v"]))):
                    raise Refus("Vous ne pouvez modifier que vos propres saisies.", 403)
                if coll == "issues":
                    data["done"] = ancien.data.get("done", "") if ancien else ""
                    data["pieces"] = ancien.data.get("pieces", "") if ancien else ""
        if coll == "bookings":
            if data["to"] < data["from"]:
                raise Refus("La fin précède le début.")
            for b in docs("bookings"):
                if b.id != id and b.data["v"] == data["v"] and b.data["from"] <= data["to"] and b.data["to"] >= data["from"]:
                    raise Refus(f"Ce véhicule vient d'être réservé par {b.data['who']} sur ces dates.", 409)
        if coll == "vehicles":
            if data["client"] and not lire("clients", data["client"]):
                data["client"] = ""
            if not u.staff:  # seul le relevé de compteur est accepté
                if not a_moi(ancien):
                    raise Refus("Véhicule introuvable.", 404)
                a = ancien.data
                if data["km"] is None or not data["kmDate"] or data["kmDate"] > (date.today() + timedelta(days=1)).isoformat() or data["kmDate"] < (a.get("kmDate") or "") or data["km"] < (a.get("km") or 0):
                    raise Refus("Relevé refusé : il est inférieur ou antérieur au dernier.")
                data = {**a, "km": data["km"], "kmDate": data["kmDate"]}
        if coll == "vehicles" and not ancien:
            place()
        parc.regles(o, coll, id, data, ancien, vehicule)
        if ancien and corps.get("version") != ancien.version and (u.staff or coll != "vehicles"):
            raise Refus("Quelqu'un vient de modifier cette fiche. Elle a été rechargée, refaites votre changement.", 412)
        avant = ancien.data if ancien else {}
        if ancien:
            ancien.data, ancien.version = data, ancien.version + 1
            d = ancien
        else:
            d = Doc(org_id=u.org_id, coll=coll, id=id, data=data, version=1, par=u.id)
            g.s.add(d)
        try:
            tracer("Modification" if ancien else "Création", coll, id, data, ecarts(avant, data) if ancien else {})
            g.s.commit()
        except IntegrityError:
            g.s.rollback()
            raise Refus("Déjà enregistré. Rechargez la page.", 409)
        if coll == "issues" and not ancien and not u.staff:
            prevenir(data, lire("vehicles", data["v"]))
        return jsonify(vue(d))

    def prevenir(i, v):
        org_id, qui = g.u.org_id, g.u.nom
        dest = [x.email for x in g.s.scalars(select(User).where(User.org_id == g.u.org_id, User.role == "admin", User.actif))]
        t = f"{g.u.nom} a envoyé un signalement.\n\n{v.data['name']} {v.data.get('plate', '')}\n{i['what']}\nGravité : {i['sev']}\n{i['note']}\n\n{url_base()}/#pannes"
        threading.Thread(target=lambda: [courriels.envoyer(e, f"Signalement : {i['what']}", t) for e in dest] + [whatsapp.alerter(db, org_id, f"{v.data['name']} {v.data.get('plate', '')}, {i['what']}, signalé par {qui}")]).start()

    @app.delete("/api/<coll>/<id>")
    @acces()
    def supprimer(coll, id):
        verifier_ecriture(coll, id)
        d = lire(coll, id, True)
        if coll in IMMUABLE:
            raise Refus("Cet enregistrement est définitif.", 403)
        if not d:
            return jsonify(ok=True)
        if coll in ("vehicles", "clients", "settings"):
            if g.u.role != "admin" or coll == "settings":
                raise Refus("Seul un administrateur peut supprimer cette fiche.", 403)
        elif not g.u.staff and (d.par != g.u.id or not a_moi(lire("vehicles", d.data["v"]))):
            raise Refus("Vous ne pouvez supprimer que vos propres saisies.", 403)
        if coll == "clients" and g.s.scalar(select(User.id).where(User.org_id == g.u.org_id, User.client_id == id, User.actif)):
            raise Refus("Ce client a encore des accès actifs. Désactivez-les d'abord dans l'onglet Accès.", 409)
        if coll == "vehicles":
            for t in (Code, Boitier, Position, EtatGps, Evenement):
                g.s.execute(delete(t).where(t.org_id == g.u.org_id, t.v == id))
        if coll == "pieces" and any(m.data["p"] == id for m in docs("mouvements")):
            raise Refus("Cette pièce a des mouvements de stock : elle reste au registre.", 409)
        g.s.delete(d)
        tracer("Suppression", coll, id, d.data, ecarts(d.data, {}))
        g.s.commit()
        return jsonify(ok=True)

    def tracer(action, coll, id, data, champs=None):
        v = id if coll == "vehicles" else data.get("v", "")
        noter(g.s, g.u.org_id, g.u.nom, action, coll, id, v, titre(coll, data), champs)

    def inviter_lien(x, marque):
        """Crée le lien d'accès et tente l'e-mail. Renvoie (lien, envoyé)."""
        j = creer_lien(g.s, x, 7)
        g.s.commit()
        l = f"{url_base()}/acces/{j}"
        return l, courriels.envoyer(x.email, f"Votre accès {marque}", f"Bonjour {x.nom},\n\n{marque} vous ouvre un accès au suivi de vos véhicules. Choisissez votre mot de passe avec ce lien, valable 7 jours :\n{l}", marque)

    o = SimpleNamespace(exiger=exiger, place=place, inviter_lien=inviter_lien, email_ok=email_ok, freiner=freiner, app=app, db=db, Refus=Refus, acces=acces, docs=docs, lire=lire, a_moi=a_moi, tracer=tracer, url_base=url_base, empreinte=empreinte, quota_ia=lambda: quota_ia())
    parc.brancher(o)
    importer.brancher(o)
    whatsapp.brancher(o)
    superadmin.brancher(o)
    audit.brancher(o)
    rapport.brancher(o)

    @app.get("/api/export")
    @acces("admin")
    def exporter():
        r = jsonify(entreprise=g.u.org.nom, date=date.today().isoformat(), donnees={c: [d.data | {"id": d.id} for d in docs(c)] for c in [*SCHEMAS, "audits"]})
        r.headers["Content-Disposition"] = "attachment; filename=carnet-flotte.json"
        return r

    # ---------- accès
    def fiche(x):
        return {"id": x.id, "nom": x.nom, "email": x.email, "role": x.role, "client": x.client_id or "", "actif": x.actif, "attente": not x.mdp, "moi": x.id == g.u.id}

    def role_ok(c):
        r, cl = c.get("role"), c.get("client") or None
        if r not in ROLES:
            raise Refus("Rôle invalide.")
        if r in ("admin", "equipe"):
            return r, None
        if not isinstance(cl, str) or not ID.match(cl) or not lire("clients", cl):
            raise Refus("Choisissez le client auquel rattacher cet accès.")
        return r, cl

    def inviter(x):
        if g.s.get(Super, x.id) and not g.sup:
            raise Refus("Ce compte est géré par le super admin.", 403)
        m = lire("settings", "main")
        l, ok = inviter_lien(x, (m.data.get("brand") if m else "") or g.u.org.nom)
        return jsonify(lien=l, envoye=ok)

    @app.get("/api/acces")
    @acces("admin")
    def acces_liste():
        return jsonify([fiche(x) for x in g.s.scalars(select(User).where(User.org_id == g.u.org_id).order_by(User.nom))])

    @app.post("/api/acces")
    @acces("admin")
    def acces_creer():
        freiner(f"inv:{g.u.org_id}", 60, 60)
        c = request.get_json(silent=True) or {}
        nom, (r, cl) = str(c.get("nom") or "").strip()[:120], role_ok(c)
        if not nom:
            raise Refus("Indiquez un nom.")
        x = User(org_id=g.u.org_id, email=email_ok(str(c.get("email") or "")), nom=nom, role=r, client_id=cl)
        g.s.add(x)
        try:
            g.s.flush()
        except IntegrityError:
            g.s.rollback()
            raise Refus("Cette adresse est déjà utilisée.", 409)
        tracer("Création", "acces", x.id, {"name": f"{x.nom} ({x.role})"})
        return inviter(x)

    def membre(id):
        x = g.s.get(User, id)
        if not x or x.org_id != g.u.org_id:
            abort(404)
        return x

    @app.post("/api/acces/<int:id>/lien")
    @acces("admin")
    def acces_relancer(id):
        x = membre(id)
        if not x.actif:
            raise Refus("Réactivez d'abord cet accès.")
        return inviter(x)

    @app.put("/api/acces/<int:id>")
    @acces("admin")
    def acces_modifier(id):
        x, c = membre(id), request.get_json(silent=True) or {}
        if x.id == g.u.id:
            raise Refus("Vous ne pouvez pas modifier votre propre accès.")
        a = fiche(x)
        x.role, x.client_id = role_ok(c)
        x.nom, x.actif = str(c.get("nom") or x.nom).strip()[:120] or x.nom, bool(c.get("actif"))
        if not x.actif:
            x.session_v += 1
            g.s.execute(delete(Lien).where(Lien.user_id == x.id))
        tracer("Modification", "acces", x.id, {"name": x.nom}, ecarts(a, fiche(x)))
        g.s.commit()
        return jsonify(fiche(x))

    # ---------- IA
    def quota_ia():
        exiger("ia")
        mois, quota = date.today().isoformat()[:7], int(os.getenv("IA_QUOTA_MENSUEL", "200"))
        g.s.execute(update(Org).where(Org.id == g.u.org_id, Org.ia_mois != mois).values(ia_mois=mois, ia_nb=0))
        n = g.s.execute(update(Org).where(Org.id == g.u.org_id, Org.ia_nb < quota).values(ia_nb=Org.ia_nb + 1)).rowcount
        g.s.commit()
        if not n:
            raise Refus("Le quota mensuel de l'expert IA est atteint.", 429)

    @app.post("/api/ia")
    @acces()
    def expert():
        if not ia.actif():
            raise Refus("L'expert IA n'est pas activé.", 503)
        genre, texte = request.form.get("genre"), request.form.get("texte", "").strip()[:3000]
        photos, lecture = [(n, request.files[k].read()) for k, n in (("image", "Photo"), ("image2", "Compteur")) if request.files.get(k)], genre in ("scan", "plein", "papier")
        if genre not in ("diag", "avis", "scan", "plein", "papier") or lecture and not photos or not lecture and not texte:
            raise Refus("Demande incomplète.")
        if not lecture:
            v = lire("vehicles", request.form.get("v", "")[:40])
            if not a_moi(v):
                raise Refus("Véhicule introuvable.", 404)
            de = lambda c: [d.data for d in docs(c) if d.data["v"] == v.id]
            texte = f"Véhicule : {ia.contexte(v.data, de('entries'), de('issues'))}\n\n{'Symptômes' if genre == 'diag' else 'Question'} : {texte}"
        quota_ia()
        try:
            return jsonify(resultat=ia.demander(genre, texte, photos))
        except ia.ErreurIA as e:
            raise Refus(str(e), 502)

    return app
