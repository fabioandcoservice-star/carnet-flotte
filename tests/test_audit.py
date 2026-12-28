from datetime import date, timedelta
from app import audit
from sqlalchemy.orm import Session
from app.models import Doc
from tests.test_app import J, VEH, Nav, app, membre, monde, societe  # noqa: F401
from tests.test_super import regler  # noqa: F401

A = date(2026, 12, 20)
jr = lambda n: (A - timedelta(days=n)).isoformat()


def base(**k):
    v = {"id": "v", "name": "V", "plate": "P", "tank": 50, "value": 1000, "km": 20000, "kmDate": jr(1), "tasks": []}
    return {c: [] for c in ("entries", "remises", "campagnes", "scans", "equipements")} | {"vehicles": [v]} | k


def calc(d, **k):
    r = audit.calculer(d, A - timedelta(days=90), A, A, **k)
    return r, {c["code"]: c for c in r["constats"]}


def plein(i, j, km, q, c=None, **k):
    return {"id": f"e{i}", "v": "v", "date": jr(j), "cat": "Carburant", "km": km, "qty": q, "cost": q * 2 if c is None else c, "garage": "S", **k}


def test_carburant_calcule_a_la_main():
    # 7 L/100 d'habitude ; un plein de 60 L dans 50 L ; un plein à 10 L/100 sur 500 km
    E = [plein(i, 80 - i * 8, 10000 + i * 500, 35) for i in range(6)] + [plein(6, 20, 13000, 60), plein(7, 10, 13500, 50)]
    r, c = calc(base(entries=E))
    assert c["reservoir"]["montant"] == 20 and len(c["reservoir"]["lignes"]) == 1  # 10 L × 2
    assert c["conso"]["montant"] == 30 and len(c["conso"]["lignes"]) == 1  # 3 L/100 × 500 km × 2, sans recompter le premier
    assert r["totaux"] == {"perte": 50, "justifier": 0, "valeur": 0}


def test_km_sans_conducteur_et_cout():
    R = lambda s, km, j: {"id": f"r{j}", "v": "v", "sens": s, "km": km, "quand": jr(j) + "T08:00:00", "who": s, "equip": [{"name": "Cric", "etat": "Manquant"}]}
    d = base(remises=[R("depart", 100, 30), R("retour", 200, 29), R("depart", 215, 20), R("retour", 300, 19), R("depart", 500, 10)])
    r, c = calc(d)
    assert c["km"]["montant"] is None and c["km"]["sans_montant"] == 1 and any("coût au kilomètre" in l for l in r["limites"])
    assert calc(d, cout_km=2)[1]["km"]["montant"] == 400  # 200 km × 2, les 15 km sont tolérés
    assert c["equipements"]["lignes"][0]["detail"] == "Cric : manquant"


def test_depenses_une_seule_fois():
    x = {"v": "v", "date": jr(5), "cat": "Réparation", "cost": 100}
    r, c = calc(base(entries=[x | {"id": "a"}, x | {"id": "b"}, x | {"id": "c", "cost": 40, "garage": "G"}, x | {"id": "d", "date": jr(200)}]))
    assert c["doublons"]["montant"] == 100 and c["justificatif"]["montant"] == 100 and r["totaux"]["justifier"] == 200 and r["depenses"] == 240
    assert "Compteurs incohérents" not in [q["titre"] for q in r["constats"]]


def test_inventaire_papiers_vide():
    d = base(campagnes=[{"id": "c", "name": "I", "done": jr(3), "attendus": ["v", "parti"]}])
    d["vehicles"][0] |= {"tasks": [{"id": "t", "kind": "doc", "name": "Assurance", "due": jr(4)}], "patente": "1", "patenteAn": 2025}
    r, c = calc(d)
    assert c["inventaire"]["montant"] == 1000 and r["totaux"]["perte"] == 0 and len(c["papiers"]["lignes"]) == 2
    d["scans"] = [{"c": "c", "v": "v"}]
    assert "inventaire" not in calc(d)[1]
    d["vehicles"][0]["sellDate"] = jr(1)
    assert calc(d)[0]["constats"] == [] and calc(d)[0]["vehicules"] == 0


