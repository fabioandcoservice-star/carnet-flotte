"""Ce que le super admin accorde à chaque entreprise : statut, modules, limites."""
from datetime import date
from .models import Offre

MODULES = {"ia": "Expert IA", "gps": "GPS et carte", "whatsapp": "WhatsApp", "inventaire": "Inventaire du parc et stock", "passeport": "Passeport public", "importer": "Import Excel", "audit": "Audit de parc"}


def lire(s, org_id):
    """Sans ligne enregistrée, tout est ouvert."""
    return s.get(Offre, org_id) or Offre(org_id=org_id, actif=True, sans=[], max_vehicules=None, jusqua=None, note="")


def ouverte(o):
    return bool(o.actif) and (not o.jusqua or o.jusqua >= date.today())


def a(s, org_id, module):
    o = lire(s, org_id)
    return ouverte(o) and module not in (o.sans or [])
