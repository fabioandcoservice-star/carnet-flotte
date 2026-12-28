"""Remplit une entreprise neuve de données fictives, pour montrer l'outil et un audit."""
import random
from datetime import date, datetime, timedelta
from .models import Doc
from .schemas import SCHEMAS, nettoyer

PARC = [("Hilux 01", "Toyota", "Hilux", "Utilitaire", "Diesel", 80, 14500000), ("Hilux 02", "Toyota", "Hilux", "Utilitaire", "Diesel", 80, 13800000), ("Corolla 01", "Toyota", "Corolla", "Voiture", "Essence", 50, 9200000),
        ("Duster 01", "Dacia", "Duster", "Voiture", "Diesel", 50, 8700000), ("Duster 02", "Dacia", "Duster", "Voiture", "Diesel", 50, 8100000), ("L200 01", "Mitsubishi", "L200", "Utilitaire", "Diesel", 75, 12500000),
        ("Hiace 01", "Toyota", "Hiace", "Utilitaire", "Diesel", 70, 15200000), ("Accent 01", "Hyundai", "Accent", "Voiture", "Essence", 45, 5600000), ("Camion 01", "Isuzu", "NPR", "Camion", "Diesel", 100, 24000000), ("Moto 01", "Yamaha", "Crux", "Moto", "Essence", 11, 750000)]
QUI = ["Awa K.", "Moussa T.", "Yao B.", "Mariam S.", "Serge D."]


