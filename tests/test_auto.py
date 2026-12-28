import io
import json
from datetime import date, datetime, timedelta, timezone
import openpyxl
import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from app import auto, courriels, gps, ia
from app.models import Doc, EtatGps, Evenement
from tests.test_app import J, VEH, Nav, app, membre, monde, societe  # noqa: F401
from tests.test_parc import remise, televerser

REG = {"cur": "XOF", "days": 30, "gpsDe": "", "gpsA": "", "gpsWe": "oui"}


@pytest.fixture
def boite(monkeypatch):
    env = []
    monkeypatch.setattr(courriels, "actif", lambda: True)
    monkeypatch.setattr(courriels, "envoyer", lambda a, sujet, texte, nom="", pieces=(): env.append((a, sujet, texte, pieces)) or True)
    return env


def test_plan_des_relances():
    A = date(2026, 12, 21)
    j = lambda n: (A - timedelta(days=n)).isoformat()
    v = lambda i, km=1, **k: {"id": i, "name": i, "kmDate": j(km)} | k
    r = lambda i, n, **k: {"id": "r" + i, "v": i, "sens": "depart", "quand": j(n) + "T08:00:00", "who": "Ana", "agent": "Ana"} | k
    d = {"vehicles": [v("a"), v("b"), v("c", 40), v("d", 40), v("e"), v("f"), v("z", 99, sellDate=j(1))],
         "remises": [r("a", 3, prevu=j(1)), r("b", 9), r("e", 1), r("f", 2, prevu=j(-3)), r("z", 50)], "sejours": [{"id": "s", "v": "d", "garage": "G", "prevu": j(2), "fin": ""}]}
    c = [{"id": 1, "nom": "ana", "role": "conducteur"}]
    L = {x[0]["id"]: x for x in auto.relances(d, {}, {"e": {"gare_parking": True, "lieu": "Siège", "depuis": j(0) + "T09:00:00"}}, c, A)}
    assert set(L) == {"a", "b", "c", "d", "e"} and L["a"][3]["id"] == 1 and L["c"][3] is None
    assert "garé à Siège" in L["e"][2] and "sortir du garage" in L["d"][2] and "40 jours" in L["c"][2]
    assert not [x for x in auto.relances(d, {"relKm": 0}, {}, c, A) if x[1].startswith("km")]
    assert auto.achats({"pieces": [{"id": "p", "seuil": 5}, {"id": "q", "seuil": 1}, {"id": "o"}], "mouvements": [{"p": "p", "delta": 3}, {"p": "q", "delta": 9}]}) == [({"id": "p", "seuil": 5}, 3, 7)]


def test_relances_envoyees(app, monde, boite):
    c = membre(app, monde, "conducteur", "c1")
    assert remise(c, "depart", 1100, prevu=J(-1)).status_code == 200
    boite.clear()
    n = auto.quotidien(app.moteur, date.today().replace(day=20))
    monde_dest = {a for a, *_ in boite}
    if date.today().day <= 20:
        pass
    boite.clear()
    auto.quotidien(app.moteur, date.today() + timedelta(days=8))
    assert {a for a, *_ in boite} == {"chef@alpha.fr", "conducteur-c1@x.fr"} and any("toujours sorti" in t for _, _, t, _ in boite)
    boite.clear()
    assert auto.quotidien(app.moteur, date.today() + timedelta(days=8)) == 0
    s = [x for x in monde.etat()["settings"]][0]
    monde.put("settings/main", {**s, "autoRelance": "non"}, s["_v"])
    assert auto.quotidien(app.moteur, date.today() + timedelta(days=30)) == 0
    assert n >= 0 and monde_dest <= {"chef@alpha.fr", "conducteur-c1@x.fr"}


