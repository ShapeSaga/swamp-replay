"""Validation automatique (demande de Chahine, 23/12) : une vraie vidéo n'attend plus de ✅."""
import json
from datetime import timezone

import yaml
from robot.config import RACINE
from test_planning import episodes
from test_semaine import etat_vide, orch, paris


def auto(tmp_path, quand, etat):
    o, pub = orch(tmp_path, quand, etat)
    o.conf["validation"]["automatique"] = True
    return o, pub


def test_active_dans_le_vrai_config():
    assert yaml.safe_load((RACINE / "config.yaml").read_text(encoding="utf-8"))["validation"]["automatique"] is True


def test_nouvelle_video_programmee_sans_clic(tmp_path):
    etat = etat_vide(tmp_path)
    episodes(tmp_path, "EP010")
    o, pub = auto(tmp_path, paris(26, 9), etat)
    o.envoyer_nouveaux()
    assert etat.episodes["EP010"]["statut"] == "valide"
    textes = " ".join(str(m) for m in o.bot.messages)
    assert "à valider" not in textes and "en attente de ton" not in textes and "48 h" not in textes
    o.publier_valides()
    assert etat.episodes["EP010"]["statut"] == "programme" and pub.dates


def test_video_deja_en_attente_validee_et_test_toujours_manuel(tmp_path):
    etat = etat_vide(tmp_path)
    base = {"statut": "envoye", "message_id": 1, "programme": {}, "envoye_le": paris(24, 10).isoformat(), "titre": "t"}
    etat.donnees["episodes"] = {
        "EP001": dict(base, test=False, creneau_prevu=paris(27, 12).astimezone(timezone.utc).isoformat()),
        "EP002": dict(base, test=True, envoye_le=paris(26, 8).isoformat()),
        "EP003": dict(base, test=False, statut="refuse"), "EP004": dict(base, test=False, statut="expire")}
    o, _ = auto(tmp_path, paris(26, 12), etat)
    o.gerer_delais()
    assert [f["statut"] for f in etat.episodes.values()] == ["valide", "envoye", "refuse", "expire"]


def test_episode_test_reste_manuel(tmp_path):
    etat = etat_vide(tmp_path)
    episodes(tmp_path, "EP011")
    fj = tmp_path / "EP011.json"
    fj.write_text(json.dumps(dict(json.loads(fj.read_text(encoding="utf-8")), test=True)), encoding="utf-8")
    o, _ = auto(tmp_path, paris(26, 9), etat)
    o.envoyer_nouveaux()
    assert etat.episodes["EP011"]["statut"] == "envoye"
