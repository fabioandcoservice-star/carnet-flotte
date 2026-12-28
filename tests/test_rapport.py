import io
from datetime import date, timedelta
import openpyxl
from app import rapport
from app.rappels import a_signaler
from tests.test_app import J, VEH, Nav, app, membre, monde, societe  # noqa: F401
from tests.test_parc import remise

A = date(2026, 12, 31)


def test_calculs_a_la_main():
    v = {"id": "v", "name": "V", "tasks": [], "parking": "Siège"}
    e = lambda i, d, c, cat="Réparation", **k: {"id": i, "v": "v", "date": d, "cat": cat, "cost": c} | k
    r = lambda s, d, km, **k: {"v": "v", "sens": s, "quand": d + "T08:00:00", "km": km, "who": "Ana"} | k
    d = {"vehicles": [v], "entries": [e("a", "2026-12-02", 100, garage="G1", km=1000, rp="Pneu", rpos="Avant"), e("b", "2026-12-20", 50, garage="G1 ", km=1400), e("c", "2026-12-21", 30, "Carburant", qty=20), e("d", "2026-11-30", 999), e("e", "2026-12-28", 10, km=1500, rp="Pneu", rpos="Avant"), e("z", "2026-12-28", None, "Relevé km", km=1500)],
         "remises": [r("depart", "2026-12-05", 1100, mission="Bouaké"), r("retour", "2026-12-08", 1200), r("depart", "2026-12-30", 1500, mission="Bouaké")],
         "sejours": [{"v": "v", "garage": "G1", "debut": "2026-12-08", "fin": "2026-12-10"}], "issues": [], "affectations": [{"v": "v", "lieu": "Nord", "date": "2026-12-01"}]}
    x = rapport.calculer(d, date(2026, 12, 1), A, A)
    f = x["fiches"][0]
    assert x["total"] == 190 and dict(f["four"]) == {"G1": 150, "Non indiqué": 40} and dict(f["cat"]) == {"Réparation": 160, "Carburant": 30}
    assert f["km"] == 500 and f["parkm"] == .38 and f["litres"] == 20
    assert (f["garage"], f["mission"], f["libre"]) == (3, 5, 23)  # 8-10 ; 5-7 et 30-31 ; le 8 compté au garage
    assert [p["tenu"] for p in f["pieces"]] == [None, 500] and len(f["mouvements"]) == 6
    assert (f["etat"], f["detail"][:11]) == ("En mission", "Ana, Bouaké")
    y = rapport.calculer(d, date(2026, 11, 1), A, A)
    assert y["mois"] == [["novembre 2026", 999], ["décembre 2026", 190]]


def test_situation_et_garage(app, monde):
    s = {"v": "v1", "garage": "Central", "debut": J(-2)}
    c = membre(app, monde, "client", "c1")
    assert c.put("sejours/s1", s).status_code == 403 and monde.put("sejours/s1", s).status_code == 200
    assert monde.put("sejours/s2", s).status_code == 409 and remise(monde, "depart", 1100).status_code == 409
    assert monde.put("sejours/s1", {**s, "fin": J(-5)}, 1).status_code == 400
    assert "Au garage" in monde.c.get(f"/rapport?v=v1&debut={J(-9)}&fin={J()}").text
    assert monde.put("sejours/s1", {**s, "fin": J(-1)}, 1).status_code == 200
    assert remise(monde, "depart", 1100, mission="Bouaké").status_code == 200
    assert remise(monde, "retour", 1200, parking="Annexe").status_code == 200
    assert [v["parking"] for v in monde.etat()["vehicles"] if v["id"] == "v1"] == ["Annexe"]
    assert [q["garage"] for q in c.etat()["sejours"]] == ["Central"]


def test_rapports_droits_et_excel(app, monde):
    q = f"?debut={J(-30)}&fin={J()}"
    monde.put("entries/x", {"v": "v1", "date": J(-1), "cat": "Autre", "cost": 5, "label": "=1+1", "garage": "<b>"})
    c, k = membre(app, monde, "client", "c1"), membre(app, monde, "conducteur", "c1")
    t = c.c.get("/rapport" + q).text
    assert "1 véhicule" in t and "&lt;b&gt;" in t and c.c.get("/rapport" + q + "&v=v2").status_code == 404
    assert k.c.get("/rapport" + q).status_code == 403 and k.c.get("/rapport.xlsx" + q).status_code == 403
    assert "2 véhicules" in monde.c.get("/rapport" + q).text and monde.c.get("/rapport?debut=x&fin=y").status_code == 400
    assert societe(app, "beta").c.get("/rapport" + q + "&v=v1").status_code == 404
    w = openpyxl.load_workbook(io.BytesIO(monde.c.get("/rapport.xlsx" + q).data))
    assert w.sheetnames == ["Synthèse", "Dépenses", "Mouvements", "Pièces", "Pannes", "Échéances"]
    l = [r for r in w["Dépenses"].iter_rows() if r[4].value == "=1+1"][0]
    assert l[4].data_type == "s" and l[6].value == 5 and l[2].is_date
    assert k.c.get("/carte/v1").status_code == 200 and k.c.get("/carte/v2").status_code == 404


def test_delais_par_type():
    d = lambda n: (A + timedelta(days=n)).isoformat()
    t = lambda n, j: {"id": n[:3], "kind": "doc", "name": n, "due": d(j)}
    v = {"km": 14600, "kmDate": A.isoformat(), "kmMonth": 30, "tasks": [t("Visite technique", 50), t("Assurance", 50), {"id": "vid", "kind": "rev", "name": "Vidange", "km": 5000, "lastKm": 10000}]}
    n = lambda **c: [x[1].split(" :")[0] for x in a_signaler(v, [], 30, A, c)]
    assert n() == ["Vidange"] and n(alVt=60) == ["Visite technique", "Vidange"] and n(alVid=300) == [] and n(alAss=0, alVid=400) == ["Vidange"]
