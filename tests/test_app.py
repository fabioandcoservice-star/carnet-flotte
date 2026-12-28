import re
from datetime import date, timedelta
import pytest
from app import create_app, courriels, ia, rappels
from app.regles import echeance, plus_mois

J = lambda n=0: (date.today() + timedelta(days=n)).isoformat()
VEH = {"name": "Kangoo", "plate": "AB-1", "type": "Utilitaire", "fuel": "Diesel", "km": 1000, "kmDate": J(-5), "client": "c1", "value": 9000,
       "tasks": [{"id": "t1", "kind": "doc", "name": "Assurance", "due": J(5), "months": 12, "price": 700}]}


@pytest.fixture
def app(tmp_path, monkeypatch):
    for k in ("CODE_INSCRIPTION", "PRODUCTION", "ANTHROPIC_API_KEY", "BREVO_API_KEY", "SMTP_HOST", "EMAIL_FROM", "INSCRIPTION"):
        monkeypatch.delenv(k, raising=False)
    return create_app(f"sqlite:///{tmp_path}/t.db", rappels_auto=False)


class Nav:
    def __init__(s, app):
        s.c = app.test_client()

    def form(s, url, **d):
        j = re.search(r'name="csrf" value="([^"]+)"', s.c.get(url).text)
        return s.c.post(url, data={**d, "csrf": j[1]})

    def api(s, m, url, corps=None):
        with s.c.session_transaction() as x:
            j = x.get("csrf", "")
        return s.c.open(url, method=m, json=corps, headers={"X-CSRF": j})

    def put(s, chemin, data, version=None):
        return s.api("PUT", "/api/" + chemin, {"data": data, "version": version})

    def etat(s):
        return s.api("GET", "/api/etat").json["docs"]


def societe(app, nom):
    n = Nav(app)
    assert n.form("/inscription", societe=nom, nom="Chef", email=f"chef@{nom}.fr", mdp="motdepasse-long").status_code == 302
    return n


def membre(app, chef, role, client):
    r = chef.api("POST", "/api/acces", {"nom": role, "email": f"{role}-{client}@x.fr", "role": role, "client": client})
    assert r.status_code == 200, r.json
    n = Nav(app)
    assert n.form("/acces/" + r.json["lien"].split("/acces/")[1], mdp="motdepasse-long").status_code == 302
    return n


@pytest.fixture
def monde(app):
    a = societe(app, "alpha")
    for c in ("c1", "c2"):
        assert a.put(f"clients/{c}", {"name": c, "email": f"{c}@x.fr", "note": "secret"}).status_code == 200
    assert a.put("vehicles/v1", VEH).status_code == 200
    assert a.put("vehicles/v2", {**VEH, "client": "c2"}).status_code == 200
    a.put("entries/e1", {"v": "v1", "date": J(-3), "cat": "Entretien", "cost": 100})
    a.put("entries/e2", {"v": "v2", "date": J(-3), "cat": "Entretien", "cost": 100})
    return a


def test_entreprises_etanches(app, monde):
    b = societe(app, "beta")
    assert b.etat()["vehicles"] == []
    assert b.put("entries/x", {"v": "v1", "date": J(), "cat": "Autre"}).status_code == 404
    b.api("DELETE", "/api/vehicles/v1")
    b.put("vehicles/v1", {**VEH, "name": "à beta", "client": ""})
    assert {v["name"] for v in monde.etat()["vehicles"]} == {"Kangoo"}
    uid = monde.api("GET", "/api/acces").json[0]["id"]
    assert b.api("PUT", f"/api/acces/{uid}", {"role": "equipe", "actif": False}).status_code == 404
    assert b.api("POST", f"/api/acces/{uid}/lien", {}).status_code == 404


def test_client_ne_voit_que_les_siens(app, monde):
    c = membre(app, monde, "client", "c1")
    d = c.etat()
    assert [v["id"] for v in d["vehicles"]] == ["v1"] and [e["id"] for e in d["entries"]] == ["e1"]
    assert [x["id"] for x in d["clients"]] == ["c1"] and "note" not in d["clients"][0]
    # écritures interdites
    assert c.put("entries/z", {"v": "v2", "date": J(), "cat": "Autre"}).status_code == 404
    assert c.put("entries/e1", {"v": "v1", "date": J(), "cat": "Autre"}, 1).status_code == 403
    assert c.put("entries/e2", {"v": "v1", "date": J(), "cat": "Autre"}, 1).status_code == 403
    for u in ("entries/e1", "vehicles/v1", "clients/c1"):
        assert c.api("DELETE", "/api/" + u).status_code == 403
    assert c.put("clients/c1", {"name": "x"}, 1).status_code == 403
    assert c.put("settings/main", {"cur": "XOF"}, 1).status_code == 403
    assert c.put("vehicles/v9", VEH).status_code == 404
    assert c.put("vehicles/v2", {**VEH, "km": 2000, "kmDate": J()}).status_code == 404
    assert c.api("GET", "/api/acces").status_code == 403 and c.api("GET", "/api/export").status_code == 403
    # relevé : seul le compteur change
    assert c.put("vehicles/v1", {**VEH, "name": "pirate", "km": 1500, "kmDate": J()}).status_code == 200
    v = [v for v in monde.etat()["vehicles"] if v["id"] == "v1"][0]
    assert (v["name"], v["km"], v["value"]) == ("Kangoo", 1500, 9000)
    assert c.put("vehicles/v1", {**VEH, "km": 10, "kmDate": J()}).status_code == 400
    # signalement : impossible de le clore soi-même
    assert c.put("issues/i1", {"v": "v1", "what": "bruit", "sev": "À surveiller", "date": J(), "done": J()}).json["done"] == ""


