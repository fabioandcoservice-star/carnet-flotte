"""Calcul des échéances, identique à celui de l'écran (static/app.js, fonctions rate, estKm, due)."""
import math
from calendar import monthrange
from datetime import date, timedelta


def jour(s):
    try:
        return date.fromisoformat(s) if s else None
    except (TypeError, ValueError):
        return None


def plus_mois(d, m):
    n = d.month - 1 + int(m)
    a, mo = d.year + n // 12, n % 12 + 1
    return date(a, mo, min(d.day, monthrange(a, mo)[1]))


def rythme(v, entrees):
    """Km par jour : relevés espacés d'au moins 30 jours, sinon l'estimation saisie."""
    r = [(e["date"], e["km"]) for e in entrees if e.get("km") and e.get("date")]
    if v.get("km") is not None and v.get("kmDate"):
        r.append((v["kmDate"], v["km"]))
    r.sort()
    if len(r) > 1:
        j = (jour(r[-1][0]) - jour(r[0][0])).days
        if j >= 30 and r[-1][1] > r[0][1]:
            return (r[-1][1] - r[0][1]) / j
    return (v.get("kmMonth") or 0) / 30.4


def echeance(v, t, r, auj):
    """Renvoie (date ou None, km restants ou None), ou None si rien n'est calculable."""
    if t.get("kind") == "doc":
        d = jour(t.get("due"))
        return (d, None) if d else None
    dates, reste = [], None
    if t.get("months") and jour(t.get("lastDate")):
        dates.append(plus_mois(jour(t["lastDate"]), t["months"]))
    if t.get("km") and t.get("lastKm") is not None and v.get("km") is not None:
        passes = max(0, (auj - jour(v["kmDate"])).days) if jour(v.get("kmDate")) else 0
        reste = t["lastKm"] + t["km"] - math.floor(v["km"] + r * passes + 0.5)
        if reste <= 0:
            dates.append(auj - timedelta(days=1))
        elif r > 0:
            dates.append(auj + timedelta(days=min(36500, math.ceil(reste / r))))
    if dates:
        return min(dates), reste
    return (None, reste) if reste is not None else None