def test_routes(app, monde):
    monde.put("entries/e1", {"v": "v1", "date": J(-3), "cat": "Entretien", "cost": 350}, 1)
    q = {"debut": J(-90), "fin": J(), "titre": "T <b>"}
    eq = membre(app, monde, "equipe", "")
    assert eq.api("POST", "/api/audits", q).status_code == 403 and Nav(app).c.get("/audit/x").status_code == 401
    assert monde.api("POST", "/api/audits", {**q, "debut": J(5)}).status_code == 400
    i = monde.api("POST", "/api/audits", q).json["id"]
    x = monde.api("GET", f"/api/audits/{i}").json
    assert x["resultat"]["totaux"]["justifier"] == 450 and "traces" in [c["code"] for c in x["resultat"]["constats"]]
    p = {"code": "justificatif", "statut": "Terminé", "resp": "Awa", "date": J(9), "reponse": "=ok"}
    assert monde.api("PUT", f"/api/audits/{i}/plan", {**p, "statut": "?"}).status_code == 400
    assert monde.api("PUT", f"/api/audits/{i}/plan", p).status_code == 200
    h = monde.c.get(f"/audit/{i}").text
    assert "T &lt;b&gt;" in h and "Awa" in h and "modifié depuis" not in h and "fictives" not in h
    assert "Entretien" in monde.c.get(f"/audit/{i}.csv").text
    assert monde.api("GET", "/api/audits").json[0]["faits"] == 1
    # le rapport ne bouge plus, et une retouche en base se voit
    monde.put("entries/e9", {"v": "v1", "date": J(-1), "cat": "Autre", "cost": 999})
    assert monde.api("GET", f"/api/audits/{i}").json["resultat"] == x["resultat"]
    assert monde.api("POST", "/api/audits", q).json["totaux"]["justifier"] == 1449
    with Session(app.moteur) as s:
        d = s.get(Doc, (1, "audits", i))
        d.data = {**d.data, "auteur": "Autre"}
        s.commit()
    assert "modifié depuis" in monde.c.get(f"/audit/{i}").text
    b = societe(app, "beta")
    assert b.c.get(f"/audit/{i}").status_code == 404 and b.api("DELETE", f"/api/audits/{i}").status_code == 404
    assert monde.api("PUT", f"/api/audits/{i}", {"data": {}}).status_code in (404, 405)
    assert monde.api("DELETE", f"/api/audits/{i}").status_code == 200
    b.put("vehicles/b1", {**VEH, "client": ""})
    regler(monde, 2, modules=["ia"])
    assert b.api("POST", "/api/audits", q).status_code == 403


def test_demo(app, monde):
    from tests.test_super import form2  # noqa: F401
    assert monde.form2("/super/entreprises", {"societe": "Démo", "nom": "D", "email": "d@d.fr", "cur": "XOF", "demo": "1"}).status_code == 302
    n = Nav(app)
    n.form("/acces/" + monde.c.get("/super").text.split("/acces/")[1].split("<")[0], mdp="motdepasse-long")
    i = n.api("POST", "/api/audits", {"debut": J(-180), "fin": J()}).json
    r = n.api("GET", f"/api/audits/{i['id']}").json["resultat"]
    c = {x["code"]: x for x in r["constats"]}
    assert {"inventaire", "km", "reservoir", "conso", "papiers", "entretien", "usage", "equipements", "doublons", "justificatif", "reparations"} <= set(c)
    assert len(c["km"]["lignes"]) == 3 and len(c["reservoir"]["lignes"]) == 2 and len(c["conso"]["lignes"]) == 3 and "compteur" not in c
    print({k: (len(x["lignes"]), x["montant"]) for k, x in c.items()}, r["totaux"], r["depenses"], r["cout_km"])
    assert "Données fictives" in n.c.get(f"/audit/{i['id']}").text
    s = n.etat()["settings"][0]
    assert n.put("settings/main", {**s, "demo": ""}, s["_v"]).json["demo"] == "oui"
