import io
import re
from datetime import date, datetime, timedelta, timezone
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from app import ia
from app.models import Fichier, Journal, Position, Rappel
from app.rappels import nettoyage
from tests.test_app import J, VEH, Nav, app, membre, monde, societe  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50


def televerser(n, v, contenu=PNG):
    with n.c.session_transaction() as x:
        h = {"X-CSRF": x["csrf"]}
    return n.c.post("/api/fichiers", data={"v": v, "fichier": (io.BytesIO(contenu), "a.png")}, headers=h)


def remise(n, sens, km, v="v1", id=None, **k):
    f = televerser(n, v).json["id"]
    return n.put(f"remises/{id or sens + str(km)}", {"v": v, "sens": sens, "who": "Ana", "km": km, "energie": 50, "photos": {"avant": f}, "sign": f, "equip": [], **k})


def test_remises(app, monde):
    c = membre(app, monde, "conducteur", "c1")
    assert remise(c, "retour", 1000).status_code == 409
    assert remise(c, "depart", 900).status_code == 400
    r = remise(c, "depart", 1100, id="d1")
    assert r.status_code == 200 and r.json["agent"] == "conducteur"
    assert remise(monde, "depart", 1200).status_code == 409
    assert remise(c, "retour", 1300, id="r1").json["depart"] == "d1"
    assert [v["km"] for v in monde.etat()["vehicles"] if v["id"] == "v1"] == [1300]
    # définitif, même pour un administrateur
    assert monde.api("DELETE", "/api/remises/d1").status_code == 403
    assert monde.put("remises/d1", {"v": "v1", "sens": "depart", "who": "X", "km": 1, "sign": "x"}, 1).status_code == 403
    # véhicule d'un autre client, photo d'un autre véhicule
    assert televerser(c, "v2").status_code == 404
    f2 = televerser(monde, "v2").json["id"]
    assert c.api("GET", f"/api/fichiers/{f2}").status_code == 404
    assert c.put("remises/x", {"v": "v1", "sens": "depart", "who": "A", "km": 2000, "sign": f2}).status_code == 400
    monde.put("issues/i", {"v": "v1", "what": "x", "sev": "Immobilisé", "date": J()})
    assert remise(c, "depart", 1400).status_code == 409


def test_fichiers(app, monde):
    assert televerser(monde, "v1", b"<html><script>").status_code == 400
    i = televerser(monde, "v1").json["id"]
    assert monde.c.get(f"/api/fichiers/{i}").data == PNG
    b = societe(app, "beta")
    assert b.c.get(f"/api/fichiers/{i}").status_code == 404 and Nav(app).c.get(f"/api/fichiers/{i}").status_code == 401
    garde = televerser(monde, "v1").json["id"]
    assert monde.put("papiers/p", {"v": "v1", "name": "CG", "cat": "Carte grise", "file": garde}).status_code == 200
    with Session(app.moteur) as s:
        s.execute(update(Fichier).values(quand=datetime(2020, 1, 1)))
        s.commit()
        nettoyage(app.moteur)
        assert s.scalars(select(Fichier.id)).all() == [garde]


def test_stock_et_inventaire(app, monde):
    c = membre(app, monde, "client", "c1")
    assert monde.put("pieces/p1", {"name": "Filtre"}).status_code == 200
    m = lambda i, d: monde.put(f"mouvements/{i}", {"p": "p1", "delta": d, "date": J()}).status_code
    assert (m("a", 3), m("b", -2), m("c", -2), m("d", 0)) == (200, 200, 409, 400)
    assert monde.api("DELETE", "/api/mouvements/a").status_code == 403 and monde.api("DELETE", "/api/pieces/p1").status_code == 409
    r = monde.put("campagnes/i1", {"name": "Déc."})
    assert sorted(r.json["attendus"]) == ["v1", "v2"]
    assert monde.put("scans/i1-v1", {"c": "i1", "v": "v1", "etat": "ok"}).json["agent"] == "Chef"
    assert c.put("scans/i1-v1", {"c": "i1", "v": "v1", "etat": "ok"}).status_code == 403
    assert c.etat()["pieces"] == c.etat()["campagnes"] == c.etat()["scans"] == []
    assert monde.put("campagnes/i1", {"name": "Déc.", "done": J()}, 1).status_code == 200
    assert monde.put("scans/i1-v2", {"c": "i1", "v": "v2", "etat": "ok"}).status_code == 409


def test_journal(app, monde):
    monde.put("vehicles/v1", {**VEH, "name": "Renommé"}, 1)
    l = monde.api("GET", "/api/journal?v=v1").json
    assert l[0]["champs"] == {"name": ["Kangoo", "Renommé"]} and l[0]["nom"] == "Chef"
    assert monde.api("GET", "/api/journal/controle").json["intact"]
    b = societe(app, "beta")
    assert b.api("GET", "/api/journal").json == []
    assert membre(app, monde, "equipe", "").api("GET", "/api/journal").status_code == 403
    with Session(app.moteur) as s:
        s.execute(update(Journal).where(Journal.id == l[0]["id"]).values(nom="Autre"))
        s.commit()
    assert monde.api("GET", "/api/journal/controle").json["ligne"] == l[0]["id"]


