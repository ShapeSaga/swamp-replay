"""Une vidéo déjà dans Buffer n'est jamais programmée une 2e fois (doublons du 27/12/2026)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from robot.publieurs.base import Publication
from robot.publieurs.buffer import M_CREER, PublieurBuffer, Q_FILE


def essai(texte_buffer, decalage=timedelta(0)):
    date = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=1)
    b = PublieurBuffer.__new__(PublieurBuffer)
    b.conf = {"publication": {"limite_file_par_canal": 10}}
    b.reglages, b._org, b._file = {}, "o", {}
    b._canaux = {"tiktok": {"id": "c"}}
    crees = []

    def gql(req, variables=None, tentatives=3):
        if req == Q_FILE:
            quand = (date + decalage).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            return {"posts": {"edges": [{"node": {"id": "ancien", "dueAt": quand, "text": texte_buffer}}]}}
        assert req == M_CREER
        crees.append(variables)
        return {"createPost": {"__typename": "PostActionSuccess", "post": {"id": "nouveau"}}}
    b.gql = gql
    p = Publication(cle="EP1-tiktok", episode_id="EP1", plateforme="tiktok", date=date, texte="Bro\nligne 2", titre="T",
                    hashtags=[], video_url="https://x/v.mp4", contenu_ia=False, brouillon=False, miniature_ms=0,
                    premier_commentaire="")
    assert b.places_disponibles("tiktok") == 9
    return b._programmer(p).id_distant, len(crees)


def test_deja_dans_buffer():
    assert essai("Bro\nligne 2") == ("ancien", 0)


def test_autre_video_ou_autre_heure():
    assert essai("Autre") == ("nouveau", 1)
    assert essai("Bro", timedelta(hours=4)) == ("nouveau", 1)


def test_le_passage_lit_le_dernier_etat():
    w = yaml.safe_load((Path(__file__).parent.parent / ".github/workflows/cycle.yml").read_text(encoding="utf-8"))
    assert next(e for e in w["jobs"]["cycle"]["steps"] if "checkout" in e.get("uses", ""))["with"]["ref"] == "main"
