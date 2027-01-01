"""Instagram et TikTok : une vidéo qui ne sort pas est refaite toute seule, et jamais en double (robot/sortie.py)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from robot import sortie
from robot.orchestrateur import Orchestrateur
from robot.publieurs import ErreurPublication
from robot.publieurs.base import Publication
from robot.publieurs.buffer import M_CREER, PublieurBuffer, Q_FILE, Q_RECENTS

T0 = datetime(2027, 1, 2, 20, tzinfo=timezone.utc)
iso = lambda d: d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Monde:
    """Un faux Buffer, et un robot dont on avance l'horloge."""

    def __init__(self, **fiche):
        self.t, self.crees, self.effaces, self.alertes, self.panne, self.refus = T0 + timedelta(minutes=31), [], [], [], False, False
        self.posts = [{"id": "vieux", "status": "sent", "dueAt": iso(T0 - timedelta(days=4)), "text": "Autre"}]
        b = self.b = PublieurBuffer.__new__(PublieurBuffer)
        b.conf, b.essai, b.reglages, b._org, b._file = {"publication": {"limite_file_par_canal": 10, "contenu_ia": False, "relancer_sorties": True}}, False, {}, "o", {}
        b._canaux = {"instagram": {"id": "instagram"}, "tiktok": {"id": "tiktok"}}
        b.gql = self.gql
        self.f = {"statut": "programme", "creneau": T0.isoformat(), "video_url": "https://x/EP1.mp4",
                  "meta": {"titre": "T", "legende": "Bro\nsuite", "hashtags": [], "miniature_s": 2.0},
                  "programme": {"instagram": {"id": "p0", "message": "programmé"}}, **fiche}
        o = self.o = Orchestrateur.__new__(Orchestrateur)
        o.conf, o.essai, o._publieurs, o._reseaux, o._dates = b.conf, False, {"instagram": b, "tiktok": b}, None, None
        o.maintenant = lambda: self.t
        o.etat = SimpleNamespace(donnees={"pause": False}, episodes={"EP1": self.f}, sauvegarder=lambda: None)
        o.alerter = lambda cle, m: self.alertes.append(m)
        o._bot = SimpleNamespace(envoyer_message=lambda *a, **k: None)

    def gql(self, req, v=None, tentatives=3):
        if self.panne:
            raise ErreurPublication("panne")
        if req == Q_RECENTS:
            return {"posts": {"edges": [{"node": p} for p in self.posts]}}
        if req == Q_FILE:
            return {"posts": {"edges": [{"node": p} for p in self.posts if p["status"] == "scheduled"]}}
        if req == M_CREER:
            if self.refus:
                return {"createPost": {"__typename": "X", "message": "refusé"}}
            e = v["input"]; self.crees.append(e)
            self.posts.append({"id": f"n{len(self.crees)}", "status": "scheduled", "dueAt": e["dueAt"], "text": e["text"]})
            return {"createPost": {"__typename": "PostActionSuccess", "post": {"id": f"n{len(self.crees)}"}}}
        self.effaces.append(v["input"]["id"])
        self.posts = [p for p in self.posts if p["id"] != v["input"]["id"]]
        return {"deletePost": {"__typename": "DeletePostSuccess"}}

    def post(self, statut, **k):
        self.posts.append({"id": "p0", "status": statut, "dueAt": iso(T0), "text": "Bro\nsuite", "error": None, **k})

    def passer(self, **avance):
        self.t += timedelta(**avance)
        sortie.controler(self.o)


def test_sortie_normale_rien_a_refaire():
    m = Monde(); m.post("sent", externalLink="https://insta/1"); m.passer()
    assert m.f["sorties"]["instagram"]["lien"] == "https://insta/1" and not m.crees
    m.panne = True; m.passer(hours=3)
    assert not m.alertes                                       # confirmée : Buffer n'est plus interrogé


def test_erreur_refaite_puis_confirmee():
    m = Monde(); m.post("error", error={"message": "media error"}); m.passer()
    assert len(m.crees) == 1 and m.effaces == ["p0"] and m.f["programme"]["instagram"]["id"] == "n1"
    assert "metadata" in m.crees[0]["assets"][0]["video"]
    m.passer(minutes=41); assert len(m.crees) == 1             # en route : pas de doublon
    m.posts[-1]["status"] = "sent"; m.passer(minutes=26)
    assert m.f["sorties"]["instagram"]["ok"] and len(m.crees) == 1


