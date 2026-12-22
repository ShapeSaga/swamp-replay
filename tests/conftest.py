"""Les tests n'utilisent jamais le vrai réceptionniste (etat/relais.json du dépôt)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def sans_receptionniste(monkeypatch):
    from robot.orchestrateur import Orchestrateur
    monkeypatch.setattr(Orchestrateur, "adresse_relais", lambda self: None)


@pytest.fixture(autouse=True)
def validation_manuelle(monkeypatch):
    """Les anciens tests vérifient les ✅ / ❌ ; le mode automatique a ses propres tests (test_validation_auto.py)."""
    import robot.config
    vraie = robot.config.charger_config

    def charger(*a, **k):
        conf = vraie(*a, **k)
        conf["validation"]["automatique"] = False
        return conf
    monkeypatch.setattr(robot.config, "charger_config", charger)