def test_conducteur_sans_les_couts(app, monde):
    d = membre(app, monde, "conducteur", "c1").etat()
    assert "cost" not in d["entries"][0] and "value" not in d["vehicles"][0] and "price" not in d["vehicles"][0]["tasks"][0]


def test_conflits(app, monde):
    r = {"v": "v1", "who": "Ana", "from": J(1), "to": J(3)}
    assert monde.put("bookings/b1", r).status_code == 200
    assert monde.put("bookings/b2", {**r, "from": J(3), "to": J(4)}).status_code == 409
    assert monde.put("bookings/b3", {**r, "from": J(4), "to": J(4)}).status_code == 200
    assert monde.put("vehicles/v1", VEH, 1).status_code == 200
    assert monde.put("vehicles/v1", VEH, 1).status_code == 412


def test_donnees_refusees(app, monde):
    for x in ({"km": -1}, {"km": "x"}, {"type": "Fusée"}, {"kmDate": "31/12/2026"}, {"name": ""}, {"color": "red;"}, {"tasks": [{"id": "<b>"}]}):
        assert monde.put("vehicles/n1", {**VEH, **x}).status_code == 400, x
    assert monde.put("autre/n1", {}).status_code == 404


def test_connexion_et_liens(app, monde):
    n = Nav(app)
    assert "Se connecter" in n.c.get("/").text and n.api("GET", "/api/etat").status_code == 401
    assert n.c.post("/connexion", data={"email": "chef@alpha.fr", "mdp": "motdepasse-long"}).status_code == 403  # sans jeton
    for _ in range(8):
        assert n.form("/connexion", email="chef@alpha.fr", mdp="faux").status_code == 401
    assert n.form("/connexion", email="chef@alpha.fr", mdp="motdepasse-long").status_code == 429
    l = monde.api("POST", "/api/acces", {"nom": "X", "email": "x@x.fr", "role": "equipe"}).json["lien"].split("/acces/")[1]
    e = Nav(app)
    assert e.form("/acces/" + l, mdp="court").status_code == 200
    assert e.form("/acces/" + l, mdp="motdepasse-long").status_code == 302
    assert Nav(app).c.get("/acces/" + l).status_code == 410
    assert e.api("DELETE", "/api/vehicles/v1").status_code == 403
    x = [m for m in monde.api("GET", "/api/acces").json if m["email"] == "x@x.fr"][0]
    assert monde.api("PUT", f"/api/acces/{x['id']}", {"role": "equipe", "actif": False}).status_code == 200
    assert e.api("GET", "/api/etat").status_code == 401  # session coupée


def test_code_inscription(app, monkeypatch):
    monkeypatch.setenv("CODE_INSCRIPTION", "abc")
    d = dict(societe="s", nom="n", email="n@n.fr", mdp="motdepasse-long")
    assert Nav(app).form("/inscription", code="non", **d).status_code == 400
    assert Nav(app).form("/inscription", code="abc", **d).status_code == 302


def test_rappels(app, monde, monkeypatch):
    env, ok = [], [False]
    monkeypatch.setattr(courriels, "actif", lambda: True)
    monkeypatch.setattr(courriels, "envoyer", lambda a, *r: ok[0] and (env.append((a, r[1])) or True))
    assert rappels.lancer(app.moteur) == 0  # échec d'envoi : sera réessayé
    ok[0] = True
    assert rappels.lancer(app.moteur) == 1 and env[0][0] == "chef@alpha.fr"
    assert rappels.lancer(app.moteur) == 0
    assert monde.put("settings/main", {"brand": "Alpha", "cur": "EUR", "days": 30, "mailClients": "oui"}, 1).status_code == 200
    assert rappels.lancer(app.moteur) == 2 and {a for a, _ in env[1:]} == {"c1@x.fr", "c2@x.fr"}
    assert rappels.lancer(app.moteur, date.today() + timedelta(days=6)) == 3  # passage en retard


def test_ia(app, monde, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("IA_QUOTA_MENSUEL", "1")
    vu = []
    monkeypatch.setattr(ia, "demander", lambda g, t, i: vu.append(t) or "ok")
    c = membre(app, monde, "client", "c1")
    with c.c.session_transaction() as x:
        h = {"X-CSRF": x["csrf"]}
    q = lambda v: c.c.post("/api/ia", data={"genre": "avis", "v": v, "texte": "?"}, headers=h).status_code
    assert q("v2") == 404 and q("v1") == 200 and q("v1") == 429
    assert "Assurance" in vu[0] and "700" not in vu[0]


def test_calculs():
    assert plus_mois(date(2026, 1, 31), 1) == date(2026, 2, 28)
    v = {"km": 14000, "kmDate": "2026-12-01"}
    t = {"kind": "rev", "km": 15000, "months": 12, "lastKm": 0, "lastDate": "2026-06-01"}
    assert echeance(v, t, 100, date(2026, 12, 1)) == (date(2026, 12, 11), 1000)
    assert echeance(v, t, 100, date(2026, 12, 12)) == (date(2026, 12, 11), -100)
