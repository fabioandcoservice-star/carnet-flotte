"""Rappels d'échéances : une fois par étape, à l'équipe et, si l'option est activée, aux clients."""
import logging
import os
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from . import courriels, offre, whatsapp
from .models import Doc, Evenement, Fichier, Org, Position, Rappel, User, maintenant
from .regles import echeance, jour, rythme

log = logging.getLogger(__name__)
fr = lambda d: d.strftime("%d/%m/%Y")


def delai(t, conf, jours):
    """Nombre de jours d'avance, réglable par type d'échéance."""
    n = t["name"].lower()
    k = "alVt" if "technique" in n else "alAss" if "assurance" in n else "alStat" if "stationnement" in n else "alPat" if "patente" in n else None
    return jours if k is None or conf.get(k) is None else conf[k]


def a_signaler(v, entrees, jours, auj, conf={}):
    """Liste (clé d'étape, phrase) pour un véhicule."""
    r, out = rythme(v, entrees), []
    for t in v.get("tasks") or []:
        rdv = jour(t.get("rdv"))
        if rdv and rdv >= auj:
            if (rdv - auj).days <= 2:
                lieu = f" chez {t['garage']}" if t.get("garage") else ""
                out.append((f"{t['id']}:rdv:{rdv}", f"{t['name']} : rendez-vous le {fr(rdv)}{lieu}"))
            continue
        e = echeance(v, t, r, auj)
        if not e or not e[0]:
            continue
        n = (e[0] - auj).days
        cycle = t.get("due") if t.get("kind") == "doc" else f"{t.get('lastDate')}/{t.get('lastKm')}"
        if n < 0:
            etape, phrase = f"retard{min(4, -n // 7)}", "à faire dès que possible"
        elif n <= 7:
            etape, phrase = "7j", f"à faire d'ici le {fr(e[0])}"
        elif n <= delai(t, conf, jours) or "vidange" in t["name"].lower() and e[1] is not None and e[1] <= (500 if conf.get("alVid") is None else conf["alVid"]):
            etape, phrase = "prevu", f"à prévoir vers le {fr(e[0])}"
        else:
            continue
        out.append((f"{t['id']}:{cycle}:{etape}", f"{t['name']} : {phrase}"))
    return out


def _reserver(s, org, qui, items):
    """Réserve les rappels avant l'envoi : deux exécutions simultanées n'envoient pas deux fois."""
    pris = []
    for v, cle, phrase in items:
        k = f"{qui}|{v['id']}|{cle}"[:200]
        if s.get(Rappel, (org.id, k)):
            continue
        s.add(Rappel(org_id=org.id, cle=k))
        try:
            s.commit()
            pris.append((v, k, phrase))
        except IntegrityError:
            s.rollback()
    return pris


def _tenter(s, org, qui, items, envoi):
    """Réserve, envoie, et libère la réservation en cas d'échec pour réessayer plus tard."""
    pris = _reserver(s, org, qui, items)
    if not pris:
        return 0
    if envoi(pris):
        return 1
    s.rollback()
    s.execute(delete(Rappel).where(Rappel.org_id == org.id, Rappel.cle.in_([k for _, k, _ in pris])))
    s.commit()
    return 0


nom_v = lambda v: f"{v['name']}{' (' + v['plate'] + ')' if v.get('plate') else ''}"


def _whatsapp(s, org, qui, tel, items, contact, marque, nom):
    """Un seul message par destinataire, avec toutes ses nouvelles échéances."""
    def envoi(pris):
        par, l, n = defaultdict(list), [], 0
        for v, _, p in pris:
            par[nom_v(v)].append(p)
        for k, ps in par.items():
            x = f"{k}, {', '.join(ps)}"
            if l and n + len(x) > 560:
                l.append(f"et {len(par) - len(l)} autre(s) véhicule(s)")
                break
            l.append(x)
            n += len(x) + 3
        return whatsapp.envoyer(s, org.id, "rappel", tel, [contact, marque, " ; ".join(l)], nom) is None
    return _tenter(s, org, qui, items, envoi) if tel and whatsapp.quota_ok(s, org.id) else 0


def _envoyer(s, org, qui, dest, items, sujet, intro, fin, marque):
    if not dest or not courriels.actif():
        return 0
    return _tenter(s, org, qui, items, lambda pris: courriels.envoyer(dest, sujet, _texte(pris, intro, fin), marque))


def _texte(pris, intro, fin):
    par = defaultdict(list)
    for v, _, phrase in pris:
        par[nom_v(v)].append("- " + phrase)
    return intro + "\n\n" + "\n\n".join(k + "\n" + "\n".join(l) for k, l in par.items()) + "\n\n" + fin


