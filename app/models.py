"""Modèles. Chaque ligne métier porte org_id : c'est la frontière entre entreprises."""
from datetime import date, datetime, timezone
from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def maintenant():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Org(Base):
    __tablename__ = "orgs"
    id: Mapped[int] = mapped_column(primary_key=True)
    nom: Mapped[str] = mapped_column(String(120))
    cree: Mapped[datetime] = mapped_column(DateTime, default=maintenant)
    ia_mois: Mapped[str] = mapped_column(String(7), default="")
    ia_nb: Mapped[int] = mapped_column(Integer, default=0)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), index=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    nom: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(12))  # admin, equipe, client, conducteur
    client_id: Mapped[str | None] = mapped_column(String(40))
    mdp: Mapped[str | None] = mapped_column(String(255))
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    session_v: Mapped[int] = mapped_column(Integer, default=1)
    org: Mapped[Org] = relationship()

    @property
    def staff(self):
        return self.role in ("admin", "equipe")


class Lien(Base):
    """Lien d'invitation ou de mot de passe. Seule l'empreinte du jeton est stockée."""
    __tablename__ = "liens"
    empreinte: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expire: Mapped[datetime] = mapped_column(DateTime)


class Doc(Base):
    __tablename__ = "docs"
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), primary_key=True)
    coll: Mapped[str] = mapped_column(String(12), primary_key=True)
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer, default=1)
    par: Mapped[int | None] = mapped_column(Integer)
    maj: Mapped[datetime] = mapped_column(DateTime, default=maintenant, onupdate=maintenant)


class Rappel(Base):
    """Un rappel déjà envoyé ne repart pas."""
    __tablename__ = "rappels"
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), primary_key=True)
    cle: Mapped[str] = mapped_column(String(200), primary_key=True)
    envoye: Mapped[datetime] = mapped_column(DateTime, default=maintenant)


class Essai(Base):
    __tablename__ = "essais"
    id: Mapped[int] = mapped_column(primary_key=True)
    cle: Mapped[str] = mapped_column(String(260), index=True)
    quand: Mapped[datetime] = mapped_column(DateTime, default=maintenant)


class Envoi(Base):
    """Messages WhatsApp acceptés par Meta, pour le quota et le suivi de remise."""
    __tablename__ = "envois"
    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), index=True)
    nom: Mapped[str] = mapped_column(String(120))
    statut: Mapped[str] = mapped_column(String(12), default="sent")
    quand: Mapped[datetime] = mapped_column(DateTime, default=maintenant, index=True)


class EtatGps(Base):
    """Dernier état connu : en marche, garé, ou inconnu (marche vide)."""
    __tablename__ = "etats_gps"
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), primary_key=True)
    v: Mapped[str] = mapped_column(String(40), primary_key=True)
    marche: Mapped[bool | None] = mapped_column(Boolean)
    contact: Mapped[bool | None] = mapped_column(Boolean)
    depuis: Mapped[datetime | None] = mapped_column(DateTime)
    bouge: Mapped[datetime | None] = mapped_column(DateTime)
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    lieu: Mapped[str] = mapped_column(String(120), default="")
    genre: Mapped[str] = mapped_column(String(20), default="")


class Evenement(Base):
    __tablename__ = "evenements"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(Integer)
    v: Mapped[str] = mapped_column(String(40))
    quand: Mapped[datetime] = mapped_column(DateTime)
    genre: Mapped[str] = mapped_column(String(10))
    lieu: Mapped[str] = mapped_column(String(120), default="")
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    __table_args__ = (Index("ix_evt", "org_id", "v", "quand"),)


class Super(Base):
    """Comptes qui gèrent la plateforme, en plus de leur propre entreprise."""
    __tablename__ = "supers"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class Offre(Base):
    __tablename__ = "offres"
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), primary_key=True)
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    sans: Mapped[list] = mapped_column(JSON, default=list)
    max_vehicules: Mapped[int | None] = mapped_column(Integer)
    jusqua: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str] = mapped_column(String(300), default="")


def moteur(url):
    for p in ("postgres://", "postgresql://"):
        if url.startswith(p):
            url = "postgresql+psycopg://" + url[len(p):]
    return create_engine(url, pool_pre_ping=True)


class Journal(Base):
    """Ajout seul. Chaque ligne porte l'empreinte de la précédente : une retouche casse la chaîne."""
    __tablename__ = "journal"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), index=True)
    quand: Mapped[datetime] = mapped_column(DateTime)
    nom: Mapped[str] = mapped_column(String(160))
    action: Mapped[str] = mapped_column(String(20))
    coll: Mapped[str] = mapped_column(String(12))
    doc: Mapped[str] = mapped_column(String(40))
    v: Mapped[str] = mapped_column(String(40), index=True)
    resume: Mapped[str] = mapped_column(String(300))
    champs: Mapped[dict] = mapped_column(JSON)
    empreinte: Mapped[str] = mapped_column(String(64))


class Fichier(Base):
    __tablename__ = "fichiers"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), index=True)
    v: Mapped[str] = mapped_column(String(40))
    nom: Mapped[str] = mapped_column(String(160))
    mime: Mapped[str] = mapped_column(String(40))
    taille: Mapped[int] = mapped_column(Integer)
    par: Mapped[int] = mapped_column(Integer)
    quand: Mapped[datetime] = mapped_column(DateTime, default=maintenant)
    donnees: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)


class Code(Base):
    """Code imprimé en QR : accès (connexion requise) ou passeport public."""
    __tablename__ = "codes"
    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), index=True)
    v: Mapped[str] = mapped_column(String(40))
    genre: Mapped[str] = mapped_column(String(10))


class Boitier(Base):
    __tablename__ = "boitiers"
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), primary_key=True)
    v: Mapped[str] = mapped_column(String(40), primary_key=True)
    empreinte: Mapped[str] = mapped_column(String(64), unique=True)
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    quand: Mapped[datetime | None] = mapped_column(DateTime)
    hors: Mapped[bool] = mapped_column(Boolean, default=False)
    metres: Mapped[float] = mapped_column(Float, default=0)
    base_km: Mapped[float | None] = mapped_column(Float)


class Position(Base):
    __tablename__ = "positions"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(Integer)
    v: Mapped[str] = mapped_column(String(40))
    quand: Mapped[datetime] = mapped_column(DateTime)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    __table_args__ = (Index("ix_pos", "org_id", "v", "quand"),)


class Vu(Base):
    """Guides déjà vus ou masqués par une personne, sur tous ses appareils."""
    __tablename__ = "vus"
    org_id: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cle: Mapped[str] = mapped_column(String(20), primary_key=True)
