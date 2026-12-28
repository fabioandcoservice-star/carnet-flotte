from datetime import date, timedelta
from sqlalchemy import select
from sqlalchemy.orm import Session
from app import courriels, create_app, rappels
from app.models import Doc, Journal, Org, Super, User
from tests.test_app import J, VEH, Nav, app, membre, monde, societe  # noqa: F401


def regler(n, id, **k):
    d = {"actif": "1", "modules": ["ia", "gps", "whatsapp", "inventaire", "passeport", "importer", "audit"], **k}
    return n.form2(f"/super/entreprises/{id}", d)


def form2(self, url, d):
    with self.c.session_transaction() as x:
        j = x.get("csrf", "")
    return self.c.post(url, data={**d, "csrf": j})


Nav.form2 = form2


def test_premier_compte_seulement(app, monde):
    b = societe(app, "beta")
    assert monde.c.get("/super").status_code == 200 and "Vous êtes super admin" in monde.c.get("/").text
    assert b.c.get("/super").status_code == 404 and "super admin" not in b.c.get("/").text
    assert regler(b, 1, actif="").status_code == 404 and b.form2("/super/entreprises/1/lien", {}).status_code == 404
    assert Nav(app).c.get("/super").location == "/connexion"
    # un administrateur d'entreprise ne peut pas prendre le compte du super admin par un lien
    adj = monde.api("POST", "/api/acces", {"nom": "A2", "email": "a2@x.fr", "role": "admin"}).json["lien"].split("/acces/")[1]
    n = Nav(app)
    n.form("/acces/" + adj, mdp="motdepasse-long")
    chef = [m for m in n.api("GET", "/api/acces").json if m["email"] == "chef@alpha.fr"][0]["id"]
    assert n.api("POST", f"/api/acces/{chef}/lien", {}).status_code == 403


def test_creation_suspension_suppression(app, monde):
    r = monde.form2("/super/entreprises", {"societe": "Gamma", "nom": "Awa", "email": "awa@gamma.ci", "cur": "XOF"})
    assert r.status_code == 302
    h = monde.c.get("/super").text
    n = Nav(app)
    assert n.form("/acces/" + h.split("/acces/")[1].split("<")[0], mdp="motdepasse-long").status_code == 302
    assert n.etat()["settings"][0]["cur"] == "XOF" and n.put("vehicles/g1", {**VEH, "client": ""}).status_code == 200
    with Session(app.moteur) as s:
        i = s.scalar(select(Org.id).where(Org.nom == "Gamma"))
    assert monde.form2(f"/super/entreprises/{i}/supprimer", {"confirme": "Gamma"}).status_code == 400  # encore active
    assert regler(monde, i, actif="").status_code == 302
    assert n.api("GET", "/api/etat").status_code == 401 and n.form("/connexion", email="awa@gamma.ci", mdp="motdepasse-long").status_code == 403
    assert regler(monde, i, jusqua=J(-1)).status_code == 302 and n.form("/connexion", email="awa@gamma.ci", mdp="motdepasse-long").status_code == 403
    assert monde.form2(f"/super/entreprises/{i}/supprimer", {"confirme": "gamma?"}).status_code == 400
    assert monde.form2(f"/super/entreprises/{i}/supprimer", {"confirme": "Gamma"}).status_code == 302
    with Session(app.moteur) as s:
        assert not s.get(Org, i) and not s.scalar(select(Doc.id).where(Doc.org_id == i)) and not s.scalar(select(User.id).where(User.org_id == i))
    assert len(monde.etat()["vehicles"]) == 2
    assert regler(monde, 1, actif="").status_code == 400  # jamais la sienne


def test_modules_et_limites(app, monde, monkeypatch):
    b = societe(app, "beta")
    b.put("vehicles/b1", {**VEH, "client": ""})
    assert regler(monde, 2, modules=["ia"], max="1").status_code == 302
    assert b.api("GET", "/api/etat").json["modules"] == ["ia"]
    assert b.put("vehicles/b2", {**VEH, "client": ""}).status_code == 403
    assert b.put("vehicles/b1", {**VEH, "client": "", "name": "ok"}, 1).status_code == 200
    assert b.put("pieces/p", {"name": "x"}).status_code == 403 and b.api("PUT", "/api/gps/b1", {"informe": True}).status_code == 403
    assert b.api("PUT", "/api/passeport/b1", {"actif": True}).status_code == 403
    q = {"lignes": [["N1"], ["N2"]], "corr": ["plate"]}
    assert b.api("POST", "/api/import/valider", q).status_code == 403
    regler(monde, 2, max="2")
    for essai in (True, False):
        assert b.api("POST", "/api/import/valider", {**q, "essai": essai}).status_code == 403
    assert len(b.etat()["vehicles"]) == 1 and b.api("GET", "/api/journal/controle").json["intact"]
    assert b.api("POST", "/api/import/valider", {**q, "lignes": [["N1"]], "essai": False}).json["compte"]["neuf"] == 1
    # une entreprise suspendue ne reçoit plus de rappels
    dest = []
    monkeypatch.setattr(courriels, "actif", lambda: True)
    monkeypatch.setattr(courriels, "envoyer", lambda a, *r: dest.append(a) or True)
    regler(monde, 2, actif="")
    rappels.lancer(app.moteur)
    assert dest == ["chef@alpha.fr"]


def test_accueil_et_ancienne_base(app, monde, tmp_path, monkeypatch):
    t = Nav(app).c.get("/").text
    assert "/inscription" in t and "/connexion" in t and "/inscription" in Nav(app).c.get("/connexion").text
    with Session(app.moteur) as s:
        s.query(Super).delete()
        s.commit()
    create_app(f"sqlite:///{tmp_path}/t.db", rappels_auto=False)
    assert monde.c.get("/super").status_code == 200
    monkeypatch.setenv("PRODUCTION", "1")
    monkeypatch.setenv("SECRET_KEY", "x")
    assert "/inscription" not in create_app(f"sqlite:///{tmp_path}/u.db", rappels_auto=False).test_client().get("/").text
