from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.models import Vu
from tests.test_app import Nav, app, membre, monde, societe  # noqa: F401


def test_visite_vue_une_fois_par_personne(app, monde):
    vus = lambda n: n.api("GET", "/api/etat").json["moi"]
    assert vus(monde)["vus"] == [] and vus(monde)["comptes"] == 1
    c = membre(app, monde, "conducteur", "c1")
    assert vus(monde)["comptes"] == 2 and "comptes" not in vus(c)
    for _ in 1, 2:
        assert c.api("POST", "/api/vu", {"cle": "guide"}).status_code == 200
    assert vus(c)["vus"] == ["guide"] and vus(monde)["vus"] == []
    assert c.api("POST", "/api/vu", {"cle": "autre"}).status_code == 400
    assert Nav(app).api("POST", "/api/vu", {"cle": "guide"}).status_code in (302, 400, 401, 403)
    with Session(app.moteur) as s:
        assert s.scalar(select(func.count()).select_from(Vu)) == 1


def test_aide_a_la_connexion(app):
    assert "Première connexion" in app.test_client().get("/connexion").text
