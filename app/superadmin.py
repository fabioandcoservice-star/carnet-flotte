"""Console du super admin : il gère les entreprises et leur offre, sans voir le contenu de leurs dossiers."""
import os
from datetime import date
from functools import wraps
from flask import abort, g, redirect, render_template, request, session, url_for
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from . import demo, offre
from .journal import noter
from .models import Boitier, Code, Doc, Envoi, EtatGps, Evenement, Fichier, Journal, Lien, Offre, Org, Position, Rappel, Super, User, Vu, maintenant

QUI = "Super admin"


def brancher(o):
    app, Refus = o.app, o.Refus

    def reserve(f):
        @wraps(f)
        def w(*a, **k):
            if not g.u:
                session["suite"] = "/super"
                return redirect(url_for("connexion"))
            if not g.sup:
                abort(404)  # la console ne révèle pas son existence
            return f(*a, **k)
        return w

    def org_ou_404(id):
        return g.s.get(Org, id) or abort(404)

    def fiches():
        compte = lambda t, *c: dict(g.s.execute(select(t.org_id, func.count()).where(*c).group_by(t.org_id)).all())
        mois = maintenant().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        v, u, w = compte(Doc, Doc.coll == "vehicles"), compte(User, User.actif), compte(Envoi, Envoi.quand >= mois)
        f = dict(g.s.execute(select(Fichier.org_id, func.sum(Fichier.taille)).group_by(Fichier.org_id)).all())
        d = dict(g.s.execute(select(Journal.org_id, func.max(Journal.quand)).group_by(Journal.org_id)).all())
        out = []
        for x in g.s.scalars(select(Org).order_by(Org.nom)):
            of = offre.lire(g.s, x.id)
            out.append({"id": x.id, "nom": x.nom, "cree": x.cree, "offre": of, "ouverte": offre.ouverte(of), "moi": x.id == g.u.org_id, "vehicules": v.get(x.id, 0), "comptes": u.get(x.id, 0),
                        "wa": w.get(x.id, 0), "ia": x.ia_nb if x.ia_mois == date.today().isoformat()[:7] else 0, "mo": round((f.get(x.id) or 0) / 1048576), "vu": d.get(x.id)})
        return out

    @app.get("/super")
    @reserve
    def super_accueil():
        l = fiches()
        return render_template("super.html", l=l, modules=offre.MODULES, code=os.getenv("CODE_INSCRIPTION", ""), lien=session.pop("lien", None), message=session.pop("message", None),
                               total={"v": sum(x["vehicules"] for x in l), "c": sum(x["comptes"] for x in l), "o": sum(x["ouverte"] for x in l)})

    def retour(message=None, lien=None):
        session.update({k: x for k, x in (("message", message), ("lien", lien)) if x})
        return redirect(url_for("super_accueil"))

    @app.post("/super/entreprises")
    @reserve
    def super_creer():
        nom, chef = (request.form.get(k, "").strip()[:120] for k in ("societe", "nom"))
        email = o.email_ok(request.form.get("email"))
        if not nom or not chef:
            raise Refus("Indiquez l'entreprise et le nom de son administrateur.")
        x = Org(nom=nom)
        u = User(org=x, email=email, nom=chef, role="admin")
        g.s.add_all([x, u])
        try:
            g.s.flush()
        except IntegrityError:
            g.s.rollback()
            raise Refus("Cette adresse e-mail a déjà un compte.", 409)
        g.s.add(Doc(org_id=x.id, coll="settings", id="main", data={"brand": nom, "cur": "XOF" if request.form.get("cur") == "XOF" else "EUR", "days": 30, "mailClients": "", "demo": "oui" if request.form.get("demo") else "", "simple": "oui" if request.form.get("simple") else ""}))
        if request.form.get("demo"):
            demo.remplir(g.s, x.id, u.id, "XOF" if request.form.get("cur") == "XOF" else "EUR")
        noter(g.s, x.id, QUI, "Création", "offre", resume=f"Espace créé pour {nom}")
        l, envoye = o.inviter_lien(u, nom)
        return retour(f"{nom} est créée. " + ("L'invitation est partie par e-mail." if envoye else f"Transmettez ce lien à {chef}, il est valable 7 jours."), l)

    @app.post("/super/entreprises/<int:id>")
    @reserve
    def super_modifier(id):
        x, f = org_ou_404(id), request.form
        of = g.s.get(Offre, id)
        if not of:
            of = Offre(org_id=id)
            g.s.add(of)
        try:
            mx = int(f["max"]) if f.get("max", "").strip() else None
            jq = date.fromisoformat(f["jusqua"]) if f.get("jusqua") else None
            if mx is not None and not 0 <= mx <= 1_000_000:
                raise ValueError
        except ValueError:
            raise Refus("Limite ou date invalide.")
        actif = f.get("actif") == "1"
        if id == g.u.org_id and (not actif or jq and jq < date.today()):
            raise Refus("Vous ne pouvez pas suspendre votre propre entreprise.")
        of.actif, of.max_vehicules, of.jusqua, of.note = actif, mx, jq, f.get("note", "").strip()[:300]
        of.sans = [m for m in offre.MODULES if m not in f.getlist("modules")]
        noter(g.s, id, QUI, "Modification", "offre", resume="Offre : " + ("active" if actif else "suspendue") + (f", jusqu'au {jq:%d/%m/%Y}" if jq else "") + (f", {mx} véhicules" if mx is not None else "")
              + (", sans " + ", ".join(offre.MODULES[m] for m in of.sans) if of.sans else ""))
        g.s.commit()
        return retour(f"Offre de {x.nom} enregistrée.")

    @app.post("/super/entreprises/<int:id>/lien")
    @reserve
    def super_lien(id):
        x = org_ou_404(id)
        u = g.s.scalar(select(User).where(User.org_id == id, User.role == "admin", User.actif).order_by(User.id).limit(1))
        if not u:
            raise Refus("Cette entreprise n'a pas d'administrateur actif.")
        noter(g.s, id, QUI, "Création", "acces", u.id, resume=f"Nouveau lien d'accès pour {u.nom}")
        l, envoye = o.inviter_lien(u, x.nom)
        return retour(f"Nouveau lien pour {u.nom} ({u.email})." + (" Il est aussi parti par e-mail." if envoye else ""), l)

    @app.post("/super/entreprises/<int:id>/supprimer")
    @reserve
    def super_supprimer(id):
        x = org_ou_404(id)
        if id == g.u.org_id or offre.ouverte(offre.lire(g.s, id)):
            raise Refus("Suspendez d'abord cette entreprise.")
        if request.form.get("confirme", "").strip() != x.nom:
            raise Refus("Le nom recopié ne correspond pas. Rien n'a été supprimé.")
        nom, membres = x.nom, select(User.id).where(User.org_id == id)
        g.s.execute(delete(Lien).where(Lien.user_id.in_(membres)))
        g.s.execute(delete(Super).where(Super.user_id.in_(membres)))
        for t in (Vu, Position, EtatGps, Evenement, Boitier, Code, Fichier, Rappel, Envoi, Journal, Doc, Offre, User):
            g.s.execute(delete(t).where(t.org_id == id))
        g.s.execute(delete(Org).where(Org.id == id))
        g.s.commit()
        return retour(f"{nom} et toutes ses données ont été supprimées.")