def test_echecs_repetes_sans_miniature_et_jamais_abandonne():
    m = Monde(); m.post("error", error={"message": "media error"})
    for _ in range(60):
        m.passer(minutes=40)
        for p in m.posts:
            if p["status"] == "scheduled" and datetime.fromisoformat(p["dueAt"].replace("Z", "+00:00")) < m.t:
                p.update(status="error", error={"message": "encore"})
    assert 5 <= len(m.crees) <= 12 and "metadata" not in m.crees[1]["assets"][0]["video"]
    assert any("je continue tout seul" in a for a in m.alertes)
    assert sum(p["status"] == "scheduled" for p in m.posts) <= 1


def test_reseau_abandonne_repris_a_son_heure():
    m = Monde(programme={}, abandon={"instagram": True}); m.t = T0 - timedelta(hours=5); m.passer(); m.passer(minutes=26)
    assert m.crees[0]["dueAt"] == iso(T0) and "instagram" not in m.f["abandon"]
    m.passer(hours=1); assert len(m.crees) == 1


@pytest.mark.parametrize("panne,statut", [(True, "error"), (False, "sending")])
def test_dans_le_doute_rien_n_est_refait(panne, statut):
    m = Monde(); m.post(statut); m.panne = panne
    m.passer(hours=3); assert not m.crees


def test_deja_sortie_sous_un_autre_numero():
    m = Monde(); m.post("error"); m.posts.append(dict(m.posts[-1], id="autre", status="sent")); m.passer()
    assert not m.crees and m.f["sorties"]["instagram"]["ok"]


def test_bloquee_refaite():
    m = Monde(); m.post("scheduled"); m.passer(); assert not m.crees
    m.passer(hours=2); assert m.effaces == ["p0"] and len(m.crees) == 1


def test_file_illisible_jamais_de_creation():
    """Faille du 01/01 : sans lecture de la file, le robot créait quand même le post (doublon possible)."""
    m = Monde(); m.post("error"); vrai = m.b.gql

    def gql(req, v=None, tentatives=3):
        if req == Q_FILE:
            raise ErreurPublication("panne")
        return vrai(req, v)
    m.b.gql = gql
    p = Publication(cle="k", episode_id="EP1", plateforme="tiktok", date=T0 + timedelta(days=300), texte="Bro")
    with pytest.raises(ErreurPublication):
        m.b._programmer(p)
    assert not m.crees


def test_liste_vide_ou_trop_courte_ne_prouve_rien():
    """01/01 : Buffer rendait une liste vide, 7 vidéos déjà sorties ont failli repartir."""
    for posts in ([], [{"id": "r", "status": "sent", "dueAt": iso(T0 + timedelta(minutes=5)), "text": "Autre"}]):
        m = Monde(); m.posts = posts
        for _ in range(6):
            m.passer(minutes=30)
        assert not m.crees and any("incomplète" in a for a in m.alertes)


def test_fausse_alerte_du_01_01_reprise_de_zero():
    m = Monde(sorties={"instagram": {"essais": 1, "heure": iso(T0 + timedelta(hours=2)), "motif": "absent de Buffer", "annule": "retiré"}})
    m.f["programme"]["instagram"]["id"] = "efface"; m.post("sent", externalLink="l"); m.passer(hours=3)
    assert m.f["sorties"]["instagram"]["ok"] and m.f["programme"]["instagram"]["id"] == "p0" and not m.crees


def test_mode_observation():
    m = Monde(); m.o.conf["publication"]["relancer_sorties"] = False; m.post("error"); m.passer()
    assert not m.crees and "refaire" in m.f["sorties"]["instagram"]["ferait"]


def test_accepte_puis_introuvable_jamais_refait():
    """01/01 : Swamp EP146 et EP147 étaient sur TikTok, mais invisibles dans Buffer."""
    m = Monde()
    for _ in range(20):
        m.passer(hours=1)
    assert not m.crees and any("ne montre plus" in a for a in m.alertes)
