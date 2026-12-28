"""Envoi d'e-mails : API Brevo si BREVO_API_KEY est présent, sinon SMTP, sinon rien."""
import base64
import json
import logging
import os
import smtplib
import ssl
import urllib.request
from email.message import EmailMessage

log = logging.getLogger(__name__)


def actif():
    return bool(os.getenv("EMAIL_FROM") and (os.getenv("BREVO_API_KEY") or os.getenv("SMTP_HOST")))


def envoyer(a, sujet, texte, nom="Carnet de flotte", pieces=()):
    """pieces : liste de (nom de fichier, octets), en Excel."""
    if not actif():
        return False
    de, sujet = os.environ["EMAIL_FROM"], " ".join(sujet.split())[:180]
    nom = " ".join(nom.split())[:80] or "Carnet de flotte"
    try:
        if os.getenv("BREVO_API_KEY"):
            corps = {"sender": {"email": de, "name": nom}, "to": [{"email": a}], "subject": sujet, "textContent": texte}
            if pieces:
                corps["attachment"] = [{"name": n, "content": base64.b64encode(b).decode()} for n, b in pieces]
            q = urllib.request.Request("https://api.brevo.com/v3/smtp/email", json.dumps(corps).encode(), {
                "api-key": os.environ["BREVO_API_KEY"], "content-type": "application/json", "accept": "application/json"})
            with urllib.request.urlopen(q, timeout=20):
                return True
        from email.utils import formataddr
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = formataddr((nom, de)), a, sujet
        m.set_content(texte)
        for n, b in pieces:
            m.add_attachment(b, maintype="application", subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename=n)
        port = int(os.getenv("SMTP_PORT", "587"))
        ctx = ssl.create_default_context()
        if port == 465:
            s = smtplib.SMTP_SSL(os.environ["SMTP_HOST"], port, timeout=20, context=ctx)
        else:
            s = smtplib.SMTP(os.environ["SMTP_HOST"], port, timeout=20)
            s.starttls(context=ctx)
        with s:
            if os.getenv("SMTP_USER"):
                s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
            s.send_message(m)
        return True
    except Exception:
        log.exception("E-mail non envoyé")
        return False
