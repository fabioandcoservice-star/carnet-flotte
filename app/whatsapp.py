"""Messages WhatsApp par l'API Cloud de Meta. Hors conversation ouverte, seuls des modèles approuvés peuvent partir."""
import hashlib
import hmac
import json
import logging
import os
import re
import unicodedata
import urllib.error
import urllib.request
from flask import jsonify, request
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from . import offre
from .journal import noter
from .models import Doc, Envoi, maintenant

log = logging.getLogger(__name__)
CORPS = {
    "rappel": ("flotte_rappel", "Bonjour {{1}}, voici le point d'entretien de vos véhicules suivis par {{2}} : {{3}}. Contactez-nous pour convenir d'une date. Répondez STOP pour ne plus recevoir ces rappels.",
               ["Claire", "Atelier Horizon", "Kangoo (AB-123-CD), Assurance : à faire d'ici le 05/01/2027"]),
    "alerte": ("flotte_alerte", "Alerte de votre parc {{1}} : {{2}}. Ouvrez Carnet de flotte pour voir le détail.",
               ["Atelier Horizon", "Kangoo (AB-123-CD) a été signalé en panne, voyant moteur allumé"]),
}
PREFIXE_0 = {"33", "32", "212", "243"}  # pays où le 0 initial disparaît à l'international


def actif():
    return bool(os.getenv("WHATSAPP_TOKEN") and os.getenv("WHATSAPP_PHONE_ID"))


def indicatif(conf):
    return conf.get("indicatif") or ("225" if conf.get("cur") == "XOF" else "33")


def numero(tel, ind):
    """Numéro international sans signe, ou None. En Côte d'Ivoire, le 0 initial est conservé."""
    t = re.sub(r"\(0\)", "", str(tel or ""))
    if re.search(r"[^\d\s+().\-/]", t):
        return None
    plus, n = t.strip().startswith("+"), re.sub(r"\D", "", t)
    if n.startswith("00"):
        plus, n = True, n[2:]
    if not plus:
        n = ind + (n[1:] if ind in PREFIXE_0 and n.startswith("0") else n)
    if n.startswith("225") and len(n) != 13 or n.startswith("33") and len(n) != 11:
        return None
    return n if 9 <= len(n) <= 15 else None


