"""Ce que l'outil fait seul chaque jour : relances, rapport mensuel, audit trimestriel."""
import logging
import os
from collections import defaultdict
from datetime import date, timedelta
from sqlalchemy import select
from sqlalchemy.orm import Session
from . import courriels, offre, whatsapp
from .models import Doc, EtatGps, Org, User, maintenant
from .rappels import _tenter, nom_v
from .regles import jour

log = logging.getLogger(__name__)
fr = lambda d: d.strftime("%d/%m/%Y")


def relances(d, conf, etats, comptes, auj):
    """Liste (véhicule, clé, phrase, conducteur ou None). La clé change chaque semaine : une relance par semaine au plus."""
    V = {v["id"]: v for v in d["vehicles"] if not v.get("sellDate") or v["sellDate"] > auj.isoformat()}
    out, garage = [], {s["v"] for s in d["sejours"] if not s["fin"]}
    qui = lambda *noms: next((u for n in noms if n for u in comptes if u["nom"].strip().lower() == n.strip().lower()), None)
    der = {}
    for r in sorted(d["remises"], key=lambda r: r["quand"]):
        der[r["v"]] = r
    for i, r in der.items():
        if i not in V or r["sens"] != "depart":
            continue
        u, e, prevu = qui(r["who"], r.get("agent")), etats.get(i), jour(r.get("prevu"))
        depuis = (auj - date.fromisoformat(r["quand"][:10])).days
        if e and e["gare_parking"] and e["depuis"] > r["quand"]:
            out.append((V[i], f"garé|{r['id']}", f"garé à {e['lieu']}, mais le retour de {r['who']} n'est pas enregistré", u))
        elif prevu and prevu < auj:
            out.append((V[i], f"retour|{r['id']}|{(auj - prevu).days // 7}", f"retour prévu le {fr(prevu)}, toujours sorti avec {r['who']}", u))
        elif not prevu and depuis > 7:
            out.append((V[i], f"retour|{r['id']}|{depuis // 7}", f"sorti avec {r['who']} depuis {depuis} jours, sans date de retour", u))
    for s in d["sejours"]:
        p = jour(s.get("prevu"))
        if s["v"] in V and not s["fin"] and p and p < auj:
            out.append((V[s["v"]], f"garage|{s['id']}|{(auj - p).days // 7}", f"devait sortir du garage {s['garage']} le {fr(p)}", None))
    seuil = 15 if conf.get("relKm") is None else conf["relKm"]
    for i, v in V.items():
        k = jour(v.get("kmDate"))
        n = (auj - k).days if k else 0
        if seuil and k and n > seuil and i not in garage:
            r = der.get(i)
            out.append((v, f"km|{v['kmDate']}|{n // 7}", f"compteur non relevé depuis {n} jours", qui(r["who"] if r and r["sens"] == "depart" else None, v.get("driver"))))
    return out


def achats(d):
    """Pièces au niveau du seuil ou en dessous, avec une quantité proposée pour revenir au double du seuil."""
    out = []
    for p in d["pieces"]:
        n = sum(m["delta"] for m in d["mouvements"] if m["p"] == p["id"])
        if p.get("seuil") is not None and n <= p["seuil"]:
            out.append((p, n, max(1, p["seuil"] * 2 - n)))
    return out


def _docs(s, org, *colls):
    d = {c: [] for c in colls}
    for x in s.scalars(select(Doc).where(Doc.org_id == org, Doc.coll.in_(colls))):
        d[x.coll].append(x.data | {"id": x.id})
    return d