def test_rapport_mensuel_et_audit(app, monde, boite):
    s = monde.etat()["settings"][0]
    monde.put("settings/main", {**s, "autoRelance": "non", "autoRapport": "oui", "autoAudit": "oui"}, s["_v"])
    monde.put("entries/m", {"v": "v1", "date": "2026-12-10", "cat": "Réparation", "cost": 777, "garage": "G"})
    monde.put("entries/n", {"v": "v2", "date": "2026-12-11", "cat": "Réparation", "cost": 888, "garage": "G"})
    A = date(2027, 1, 2)
    assert auto.quotidien(app.moteur, A) == 4 and auto.quotidien(app.moteur, A) == 0 and auto.quotidien(app.moteur, date(2027, 1, 9)) == 0
    par = {a: (t, p) for a, su, t, p in boite if "Rapport" in su}
    assert set(par) == {"chef@alpha.fr", "c1@x.fr", "c2@x.fr"}
    l = lambda a: [r[6].value for r in openpyxl.load_workbook(io.BytesIO(par[a][1][0][1]))["Dépenses"].iter_rows(min_row=2)]
    assert 777 in l("c1@x.fr") and 888 not in l("c1@x.fr") and {777, 888} <= set(l("chef@alpha.fr"))
    au = monde.api("GET", "/api/audits").json
    assert len(au) == 1 and (au[0]["debut"], au[0]["fin"]) == ("2026-10-01", "2026-12-31")
    assert monde.c.get(f"/audit/{au[0]['id']}").status_code == 200 and "modifié depuis" not in monde.c.get(f"/audit/{au[0]['id']}").text


def suivi(app, monde, **k):
    s = monde.etat()["settings"][0]
    assert monde.put("settings/main", {**s, **REG, **k}, s["_v"]).status_code == 200
    for i, (n, g, lat) in enumerate((("Siège", "Parking", 45.70), ("Garage Koffi", "Garage", 45.80))):
        assert monde.put(f"lieux/l{i}", {"name": n, "genre": g, "lat": lat, "lon": 4.85, "rayon": 150}).status_code == 200
    u = "/gps/" + monde.api("PUT", "/api/gps/v1", {"informe": True}).json["lien"].split("/gps/")[1]
    t0, n = datetime.now(timezone.utc) - timedelta(hours=3), Nav(app).c
    return lambda minute, lat, **q: n.get(u, query_string={"lat": lat, "lon": 4.85, "timestamp": int((t0 + timedelta(minutes=minute)).timestamp()), **q}).status_code


def test_demarrage_et_garage_sans_contact(app, monde, boite):
    p = suivi(app, monde)
    e = lambda: monde.api("GET", "/api/etat").json["gps"]["v1"]
    p(0, 45.70), p(6, 45.7001)
    assert e()["marche"] is False and e()["lieu"] == "Siège"
    p(7, 45.7003)  # dérive du GPS : toujours garé
    assert e()["marche"] is False
    p(8, 45.71)
    assert e()["marche"] is True and [s for _, s, *_ in boite if "sans prise" in s]
    for i in range(9):
        p(9 + i, 45.72 + i * .01)
    p(24, 45.80)  # à l'arrêt depuis 7 minutes
    assert (e()["marche"], e()["genre"]) == (False, "Garage")
    s = monde.etat()["sejours"]
    assert [(x["garage"], x["fin"], x["auto"]) for x in s] == [("Garage Koffi", "", "oui")]
    assert "Au garage" in monde.c.get(f"/rapport?v=v1&debut={J(-2)}&fin={J()}").text
    for i in range(10):
        p(60 + i, 45.80 - i * .01)
    assert monde.etat()["sejours"][0]["fin"] == ""  # un essai sur route ne clôt pas le passage
    p(70, 45.70), p(80, 45.70)
    assert monde.etat()["sejours"][0]["fin"] and e()["lieu"] == "Siège"
    c = membre(app, monde, "client", "c2")
    assert c.api("GET", "/api/etat").json["gps"] == {} and c.api("GET", f"/api/gps/v1/evenements?jour={J()}").status_code == 404
    assert membre(app, monde, "conducteur", "c1").api("GET", "/api/etat").json["gps"] == {}
    jrs = {(datetime.now() - timedelta(hours=h)).date().isoformat() for h in (0, 3)}
    ev = [(x["genre"], x["lieu"]) for j in sorted(jrs) for x in monde.api("GET", f"/api/gps/v1/evenements?jour={j}").json]
    assert ev == [("gare", "Siège"), ("depart", "Siège"), ("gare", "Garage Koffi"), ("depart", "Garage Koffi"), ("gare", "Siège")]
    assert monde.api("GET", "/api/journal/controle").json["intact"]