def _api(chemin, corps):
    """Renvoie (réponse, None) ou (None, message d'erreur)."""
    q = urllib.request.Request(f"https://graph.facebook.com/{os.getenv('WHATSAPP_VERSION', 'v26.0')}/{chemin}", json.dumps(corps).encode(),
                               {"Authorization": "Bearer " + os.environ["WHATSAPP_TOKEN"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=20) as r:
            return json.loads(r.read()), None
    except urllib.error.HTTPError as e:
        try:
            x = json.loads(e.read())["error"]
            m = f"{x.get('code')} : {(x.get('error_data') or {}).get('details') or x.get('message')}"
        except (ValueError, KeyError, TypeError, AttributeError):
            m = f"erreur {e.code}"
    except (OSError, ValueError):
        m = "WhatsApp injoignable"
    log.warning("WhatsApp : %s", m)
    return None, m[:200]


def propre(x, n):
    """Meta refuse les retours à la ligne et les longues suites d'espaces dans une variable."""
    x = " ".join(str(x).split()) or "-"
    return x if len(x) <= n else x[:n - 1].rstrip() + "…"


def quota_ok(s, org_id):
    d = maintenant().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return s.scalar(select(func.count()).select_from(Envoi).where(Envoi.org_id == org_id, Envoi.quand >= d)) < int(os.getenv("WHATSAPP_QUOTA_MENSUEL", "500"))


def envoyer(s, org_id, modele, tel, variables, nom):
    """Envoie un modèle et l'inscrit au journal. Renvoie None si Meta l'a accepté, sinon la raison."""
    if not actif():
        return "WhatsApp n'est pas configuré sur le serveur"
    if not offre.a(s, org_id, "whatsapp"):
        return "Le module WhatsApp n'est pas inclus dans votre offre"
    if not quota_ok(s, org_id):
        return "Quota mensuel de messages WhatsApp atteint"
    r, err = _api(f"{os.environ['WHATSAPP_PHONE_ID']}/messages", {
        "messaging_product": "whatsapp", "to": tel, "type": "template",
        "template": {"name": os.getenv(f"WHATSAPP_MODELE_{modele.upper()}", CORPS[modele][0]), "language": {"code": os.getenv("WHATSAPP_LANGUE", "fr")},
                     "components": [{"type": "body", "parameters": [{"type": "text", "text": propre(v, 650 if i == len(variables) - 1 else 80)} for i, v in enumerate(variables)]}]}})
    if err:
        return err
    try:
        ident = r["messages"][0]["id"]
    except (KeyError, IndexError, TypeError):
        return "Réponse inattendue de WhatsApp"
    s.add(Envoi(id=ident[:200], org_id=org_id, nom=nom[:120]))
    noter(s, org_id, "WhatsApp", "Envoi", "whatsapp", resume=f"Message envoyé à {nom}")
    s.commit()
    return None


def alerter(moteur, org_id, texte):
    """Alerte immédiate au numéro de l'équipe, s'il est renseigné. À lancer hors de la requête."""
    if not actif():
        return
    try:
        with Session(moteur) as s:
            d = s.get(Doc, (org_id, "settings", "main"))
            conf = d.data if d else {}
            n = numero(conf.get("waAdmin"), indicatif(conf)) if conf.get("waAdmin") else None
            if n:
                envoyer(s, org_id, "alerte", n, [conf.get("brand") or "Carnet de flotte", texte], "l'équipe")
    except Exception:
        log.exception("Alerte WhatsApp non envoyée")


def creer_modeles():
    """Soumet les deux modèles à l'approbation de Meta."""
    for nom, corps, ex in CORPS.values():
        r, err = _api(f"{os.environ['WHATSAPP_WABA_ID']}/message_templates", {
            "name": nom, "language": "fr", "category": "UTILITY", "components": [{"type": "BODY", "text": corps, "example": {"body_text": [ex]}}]})
        print(nom, ":", err or r.get("status", "envoyé"))


def _stop(s, tel):
    """STOP vaut pour toutes les entreprises, car elles partagent le même numéro d'envoi."""
    confs = {d.org_id: d for d in s.scalars(select(Doc).where(Doc.coll == "settings"))}
    for d in s.scalars(select(Doc).where(Doc.coll == "clients").order_by(Doc.org_id, Doc.id)).all():
        c = confs.get(d.org_id)
        if d.data.get("wa") == "oui" and numero(d.data.get("phone"), indicatif(c.data if c else {})) == tel:
            d.data, d.version = {**d.data, "wa": ""}, d.version + 1
            noter(s, d.org_id, "WhatsApp", "Désinscription", "clients", d.id, resume=f"{d.data['name']} a répondu STOP", champs={"wa": ["oui", ""]})
    for c in confs.values():
        if c.data.get("waAdmin") and numero(c.data["waAdmin"], indicatif(c.data)) == tel:
            c.data, c.version = {**c.data, "waAdmin": ""}, c.version + 1
            noter(s, c.org_id, "WhatsApp", "Désinscription", "settings", "main", resume="Le numéro de l'équipe a répondu STOP")


def brancher(o):
    app = o.app

    @app.get("/whatsapp/retour")
    def whatsapp_verifier():
        j = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
        if j and hmac.compare_digest(request.args.get("hub.verify_token", "").encode(), j.encode()):
            return request.args.get("hub.challenge", ""), 200, {"Content-Type": "text/plain"}
        return "", 403

    @app.post("/whatsapp/retour", endpoint="whatsapp_recevoir")
    def recevoir():
        cle, b = os.getenv("WHATSAPP_APP_SECRET", ""), request.get_data()
        if not cle or not hmac.compare_digest(request.headers.get("X-Hub-Signature-256", "").encode(), b"sha256=" + hmac.new(cle.encode(), b, hashlib.sha256).hexdigest().encode()):
            return "", 403
        j = request.get_json(force=True, silent=True) or {}
        with Session(o.db) as s:
            for e in j.get("entry") or []:
                for c in e.get("changes") or []:
                    v = c.get("value") or {}
                    for m in v.get("messages") or []:
                        t = (m.get("text") or {}).get("body") or (m.get("button") or {}).get("text") or ""
                        t = "".join(x for x in unicodedata.normalize("NFD", t.lower()) if x.isalpha() or x == " ").split()
                        if t and t[0] in ("stop", "arret", "arreter", "arretez", "desabonner", "desinscrire") and len(t) <= 4:
                            _stop(s, str(m.get("from", "")))
                    for x in v.get("statuses") or []:
                        d = s.get(Envoi, str(x.get("id", ""))[:200])
                        if d and x.get("status") in ("delivered", "read", "failed") and d.statut not in ("failed", "read", x["status"]):
                            d.statut = x["status"]
                            if d.statut == "failed":
                                err = (x.get("errors") or [{}])[0]
                                noter(s, d.org_id, "WhatsApp", "Échec", "whatsapp", resume=f"Message non remis à {d.nom} : {err.get('title') or err.get('code') or 'raison inconnue'}")
            s.commit()
        return "", 200

    @app.post("/api/whatsapp/test")
    @o.acces("admin")
    def whatsapp_test():
        from flask import g
        o.freiner(f"wa:{g.u.org_id}", 5)
        d = o.lire("settings", "main")
        conf = d.data if d else {}
        n = numero(conf.get("waAdmin"), indicatif(conf))
        if not n:
            raise o.Refus("Enregistrez d'abord un numéro d'équipe valide dans Réglages.")
        err = envoyer(g.s, g.u.org_id, "alerte", n, [conf.get("brand") or g.u.org.nom, "ceci est un message de test"], "l'équipe (test)")
        if err:
            raise o.Refus(f"WhatsApp a refusé l'envoi. {err}", 502)
        return jsonify(ok=True)