def quotidien(moteur, auj=None):
    auj, total = auj or date.today(), 0
    base = (os.getenv("BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if not courriels.actif() and not whatsapp.actif():
        return 0
    with Session(moteur, expire_on_commit=False) as s:
        for org in s.scalars(select(Org)).all():
            if not offre.ouverte(offre.lire(s, org.id)):
                continue
            c = s.get(Doc, (org.id, "settings", "main"))
            conf = c.data if c else {}
            marque = conf.get("brand") or org.nom
            comptes = [{"id": u.id, "nom": u.nom, "email": u.email, "role": u.role} for u in s.scalars(select(User).where(User.org_id == org.id, User.actif))]
            chefs = [u for u in comptes if u["role"] == "admin"]
            try:
                if conf.get("autoRelance", "oui") == "oui":
                    total += _relancer(s, org, conf, marque, comptes, chefs, base, auj)
                if auj.day <= 7 and conf.get("autoRapport") == "oui":
                    total += _rapports(s, org, conf, marque, chefs, auj)
                if auj.day <= 7 and auj.month in (1, 4, 7, 10) and conf.get("autoAudit") == "oui" and offre.a(s, org.id, "audit"):
                    total += _audit(s, org, conf, marque, chefs, base, auj)
            except Exception:
                s.rollback()
                log.exception("Automatisme interrompu pour l'entreprise %s", org.id)
    return total


def _relancer(s, org, conf, marque, comptes, chefs, base, auj):
    d = _docs(s, org.id, "vehicles", "remises", "sejours", "pieces", "mouvements")
    lim, etats = maintenant() - timedelta(minutes=30), {}
    from datetime import timezone
    for e in s.scalars(select(EtatGps).where(EtatGps.org_id == org.id)):
        if e.marche is False and e.depuis:
            etats[e.v] = {"gare_parking": e.genre == "Parking" and e.depuis < lim, "lieu": e.lieu, "depuis": e.depuis.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")}
    L, n = relances(d, conf, etats, comptes, auj), 0
    par = defaultdict(list)
    for v, k, p, u in L:
        if u and u["role"] == "conducteur":
            par[u["id"]].append((v, k, p))
    for i, l in par.items():
        u = next(u for u in comptes if u["id"] == i)
        n += _mail(s, org, f"r{i}", u["email"], l, "Votre véhicule : une saisie à faire", f"Bonjour {u['nom']},\n\nIl manque une information pour tenir le suivi à jour.", f"Cela prend une minute : {base}\n\nMerci,\n{marque}", marque)
    stock = [({"id": p["id"], "name": "Stock"}, f"stock|{q:g}|{x:g}", f"{p['name']} : il reste {x:g}, proposition d'achat {q:g}") for p, x, q in achats(d)] if offre.a(s, org.id, "inventaire") else []
    tout = [(v, k, p) for v, k, p, _ in L] + stock
    for u in chefs:
        n += _mail(s, org, f"r{u['id']}", u["email"], tout, "À relancer dans votre parc", f"Bonjour {u['nom']},\n\nVoici ce qui attend une saisie ou une décision. Les conducteurs qui ont un accès ont déjà été relancés.", f"Ouvrir l'outil : {base}", marque)
    if conf.get("waAdmin") and offre.a(s, org.id, "whatsapp") and whatsapp.actif():
        tel = whatsapp.numero(conf["waAdmin"], whatsapp.indicatif(conf))
        if tel:
            n += _tenter(s, org, "rw", tout, lambda pris: whatsapp.envoyer(s, org.id, "alerte", tel, [marque, " ; ".join(f"{nom_v(v)}, {p}" for v, _, p in pris)], "l'équipe") is None)
    return n


def _mail(s, org, qui, dest, items, sujet, intro, fin, marque, pieces=None):
    if not dest or not items or not courriels.actif():
        return 0

    def envoi(pris):
        l = "\n".join(f"- {nom_v(v)} : {p}" for v, _, p in pris)
        return courriels.envoyer(dest, sujet, f"{intro}\n\n{l}\n\n{fin}", marque, *([pieces] if pieces else []))
    return _tenter(s, org, qui, items, envoi)


def _rapports(s, org, conf, marque, chefs, auj):
    """Le rapport du mois passé, en Excel : tout le parc aux administrateurs, ses véhicules à chaque client."""
    from . import rapport
    fin = auj.replace(day=1) - timedelta(days=1)
    debut, n = fin.replace(day=1), 0
    d = _docs(s, org.id, "vehicles", "entries", "remises", "sejours", "issues", "affectations", "clients")
    mois = f"{rapport.MOIS[debut.month - 1]} {debut.year}"
    cibles = [(f"m{u['id']}", u["email"], u["nom"], None) for u in chefs] + [(f"mc{c['id']}", c.get("email"), c.get("contact") or c["name"], c["id"]) for c in d["clients"]]
    for cle, dest, nom, client in cibles:
        vs = [v for v in d["vehicles"] if (client is None or v.get("client") == client) and (not v.get("sellDate") or v["sellDate"] >= debut.isoformat())]
        if not dest or not vs:
            continue
        ids = {v["id"] for v in vs}
        r = rapport.calculer({c: [x for x in d[c] if x["v"] in ids] for c in ("entries", "remises", "sejours", "issues", "affectations")} | {"vehicles": vs}, debut, fin, auj)
        cur = conf.get("cur", "EUR")
        arg = rapport.argent(cur)
        retard = [f"{f['v']['name']}, {x['nom']}" for f in r["fiches"] for x in f["echeances"] if x["retard"]]
        items = [({"id": "rapport", "name": mois.capitalize()}, debut.isoformat()[:7], f"{len(vs)} véhicule(s), {arg(r['total'])} de dépenses, {r['km']:.0f} km relevés")]
        n += _mail(s, org, cle, dest, items, f"Rapport de vos véhicules, {mois}", f"Bonjour {nom},\n\nVoici le rapport du mois. Le détail est dans le fichier Excel joint : dépenses, mouvements, pièces, pannes et échéances.",
                   ("À faire en priorité : " + " ; ".join(retard[:10]) + ".\n\n" if retard else "Aucune échéance n'est dépassée.\n\n") + f"Bien à vous,\n{marque}", marque, [(f"rapport-{debut.isoformat()[:7]}.xlsx", rapport.classeur(r, cur))])
    return n


def _audit(s, org, conf, marque, chefs, base, auj):
    from . import audit, rapport
    if not chefs or not courriels.actif():
        return 0
    fin = auj.replace(day=1) - timedelta(days=1)
    debut = (fin.replace(day=1) - timedelta(days=32)).replace(day=1)
    ident = f"auto{debut.isoformat()[:7]}"
    x = s.get(Doc, (org.id, "audits", ident))
    if not x:
        x = audit.etablir(s, org, "Audit automatique", None, debut, fin, titre=f"Audit du trimestre, {rapport.MOIS[debut.month - 1]} à {rapport.MOIS[fin.month - 1]} {fin.year}", ident=ident, auj=auj)
        if not x:
            return 0
        s.commit()
    r, arg = x.data["resultat"], rapport.argent(conf.get("cur", "EUR"))
    p = f"{len(r['constats'])} constat(s), perte estimée {arg(r['totaux']['perte'])}, à justifier {arg(r['totaux']['justifier'])}"
    return sum(_mail(s, org, f"a{u['id']}", u["email"], [({"id": "audit", "name": x.data["titre"]}, ident, p)], "Votre audit trimestriel est prêt", f"Bonjour {u['nom']},\n\nL'audit du trimestre vient d'être établi.",
                     f"Lire le rapport : {base}/audit/{x.id}\n\nLes montants sont des estimations à vérifier.", marque) for u in chefs)