def lancer(moteur, auj=None):
    auj, total = auj or date.today(), 0
    if not courriels.actif() and not whatsapp.actif():
        log.warning("Rappels non envoyés : ni e-mail ni WhatsApp configurés")
        return 0
    base = os.getenv("BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or ""
    with Session(moteur, expire_on_commit=False) as s:
        for org in s.scalars(select(Org)).all():
            if not offre.ouverte(offre.lire(s, org.id)):
                continue
            d = defaultdict(dict)
            for x in s.scalars(select(Doc).where(Doc.org_id == org.id, Doc.coll.in_(["vehicles", "entries", "settings", "clients", "equipements"]))):
                d[x.coll][x.id] = x.data | {"id": x.id}
            conf = d["settings"].get("main", {})
            marque, jours = conf.get("brand") or org.nom, conf.get("days") or 30
            ent = defaultdict(list)
            for e in d["entries"].values():
                ent[e["v"]].append(e)
            for e in d["equipements"].values():  # un équipement périssable suit la même règle qu'un papier
                if e.get("expire") and e["v"] in d["vehicles"]:
                    v = d["vehicles"][e["v"]]
                    v["tasks"] = (v.get("tasks") or []) + [{"id": e["id"], "kind": "doc", "name": e["name"], "due": e["expire"]}]
            for v in d["vehicles"].values():  # patente et stationnement valent pour une année civile
                for k, nom in (("patente", "Patente"), ("station", "Carte de stationnement")):
                    if v.get(k) and v.get(k + "An"):
                        v["tasks"] = (v.get("tasks") or []) + [{"id": k, "kind": "doc", "name": f"{nom} {v[k + 'An']}, à renouveler", "due": f"{v[k + 'An']}-12-31"}]
            parc_actif = [v for v in d["vehicles"].values() if not v.get("sellDate") or v["sellDate"] > auj.isoformat()]
            items = [(v, c, p) for v in parc_actif for c, p in a_signaler(v, ent[v["id"]], jours, auj, conf)]
            if not items:
                continue
            for u in s.scalars(select(User).where(User.org_id == org.id, User.role == "admin", User.actif)).all():
                total += _envoyer(s, org, f"u{u.id}", u.email, items, "Échéances de vos véhicules",
                                  f"Bonjour {u.nom},\n\nVoici les nouvelles échéances à traiter.", f"Ouvrir le planning : {base}", marque)
            ind = whatsapp.indicatif(conf)
            if whatsapp.actif() and offre.a(s, org.id, "whatsapp"):
                if conf.get("waAdmin"):
                    total += _whatsapp(s, org, "wa", whatsapp.numero(conf["waAdmin"], ind), items, "à toute l'équipe", marque, "l'équipe")
                for c in d["clients"].values() if conf.get("waClients") == "oui" else ():
                    if c.get("wa") == "oui":
                        total += _whatsapp(s, org, f"w{c['id']}", whatsapp.numero(c.get("phone"), ind), [i for i in items if i[0].get("client") == c["id"]], c.get("contact") or c["name"], marque, c["name"])
            if conf.get("mailClients") != "oui":
                continue
            for c in d["clients"].values():
                total += _envoyer(s, org, f"c{c['id']}", c.get("email"), [i for i in items if i[0].get("client") == c["id"]],
                                  "Entretien de vos véhicules",
                                  f"Bonjour{' ' + c['contact'] if c.get('contact') else ''},\n\nVoici le point d'entretien de vos véhicules, pour vous éviter une immobilisation imprévue.",
                                  f"Contactez-nous pour convenir d'une date qui vous arrange.\n\nBien à vous,\n{marque}", marque)
    log.info("Rappels : %s message(s)", total)
    return total


def nettoyage(moteur):
    """Efface les positions de plus de 60 jours et les fichiers envoyés mais jamais enregistrés."""
    with Session(moteur) as s:
        s.execute(delete(Position).where(Position.quand < maintenant() - timedelta(days=60)))
        s.execute(delete(Evenement).where(Evenement.quand < maintenant() - timedelta(days=60)))
        utiles = set()
        for x in s.scalars(select(Doc).where(Doc.coll.in_(["vehicles", "papiers", "remises", "entries"]))):
            d = x.data
            utiles |= {d.get("photo"), d.get("photoKm"), d.get("file"), d.get("sign"), *(d.get("photos") or {}).values()}
        vieux = s.scalars(select(Fichier.id).where(Fichier.quand < maintenant() - timedelta(days=2))).all()
        for i in vieux:
            if i not in utiles:
                s.execute(delete(Fichier).where(Fichier.id == i))
        s.commit()


def demarrer(moteur):
    """Repère les arrêts toutes les 5 minutes. Le reste toutes les heures, entre 8 h et 20 h. Les envois déjà faits ne sont pas répétés."""
    from . import auto, gps

    def boucle():
        n = 0
        while True:
            for f in (gps.arrets, *((nettoyage, lancer, auto.quotidien) if n % 12 == 0 else ())):
                try:
                    if f in (gps.arrets, nettoyage) or 8 <= datetime.now().hour < 20:
                        f(moteur)
                except Exception:
                    log.exception("Tâche automatique interrompue")
            n += 1
            time.sleep(300)
    threading.Thread(target=boucle, daemon=True, name="rappels").start()
