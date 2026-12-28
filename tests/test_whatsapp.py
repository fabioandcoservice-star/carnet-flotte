import hashlib
import hmac
import itertools
import json
from datetime import date, timedelta
import pytest
from app import courriels, rappels, whatsapp
from tests.test_app import J, VEH, app, membre, monde, societe  # noqa: F401


@pytest.fixture
def wa(monkeypatch):
    for k, v in {"TOKEN": "t", "PHONE_ID": "1", "APP_SECRET": "s", "VERIFY_TOKEN": "vt"}.items():
        monkeypatch.setenv("WHATSAPP_" + k, v)
    env, n = [], itertools.count(1)
    monkeypatch.setattr(whatsapp, "_api", lambda c, b: (env.append(b), ({"messages": [{"id": f"wamid{next(n)}"}]}, None))[1])
    return env


def retour(app, valeur, cle="s"):
    b = json.dumps({"entry": [{"changes": [{"value": valeur}]}]}).encode()
    return app.test_client().post("/whatsapp/retour", data=b, headers={"X-Hub-Signature-256": "sha256=" + hmac.new(cle.encode(), b, hashlib.sha256).hexdigest()}).status_code


def test_numeros():
    n = whatsapp.numero
    assert n("07 01 02 03 04", "225") == n("+225 07 01 02 03 04", "33") == n("00225 0701020304", "33") == "2250701020304"
    assert n("06 12 34 56 78", "33") == n("+33 (0)6 12 34 56 78", "225") == "33612345678"
    assert n("0701", "225") is n("appeler le soir", "225") is n("", "225") is None


def test_rappels(app, monde, wa):
    reg = {"brand": "Alpha", "cur": "XOF", "days": 30, "waClients": "oui"}
    assert monde.put("settings/main", {**reg, "waAdmin": "zut"}, 1).status_code == 400
    assert monde.put("settings/main", {**reg, "waAdmin": "05 05 05 05 05"}, 1).status_code == 200
    assert monde.put("clients/c1", {"name": "c1", "contact": "Awa", "phone": "12", "wa": "oui"}, 1).status_code == 400
    assert monde.put("clients/c1", {"name": "c1", "contact": "Awa", "phone": "07 01 02 03 04", "wa": "oui"}, 1).status_code == 200
    assert monde.put("clients/c2", {"name": "c2", "phone": "07 09 09 09 09"}, 1).status_code == 200  # sans accord
    assert rappels.lancer(app.moteur) == 2
    par = {b["to"]: [p["text"] for p in b["template"]["components"][0]["parameters"]] for b in wa}
    assert set(par) == {"2250505050505", "2250701020304"}
    assert par["2250701020304"][:2] == ["Awa", "Alpha"] and "Kangoo (AB-1), Assurance" in par["2250701020304"][2]
    assert "\n" not in json.dumps(par, ensure_ascii=False).replace("\\n", "\n")
    assert rappels.lancer(app.moteur) == 0
    # STOP coupe les rappels, signature obligatoire
    m = {"messages": [{"from": "2250701020304", "text": {"body": "Stop."}}]}
    assert retour(app, m, "faux") == 403 and retour(app, m) == 200
    assert [c["wa"] for c in monde.etat()["clients"] if c["id"] == "c1"] == [""]
    wa.clear()
    rappels.lancer(app.moteur, date.today() + timedelta(days=6))
    assert [b["to"] for b in wa] == ["2250505050505"]
    # échec de remise inscrit une seule fois
    x = {"statuses": [{"id": "wamid1", "status": "failed", "errors": [{"title": "Numéro sans WhatsApp"}]}]}
    assert retour(app, x) == retour(app, x) == 200
    j = monde.api("GET", "/api/journal").json
    assert sum(l["action"] == "Échec" for l in j) == 1 and any(l["action"] == "Désinscription" for l in j)
    assert monde.api("GET", "/api/journal/controle").json["intact"]
    assert "waAdmin" not in membre(app, monde, "client", "c1").etat()["settings"][0]


def test_echec_reessaye_et_quota(app, monde, wa, monkeypatch):
    monde.put("settings/main", {"cur": "XOF", "days": 30, "waAdmin": "0505050505"}, 1)
    bon = whatsapp._api
    monkeypatch.setattr(whatsapp, "_api", lambda c, b: (None, "132001 : modèle absent"))
    assert rappels.lancer(app.moteur) == 0
    r = monde.api("POST", "/api/whatsapp/test", {})
    assert r.status_code == 502 and "132001" in r.json["erreur"]
    monkeypatch.setattr(whatsapp, "_api", bon)
    monkeypatch.setenv("WHATSAPP_QUOTA_MENSUEL", "0")
    assert rappels.lancer(app.moteur) == 0
    monkeypatch.setenv("WHATSAPP_QUOTA_MENSUEL", "1")
    assert rappels.lancer(app.moteur) == 1
    assert monde.api("POST", "/api/whatsapp/test", {}).status_code == 502


def test_verification_et_longueur(app, monde, wa):
    c = app.test_client()
    assert c.get("/whatsapp/retour?hub.verify_token=vt&hub.challenge=42").data == b"42"
    assert c.get("/whatsapp/retour?hub.verify_token=x&hub.challenge=42").status_code == 403
    monde.put("settings/main", {"cur": "XOF", "days": 30, "waAdmin": "0505050505"}, 1)
    for i in range(30):
        monde.put(f"vehicles/l{i}", {**VEH, "name": f"Véhicule numéro {i}", "plate": f"P{i}"})
    assert rappels.lancer(app.moteur) == 1
    t = wa[0]["template"]["components"][0]["parameters"][2]["text"]
    assert len(t) <= 650 and t.endswith("autre(s) véhicule(s)")
    corps = whatsapp.CORPS["rappel"][1]
    assert len(corps) + len(t) + 160 < 1024 and not corps.endswith("}}")


def test_alerte_panne(app, monde, wa, monkeypatch):
    import threading
    monde.put("settings/main", {"cur": "XOF", "waAdmin": "0505050505"}, 1)
    c = membre(app, monde, "client", "c1")
    assert c.put("issues/p", {"v": "v1", "what": "Voyant moteur", "sev": "À surveiller", "date": J()}).status_code == 200
    for t in threading.enumerate():
        if t is not threading.current_thread() and not t.daemon:
            t.join(5)
    assert "Voyant moteur" in wa[0]["template"]["components"][0]["parameters"][1]["text"]