def test_qr_et_passeport(app, monde):
    h = monde.c.get("/etiquettes").text
    assert h.count("<svg") == 2
    from app.models import Code
    with Session(app.moteur) as s:
        c1, c2 = (s.scalar(select(Code.code).where(Code.v == v)) for v in ("v1", "v2"))
    n = Nav(app)
    assert n.c.get(f"/q/{c1}").location == "/connexion"
    assert n.form("/connexion", email="chef@alpha.fr", mdp="motdepasse-long").location == f"/q/{c1}"
    assert n.c.get(f"/q/{c1}").location == "/#v-v1"
    cl = membre(app, monde, "client", "c1")
    assert cl.c.get(f"/q/{c2}").status_code == 403 and cl.api("GET", f"/api/code/{c2}").status_code == 404
    assert cl.api("PUT", "/api/passeport/v1", {"actif": True}).status_code == 403
    assert Nav(app).c.get(f"/p/{c1}").status_code == 404
    u = "/p/" + monde.api("PUT", "/api/passeport/v1", {"actif": True}).json["lien"].split("/p/")[1]
    p = Nav(app).c.get(u)
    assert p.status_code == 200 and "Entretien" in p.text and "100" not in re.sub(r"\d[\d ]*km", "", p.text.split("<main")[1])
    monde.api("PUT", "/api/passeport/v1", {"actif": False})
    assert Nav(app).c.get(u).status_code == 404


def test_gps(app, monde):
    assert monde.api("PUT", "/api/gps/v1", {}).status_code == 400
    u = "/gps/" + monde.api("PUT", "/api/gps/v1", {"informe": True}).json["lien"].split("/gps/")[1]
    monde.put("settings/main", {"cur": "EUR", "gpsDe": "", "gpsA": "", "gpsWe": "oui"}, 1)
    monde.put("zones/z", {"name": "Lyon", "v": "", "lat": 45.75, "lon": 4.85, "rayon": 5000})
    t0 = datetime.now(timezone.utc) - timedelta(minutes=30)
    n = Nav(app).c
    env = lambda i, lat: n.get(f"{u}?lat={lat}&lon=4.85&timestamp={int((t0 + timedelta(minutes=i)).timestamp())}").status_code
    for i in range(10):
        assert env(i, 45.75 + i * 0.01) == 204
    assert env(10, 48) == 204 and n.get("/gps/faux?lat=1&lon=1").status_code == 404 and n.get(u + "?lat=99&lon=1").status_code == 400
    assert n.post(u, json={"position": {"latitude": 45.85, "longitude": 4.85, "fixTime": (t0 + timedelta(minutes=12)).isoformat()}}).status_code == 204
    g = monde.api("GET", "/api/gps").json[0]
    assert g["hors"] and g["lat"] == 45.85
    v = [v for v in monde.etat()["vehicles"] if v["id"] == "v1"][0]
    assert v["km"] == 1001 and v["kmDate"] == J()  # une seule mise à jour par jour
    jours = {(t0 + timedelta(minutes=i)).astimezone().date().isoformat() for i in range(13)}
    m = sum(t["metres"] for j in jours for t in monde.api("GET", f"/api/gps/v1/trajets?jour={j}").json)
    assert 9500 < m < 11500
    c = membre(app, monde, "client", "c2")
    assert c.api("GET", "/api/gps").json == [] and c.api("GET", f"/api/gps/v1/trajets?jour={J()}").status_code == 404
    assert membre(app, monde, "conducteur", "c1").api("GET", "/api/gps").status_code == 403
    assert any(x["action"] == "Alerte" for x in monde.api("GET", "/api/journal?v=v1").json)
    # hors horaires : rien n'est gardé
    h = (datetime.now() + timedelta(hours=2)).strftime("%H:%M")
    monde.put("settings/main", {"cur": "EUR", "gpsDe": h, "gpsA": h, "gpsWe": "oui"}, 2)
    env(20, 45.9)
    assert monde.api("GET", "/api/gps").json[0]["lat"] == 45.85
    assert monde.api("DELETE", "/api/gps/v1").status_code == 200
    with Session(app.moteur) as s:
        assert not s.scalars(select(Position)).all()


def test_comparer(app, monde, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    vu = []
    monkeypatch.setattr(ia, "demander", lambda g, t, i: vu.append((g, [n for n, _ in i])) or {"resume": "ok"})
    remise(monde, "depart", 1100, id="d1")
    remise(monde, "retour", 1200, id="r1")
    assert monde.api("POST", "/api/comparer/d1", {}).status_code == 404
    assert monde.api("POST", "/api/comparer/r1", {}).json["resultat"]["resume"] == "ok"
    assert vu == [("compare", ["Départ, avant", "Retour, avant"])]
    assert membre(app, monde, "client", "c2").api("POST", "/api/comparer/r1", {}).status_code == 404


def test_fiche_administrative(app, monde, monkeypatch):
    from app import courriels, rappels
    c = membre(app, monde, "client", "c1")
    x = {"marque": "Toyota", "serviceDate": "2024-01-05", "patente": "P12", "patenteAn": 2026, "station": "S9", "stationAn": 2026, "tasks": []}
    r = monde.put("vehicles/v1", {**VEH, **x}, 1)
    assert r.status_code == 200 and all(r.json[k] == w for k, w in x.items())
    assert monde.put("vehicles/v1", {**VEH, "patenteAn": 20265}, 2).status_code == 400
    a = {"v": "v1", "lieu": "Bouaké", "date": J()}
    assert monde.put("affectations/a1", a).status_code == 200 and c.put("affectations/a2", a).status_code == 403
    assert [q["lieu"] for q in c.etat()["affectations"]] == ["Bouaké"]
    assert monde.put("entries/r", {"v": "v1", "date": J(), "cat": "Réparation", "pieces": "Alternateur\nCourroie"}).json["pieces"] == "Alternateur\nCourroie"
    env = []
    monkeypatch.setattr(courriels, "actif", lambda: True)
    monkeypatch.setattr(courriels, "envoyer", lambda a, s, t, m: env.append(t) or True)
    rappels.lancer(app.moteur, date(2026, 12, 28))
    assert "Patente 2026, à renouveler" in env[0] and "Carte de stationnement 2026" in env[0]