def remplir(s, org_id, par, cur="XOF"):
    r, auj, n = random.Random(7), date.today(), [0]
    J = lambda k: (auj - timedelta(days=k)).isoformat()
    prix = 1 if cur == "XOF" else 1 / 655.957
    F = lambda x: round(x * prix) if cur == "XOF" else round(x * prix, 2)

    def add(coll, d, plus=None):
        n[0] += 1
        i = f"demo{n[0]}"
        s.add(Doc(org_id=org_id, coll=coll, id=i, data=nettoyer(SCHEMAS[coll], d) | (plus or {}), version=1, par=par))
        return i
    ids, releves = [], []
    for k, (nom, ma, mo, ty, en, res, val) in enumerate(PARC):
        km0, pas = r.randrange(20000, 90000), {7: 90, 9: 330}.get(k) or r.randrange(500, 620)
        km, plein = km0, []
        for sem in range(24):
            km += pas + r.randrange(-20, 20) if k != 7 else pas
            plein.append((168 - sem * 7, km))
        T = [{"id": "as", "kind": "doc", "name": "Assurance", "due": J(23) if k == 3 else J(-40 - 11 * k), "months": 12}, {"id": "vt", "kind": "doc", "name": "Visite technique", "due": J(9) if k in (1, 8) else J(-60 - 7 * k), "months": 12},
             {"id": "vi", "kind": "rev", "name": "Vidange et filtre à huile", "km": 5000, "months": 12, "lastKm": km - (6900 if k in (0, 5) else 1500 + 200 * k), "lastDate": J(70)}]
        v = add("vehicles", {"name": nom, "marque": ma, "model": mo, "type": ty, "fuel": en, "tank": res, "value": F(val), "plate": f"{1200 + k * 37} XX 01", "vin": f"FICTIF{k:011d}", "parking": ["Parking du siège", "Parking annexe"][k % 2], "color": ["#f2f4f4", "#c3cbce", "#20262a", "#b3262e"][k % 4], "km": km, "kmDate": J(7),
                             "tasks": T, "patente": f"P-{k:03d}", "patenteAn": auj.year, "driver": QUI[k % 5]})
        ids.append((v, km))
        releve = lambda jj, plein=plein: next(x for j, x in reversed(plein) if j >= jj)
        releves.append(releve)
        for q, (j, x) in enumerate(plein):
            conso = {"Camion": 15, "Moto": 2.6, "Utilitaire": 7.8}.get(ty, 7.2)
            l = round((pas * conso / 100) * r.uniform(.95, 1.05), 1)
            if (k, q) in ((0, 15), (5, 18), (6, 20)):
                l = round(l * 1.32, 1)
            if (k, q) in ((2, 17), (4, 21)):
                l = res + 14
            add("entries", {"v": v, "date": J(j), "cat": "Carburant", "label": "Plein", "qty": l, "km": x, "cost": F(l * (875 if en == "Essence" else 715)), "garage": "" if (k + q) % 9 == 0 else "Station du Plateau"})
        for h in range(3 if k == 5 else 1):
            add("entries", {"v": v, "date": J(30 + 40 * h), "cat": "Réparation", "label": ["Alternateur", "Pompe à eau", "Embrayage"][h], "cost": F(145000 + 60000 * h), "garage": "" if k == 5 and h else "Garage Central", "pieces": ["Alternateur", "Pompe à eau", "Kit embrayage"][h]})
        if k == 6:
            for _ in range(2):
                add("entries", {"v": v, "date": J(44), "cat": "Pneus", "label": "Remplacement de pneus", "rp": "Pneu", "rpos": "Arrière gauche, arrière droit", "rnb": 2, "rref": "195/75 R16", "km": releve(44), "cost": F(118000), "garage": "Pneus Express"})
        prec = km - 1400
        for h in range(3):
            d = {"v": v, "who": QUI[(k + h) % 5], "energie": 75, "sign": "demo", "equip": [{"name": "Extincteur", "etat": "Manquant" if k == 2 and h == 2 else "Présent"}, {"name": "Triangle", "etat": "Présent"}]}
            dep = prec + (260 if (k, h) in ((0, 2), (4, 1)) else 3)
            for sens, x, jj, hh in (("depart", dep, 60 - 18 * h, 8), ("retour", dep + 380, 58 - 18 * h, 18)):
                add("remises", d | {"sens": sens, "km": x}, {"quand": datetime.combine(auj - timedelta(days=jj), datetime.min.time().replace(hour=hh)).isoformat(), "agent": "Démonstration", "depart": "", "reserve": "", "sign": ""})
            prec = dep + 380
        add("affectations", {"v": v, "lieu": ["Siège", "Direction régionale Nord", "Direction régionale Ouest"][k % 3], "who": QUI[k % 5], "date": J(200)})
        add("equipements", {"v": v, "name": "Extincteur", "qty": 1, "expire": J(35) if k == 8 else J(-200)})
    for k, (jj, p) in {1: (150, "Avant gauche, avant droit"), 0: (160, "Arrière gauche, arrière droit")}.items():
        v, km = ids[k]
        for h in (0, 1):
            add("entries", {"v": v, "date": J(jj - 140 * h), "cat": "Pneus", "label": "Remplacement de pneus", "rp": "Pneu", "rpos": p, "rnb": 2, "rref": "265/65 R17", "km": releves[k](jj - 140 * h), "cost": F(190000), "garage": "Pneus Express"})
    add("sejours", {"v": ids[5][0], "garage": "Garage Central", "motif": "Voyant moteur, diagnostic", "debut": J(2), "prevu": J(-2)})
    add("sejours", {"v": ids[0][0], "garage": "Garage Central", "motif": "Alternateur", "debut": J(33), "fin": J(30)})
    v, km = ids[3]
    add("remises", {"v": v, "sens": "depart", "who": QUI[3], "km": km, "energie": 100, "mission": "Mission à Bouaké", "prevu": J(-1), "sign": "demo", "equip": []}, {"quand": datetime.combine(auj - timedelta(days=1), datetime.min.time().replace(hour=7)).isoformat(), "agent": "Démonstration", "depart": "", "reserve": "", "sign": ""})
    c = add("campagnes", {"name": "Inventaire annuel", "done": J(12)}, {"attendus": [i for i, _ in ids], "debut": J(14) + "T08:00"})
    for k, (v, _) in enumerate(ids):
        if k not in (7, 9):
            add("scans", {"c": c, "v": v, "etat": "ok", "lieu": "Siège"}, {"quand": J(13) + "T09:00", "agent": "Démonstration"})
    add("issues", {"v": ids[5][0], "what": "Voyant moteur allumé", "sev": "À réparer vite", "date": J(3), "who": QUI[0]})
