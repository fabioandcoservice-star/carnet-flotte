"""Démarrage, arrêt et lieu de stationnement, déduits des positions et, si le boîtier l'envoie, du contact.

Un véhicule est « en marche » dès qu'il s'éloigne de 100 m de son point d'arrêt, ou quand le contact est mis.
Il est « garé » quand le contact est coupé, ou après 5 minutes sans bouger.
"""
import math
from datetime import date, timedelta, timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from .journal import noter
from .models import Boitier, Doc, EtatGps, Evenement, maintenant

PAUSE = timedelta(minutes=5)


def distance(a, b, c, d):
    """Mètres entre deux points."""
    p, q = math.radians(a), math.radians(c)
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(d - b) / 2) ** 2
    return 12742000 * math.asin(math.sqrt(min(1, h)))


def lieu_de(s, org, lat, lon):
    """Lieu enregistré le plus proche, si le point est dans son rayon."""
    l = [(distance(x.data["lat"], x.data["lon"], lat, lon), x.data) for x in s.scalars(select(Doc).where(Doc.org_id == org, Doc.coll == "lieux"))]
    l = [x for x in l if x[0] <= x[1]["rayon"]]
    return min(l, key=lambda x: x[0])[1] if l else None


def _evenement(s, e, genre, quand):
    s.add(Evenement(org_id=e.org_id, v=e.v, quand=quand, genre=genre, lieu=e.lieu or "", lat=e.lat, lon=e.lon))


def garer(s, e, quand):
    """Le véhicule vient de s'arrêter en (e.lat, e.lon)."""
    l = lieu_de(s, e.org_id, e.lat, e.lon)
    e.marche, e.depuis, e.lieu, e.genre = False, quand, l["name"] if l else "", l["genre"] if l else ""
    _evenement(s, e, "gare", quand)
    conf = s.get(Doc, (e.org_id, "settings", "main"))
    if conf and conf.data.get("autoGarage", "oui") == "non":
        return
    v = s.get(Doc, (e.org_id, "vehicles", e.v))
    if not v:
        return
    jour = quand.replace(tzinfo=timezone.utc).astimezone().date().isoformat()
    ouvert = next((x for x in s.scalars(select(Doc).where(Doc.org_id == e.org_id, Doc.coll == "sejours")) if x.data["v"] == e.v and not x.data["fin"]), None)
    if ouvert and ouvert.data.get("auto") == "oui" and ouvert.data["garage"] != e.lieu:
        ouvert.data, ouvert.version = {**ouvert.data, "fin": max(jour, ouvert.data["debut"])}, ouvert.version + 1
        noter(s, e.org_id, "GPS", "Modification", "sejours", ouvert.id, e.v, f"{v.data['name']} a quitté le garage {ouvert.data['garage']}"[:300], {"fin": ["", ouvert.data["fin"]]})
        ouvert = None
    if e.genre == "Garage" and not ouvert:
        import secrets
        x = Doc(org_id=e.org_id, coll="sejours", id="g" + secrets.token_hex(8), version=1, par=None,
                data={"v": e.v, "garage": e.lieu[:120], "motif": "", "debut": jour, "prevu": "", "fin": "", "note": "Détecté par GPS", "auto": "oui"})
        s.add(x)
        noter(s, e.org_id, "GPS", "Création", "sejours", x.id, e.v, f"{v.data['name']} est arrivé au garage {e.lieu}"[:300])


def etat(s, org, v):
    e = s.get(EtatGps, (org, v))
    if not e:
        e = EtatGps(org_id=org, v=v, marche=None, contact=None, lieu="", genre="")
        s.add(e)
    return e


def suivre(s, org, v, lat, lon, quand, contact):
    """Met à jour l'état avec une position. Renvoie True si le véhicule vient de démarrer."""
    e, demarre = etat(s, org, v), False
    if contact is not None:
        e.contact = contact
    if e.lat is None:
        e.lat, e.lon, e.bouge = lat, lon, quand
        if contact:
            e.marche, e.depuis = True, quand
        elif contact is False:
            garer(s, e, quand)
        return False
    m = distance(e.lat, e.lon, lat, lon)
    if e.marche:
        if m >= 30:
            e.lat, e.lon, e.bouge = lat, lon, quand
        # un « contact coupé » alors que le véhicule avance est une erreur du boîtier
        if contact is False and m < 100:
            garer(s, e, quand)
        elif not e.contact and quand - e.bouge >= PAUSE:
            garer(s, e, e.bouge)
    elif contact or m >= 100:
        demarre = e.marche is False
        _evenement(s, e, "depart", quand) if demarre else None
        e.marche, e.depuis, e.lieu, e.genre, e.lat, e.lon, e.bouge = True, quand, "", "", lat, lon, quand
    elif e.marche is None and (contact is False or quand - e.bouge >= PAUSE):
        garer(s, e, e.bouge)
    return demarre


def oublier(s, org, v, lat, lon):
    """Hors des horaires de suivi : si le véhicule bouge, on ne sait plus, et on ne garde rien."""
    e = s.get(EtatGps, (org, v))
    if e and e.lat is not None and (e.marche is not False or distance(e.lat, e.lon, lat, lon) >= 100):
        e.marche, e.contact, e.lat, e.lon, e.lieu, e.genre, e.depuis = None, None, None, None, "", "", None


def arrets(moteur, org=None):
    """Beaucoup de boîtiers se taisent à l'arrêt : sans nouvelle depuis 10 minutes, le véhicule est garé."""
    with Session(moteur) as s:
        lim = maintenant() - timedelta(minutes=10)
        q = select(EtatGps.org_id, EtatGps.v).where(EtatGps.marche.isnot(False), EtatGps.lat.isnot(None), EtatGps.bouge < lim)
        for o, v in s.execute(q.where(EtatGps.org_id == org) if org else q).all():
            s.get(Doc, (o, "vehicles", v), with_for_update=True)
            b = s.get(Boitier, (o, v), with_for_update=True, populate_existing=True)
            e = s.get(EtatGps, (o, v), populate_existing=True)
            if b and e and e.marche is not False and e.lat is not None and e.bouge < lim and not (e.contact and b.quand and e.bouge > maintenant() - timedelta(hours=2)):
                garer(s, e, e.bouge)
            s.commit()


def publics(s, org, vs):
    """État affichable, par véhicule."""
    ms = lambda q: int(q.replace(tzinfo=timezone.utc).timestamp() * 1000) if q else None
    return {e.v: {"marche": e.marche, "depuis": ms(e.depuis), "lieu": e.lieu, "genre": e.genre} for e in s.scalars(select(EtatGps).where(EtatGps.org_id == org)) if e.v in vs and e.marche is not None}
