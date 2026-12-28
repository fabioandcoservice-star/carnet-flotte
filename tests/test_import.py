import io
from datetime import date, datetime
import openpyxl
from app.importer import deviner, en_date, en_nombre
from tests.test_app import J, app, membre, monde, societe  # noqa: F401

LISTE = ["Marque de véhicules", "Le type", "Le numéro de châssis", "Le numéro minéralogique", "La couleur", "La date d'acquisition", "La date de mise en service", "La date d'affectation",
         "Le lieu d'affectation", "La date de la visite technique", "Numéro de la carte grise", "Numéro de la patente de l'année en cours", "Numéro de la carte de stationnement de l'année en cours",
         "La panne", "Les pièces changées après la réparation", "La vidange à chaque 5 000 Kilomètres", "La date d'échéance de l'assurance"]


def envoyer(n, b, nom="parc.xlsx"):
    with n.c.session_transaction() as x:
        h = {"X-CSRF": x["csrf"]}
    return n.c.post("/api/import/lire", data={"fichier": (io.BytesIO(b), nom)}, headers=h)


def xlsx(*l):
    w = openpyxl.Workbook()
    for x in l:
        w.active.append(x)
    b = io.BytesIO()
    w.save(b)
    return b.getvalue()


def test_colonnes():
    assert deviner(LISTE) == ["marque", "type", "vin", "plate", "color", "buyDate", "serviceDate", "affDate", "affLieu", "ct", "carteGrise", "patente", "station", "panne", "pieces", "vidInt", "ins"]
    export = ["Véhicule", "Marque", "Modèle", "Type", "N° de châssis", "N° minéralogique", "Couleur", "Date d'acquisition", "Date de mise en service", "Date d'affectation", "Lieu d'affectation", "Visite technique",
              "N° de carte grise", "N° de patente", "Année patente", "N° carte de stationnement", "Année stationnement", "Échéance assurance", "Kilométrage", "Dernière vidange (km)", "Km avant vidange"]
    assert deviner(export) == ["name", "marque", "model", "type", "vin", "plate", "color", "buyDate", "serviceDate", "affDate", "affLieu", "ct", "carteGrise", "patente", "patenteAn", "station", "stationAn", "ins", "km", "lastKm", ""]


def test_valeurs():
    assert en_date("5/3/2026") == en_date("2026-03-05") == en_date("05.03.26") == "2026-03-05"
    assert en_date("46086") == "2026-03-05"
    assert [en_nombre(x) for x in ("12 500 km", "12.500", "12,5", "5\u202f000 Km")] == [12500, 12500, 12.5, 5000]


def test_import(app, monde):
    b = xlsx(["PARC AUTOMOBILE 2026"], [], LISTE + ["Kilométrage"],
             ["Toyota", "Pick-up", "JT1", "1234 AB 01", "Blanche", datetime(2025, 1, 10), "01/02/2025", "02/02/2025", "Bouaké", datetime(2027, 2, 1), "CG7", 778, "S1", "Clim", "Alternateur", 5000, "01/03/2027", "48 200"],
             ["Nissan", "", "", "1234ab01", "", "", "", "", "", "", "", "", "", "", "", "", "", 1],
             ["Kia", "", "", "99 ZZ", "", "31/02/2026"],
             ["Doublon", "", "", "AB1", "", "", "", "", "", "", "", "", "", "", "", "", "", 5])
    r = envoyer(monde, b).json
    assert len(r["lignes"]) == 4 and r["corr"][:4] == ["marque", "type", "vin", "plate"]
    q = {"lignes": r["lignes"], "corr": r["corr"], "client": "c1"}
    avant = len(monde.etat()["vehicles"])
    t = monde.api("POST", "/api/import/valider", {**q, "essai": True}).json
    assert [x["etat"] for x in t["bilan"]] == ["neuf", "erreur", "erreur", "erreur"] or [x["etat"] for x in t["bilan"]] == ["neuf", "erreur", "erreur", "ignore"]
    assert len(monde.etat()["vehicles"]) == avant  # l'essai n'écrit rien
    assert monde.api("POST", "/api/import/valider", {**q, "essai": False}).json["compte"]["neuf"] == 1
    e = monde.etat()
    v = [x for x in e["vehicles"] if x["vin"] == "JT1"][0]
    assert (v["name"], v["type"], v["km"], v["patente"], v["patenteAn"], v["buyDate"], v["serviceDate"], v["color"], v["client"]) == ("Toyota", "Utilitaire", 48200, "778", date.today().year, "2025-01-10", "2025-02-01", "#f2f4f4", "c1")
    d = {x["name"]: x for x in v["tasks"]}
    assert d["Assurance"]["due"] == "2027-03-01" and d["Visite technique"]["due"] == "2027-02-01" and d["Vidange et filtre à huile"]["km"] == 5000
    assert [a["lieu"] for a in e["affectations"]] == ["Bouaké"] and [i["what"] for i in e["issues"]] == ["Clim"] and "Alternateur" in v["note"]
    # deuxième passage : rien n'est créé en double
    assert monde.api("POST", "/api/import/valider", {**q, "essai": False}).json["compte"]["neuf"] == 0
    c = monde.api("POST", "/api/import/valider", {**q, "maj": True, "lignes": [r["lignes"][0]], "essai": False}).json
    assert c["compte"]["identique"] == 1 and len(monde.etat()["affectations"]) == 1
    assert monde.api("GET", "/api/journal/controle").json["intact"]


def test_import_refus(app, monde):
    c = membre(app, monde, "client", "c1")
    assert envoyer(c, b"x").status_code == 403
    assert envoyer(monde, b"PK\x03\x04zut").status_code == 400 and envoyer(monde, b"\xd0\xcf\x11\xe0").status_code == 400
    assert envoyer(monde, b"bonjour;salut\n1;2", "a.csv").status_code == 400
    r = envoyer(monde, "Marque;Immatriculation;Km\nPeugeot;P1;1 200\n".encode("cp1252"), "a.csv").json
    assert r["lignes"] == [["Peugeot", "P1", "1 200"]]
    v = lambda **k: monde.api("POST", "/api/import/valider", {"lignes": r["lignes"], "corr": r["corr"], **k}).status_code
    assert v(corr=["marque", "marque", ""]) == 400 and v(corr=["marque", "", ""]) == 400 and v(lignes=[[1]]) == 400 and v() == 200
    m = monde.c.get("/modele-import.xlsx")
    w = openpyxl.load_workbook(io.BytesIO(m.data))
    assert "" not in deviner([x.value for x in w["Véhicules"][1]])