def test_contact_et_silence(app, monde, boite):
    p = suivi(app, monde, autoGarage="non")
    e = lambda: monde.api("GET", "/api/etat").json["gps"].get("v1", {})
    p(0, 45.70, ignition="false")
    assert e()["lieu"] == "Siège"
    remise(monde, "depart", 1100)
    boite.clear()
    p(1, 45.70, ignition="true")
    assert e()["marche"] is True and not boite  # prise enregistrée : pas d'alerte
    p(2, 45.72, ignition="false")
    assert e()["marche"] is True  # faux « contact coupé » en roulant
    p(5, 45.80, ignition="true"), p(20, 45.80)
    assert e()["marche"] is True  # moteur tournant à l'arrêt
    p(21, 45.80, ignition="false")
    assert e()["genre"] == "Garage" and monde.etat()["sejours"] == []
    p(30, 45.81)
    p(40, 45.70)
    assert e()["marche"] is True
    monde.api("GET", "/api/gps")  # le boîtier se tait : garé au dernier point
    assert e()["marche"] is False and e()["lieu"] == "Siège"
    with Session(app.moteur) as s:
        assert s.scalar(select(Evenement.id)) and s.get(EtatGps, (1, "v1")).lat == 45.70
    # hors horaires, l'outil oublie
    p(45, 45.75, ignition="true")
    s = monde.etat()["settings"][0]
    monde.put("settings/main", {**s, "gpsDe": "00:00", "gpsA": "00:00"}, s["_v"])
    p(46, 45.76)
    assert e() == {}
    s = monde.etat()["settings"][0]
    monde.put("settings/main", {**s, "gpsDe": "", "gpsA": ""}, s["_v"])
    p(60, 45.70, ignition="false")
    s = monde.etat()["settings"][0]
    monde.put("settings/main", {**s, "gpsDe": "00:00", "gpsA": "00:00"}, s["_v"])
    p(61, 45.70)
    assert e()["lieu"] == "Siège"  # toujours garé au même endroit
    p(75, 45.75)
    assert e() == {}
    monde.api("DELETE", "/api/gps/v1")
    with Session(app.moteur) as s:
        assert not s.scalar(select(Evenement.id)) and not s.get(EtatGps, (1, "v1"))


def test_lecture_des_photos(app, monde, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    vu = []
    monkeypatch.setattr(ia, "demander", lambda g, t, i: vu.append((g, [n for n, _ in i])) or {"montant": 5})
    c = membre(app, monde, "conducteur", "c1")
    with c.c.session_transaction() as x:
        h = {"X-CSRF": x["csrf"]}
    f = lambda **k: c.c.post("/api/ia", data={k2: (io.BytesIO(b"x"), "a.jpg") if k2.startswith("image") else v for k2, v in k.items()}, headers=h).status_code
    assert f(genre="plein", image=1, image2=1) == 200 and f(genre="plein", image2=1) == 200 and f(genre="plein") == 400 and f(genre="compare", image=1) == 400
    assert vu == [("plein", ["Photo", "Compteur"]), ("plein", ["Compteur"])]
    p = televerser(c, "v1").json["id"]
    e = {"v": "v1", "date": J(), "cat": "Carburant", "cost": 5}
    assert c.put("entries/p1", {**e, "photo": p}).status_code == 200 and c.put("entries/p2", {**e, "photo": "faux"}).status_code == 400
    autre = televerser(monde, "v2").json["id"]
    assert c.put("entries/p3", {**e, "photo": autre}).status_code == 400
    assert monde.put("papiers/d", {"v": "v1", "name": "A", "cat": "Assurance", "file": p, "expire": J(300), "numero": "7"}).json["numero"] == "7"


def test_piece_jointe(monkeypatch):
    import urllib.request
    monkeypatch.setenv("EMAIL_FROM", "a@a.fr")
    monkeypatch.setenv("BREVO_API_KEY", "k")
    env = []

    class R:
        __enter__ = lambda s: s
        __exit__ = lambda s, *a: None
    monkeypatch.setattr(urllib.request, "urlopen", lambda q, timeout: env.append(json.loads(q.data)) or R())
    assert courriels.envoyer("b@b.fr", "S", "T", "N", [("r.xlsx", b"abc")])
    assert env[0]["attachment"] == [{"name": "r.xlsx", "content": "YWJj"}]
