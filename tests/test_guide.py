from tests.test_app import Nav, app, membre, monde, societe  # noqa: F401
from tests.test_super import form2  # noqa: F401


def test_guides_et_mode_simple(app, monde, monkeypatch):
    for r in ("conducteur", "client", "gestionnaire"):
        t = Nav(app).c.get(f"/guide/{r}")
        assert t.status_code == 200 and "<svg xmlns" not in t.text and "alpha" not in t.text
    assert Nav(app).c.get("/guide/autre").status_code == 404 and "alpha" in monde.c.get("/guide/client").text
    monkeypatch.setenv("BASE_URL", "https://flotte.exemple.ci")
    assert "flotte.exemple.ci" in Nav(app).c.get("/guide/client").text
    monde.form2("/super/entreprises", {"societe": "S", "nom": "D", "email": "s@s.fr", "simple": "1"})
    n = Nav(app)
    n.form("/acces/" + monde.c.get("/super").text.split("/acces/")[1].split("<")[0], mdp="motdepasse-long")
    assert n.etat()["settings"][0]["simple"] == "oui"
    assert membre(app, monde, "conducteur", "c1").etat()["settings"][0].get("simple", "") == ""
