"""Instagram et TikTok : chaque vidéo doit vraiment sortir (Chahine, 01/01/2027). Même fichier dans les 4 robots.

Après l'heure prévue, Buffer est interrogé : « sent » = sortie. En erreur, disparue ou bloquée = le post est refait, encore et
encore pendant 48 h (30 min, 1 h, 2 h… entre deux essais), dès le 2e essai sans le choix de la miniature (option la plus fragile).
Un réseau abandonné après des refus de Buffer est repris de la même façon. Jamais de doublon : rien n'est refait sans une lecture
réussie de Buffer qui montre que la vidéo n'est ni sortie ni en route.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from .etat import PROGRAMME, PUBLIE, VALIDE
from .publieurs import ErreurPublication

log = logging.getLogger(__name__)
RESEAUX = {"instagram": "Instagram", "tiktok": "TikTok"}
DELAI = timedelta(minutes=20)            # Buffer met quelques minutes à publier
BLOQUE = timedelta(hours=2)              # toujours « programmé » ou « en cours » 2 h après : bloqué
FENETRE = timedelta(hours=48)
PAUSE = timedelta(minutes=25)            # entre deux lectures de Buffer (offre gratuite : 100 requêtes par jour)
ALERTE_APRES = 3


def lire(iso: str | None) -> datetime | None:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")) if iso else None


def a_suivre(f: dict, p: str, t: datetime) -> bool:
    if f.get("statut") not in (VALIDE, PROGRAMME, PUBLIE) or f.get("test") or not f.get("creneau") or not f.get("meta") \
            or not f.get("video_url") or f.get("nettoye"):
        return False
    s = (f.get("sorties") or {}).get(p) or {}
    if s.get("ok") or t - datetime.fromisoformat(f["creneau"]) > FENETRE or (s.get("prochain") and t < lire(s["prochain"])):
        return False
    if (f.get("abandon") or {}).get(p):
        return p not in (f.get("programme") or {})
    return p in (f.get("programme") or {}) and t - (lire(s.get("heure")) or datetime.fromisoformat(f["creneau"])) >= DELAI


def debut(texte: str | None) -> str:
    return (texte or "").strip().split("\n")[0].strip()


def annuler_relances(orch) -> None:
    """Retire de Buffer les posts refaits à tort le 01/01 (vidéos déjà sorties)."""
    for cle, f in sorted(orch.etat.episodes.items()):
        for p, s in list((f.get("sorties") or {}).items()):
            if s.get("heure") and s.get("motif") == "absent de Buffer" and not s.get("annule"):
                try:
                    orch.publieurs[p].supprimer(f["programme"][p]["id"])
                    s["annule"] = "retiré"
                except ErreurPublication as exc:
                    s["annule"] = str(exc)[:200]
                log.warning("%s %s : relance annulée (%s)", cle, p, s["annule"])
                orch.etat.sauvegarder()


def controler(orch) -> None:
    if orch.etat.donnees["pause"] or orch.essai:
        return
    annuler_relances(orch)
    return                                                    # 01/01 21:45 UTC : suspendu, des vidéos sorties étaient vues « absentes »
    t, memo = orch.maintenant(), orch.etat.donnees.setdefault("sorties_lues", {})
    for p in RESEAUX:
        liste = [(cle, f) for cle, f in sorted(orch.etat.episodes.items()) if a_suivre(f, p, t)]
        pub = orch.publieurs.get(p)
        if not liste or not hasattr(pub, "posts_recents") or (memo.get(p) and t - lire(memo[p]) < PAUSE):
            continue
        memo[p] = t.isoformat()
        try:
            posts = pub.posts_recents(p, t - FENETRE - timedelta(days=1))
        except ErreurPublication as exc:                      # Buffer illisible : on ne refait rien à l'aveugle
            log.warning("Sorties %s : Buffer illisible (%s)", p, exc)
            orch.alerter(f"sorties-{p}", f"Je n'arrive pas à lire Buffer pour vérifier {RESEAUX[p]} : {exc}")
            continue
        for cle, f in liste:
            verifier(orch, pub, p, cle, f, posts, t)
            orch.etat.sauvegarder()


def verifier(orch, pub, p: str, cle: str, f: dict, posts: list[dict], t: datetime) -> None:
    s = f.setdefault("sorties", {}).setdefault(p, {})
    prevu = lire(s.get("heure")) or datetime.fromisoformat(f["creneau"])
    ident = (f["programme"].get(p) or {}).get("id")
    ep = dict(f["meta"], id=cle)
    texte = debut(orch.legende(ep))
    post = next((n for n in posts if n["id"] == ident), None)
    if not post or post.get("status") == "error":             # le même texte déjà sorti ou en route sous un autre numéro ?
        post = next((n for n in posts if texte and debut(n.get("text")) == texte and n.get("status") in ("sent", "sending", "scheduled")
                     and lire(n.get("dueAt")) and abs(lire(n["dueAt"]) - prevu) <= timedelta(hours=1)), post)
    statut = (post or {}).get("status")
    if statut == "sent":
        s.update(ok=t.isoformat(), lien=post.get("externalLink"))
        s.pop("prochain", None)
        f["programme"].setdefault(p, {"id": post["id"], "message": "sorti"})
        (f.get("abandon") or {}).pop(p, None)
        if s.get("essais"):
            orch.bot.envoyer_message(f"✅ {cle} est bien sorti sur {RESEAUX[p]} après {s['essais']} nouvel(s) essai(s).")
        return
    if statut in ("scheduled", "sending") and t - prevu < BLOQUE:
        f["programme"].setdefault(p, {"id": post["id"], "message": f"programmé pour {post.get('dueAt')}"})
        (f.get("abandon") or {}).pop(p, None)
        return                                                # en route : revu au prochain passage
    if statut == "sending":
        orch.alerter(f"sortie-{cle}-{p}", f"{cle} est bloqué en cours d'envoi sur {RESEAUX[p]} dans Buffer, je continue de vérifier.")
        return                                                # peut encore sortir : le refaire créerait un doublon
    relancer(orch, pub, p, cle, f, s, ep, post, t)


def relancer(orch, pub, p: str, cle: str, f: dict, s: dict, ep: dict, post: dict | None, t: datetime) -> None:
    motif = ((post or {}).get("error") or {}).get("message") or ("bloqué dans Buffer" if post else "absent de Buffer")
    n = s.get("essais", 0) + 1
    heure = max(datetime.fromisoformat(f["creneau"]), t + timedelta(minutes=10)).astimezone(timezone.utc)
    s.update(essais=n, motif=motif[:300], prochain=(t + min(timedelta(minutes=30 * 2 ** (n - 1)), timedelta(hours=8))).isoformat())
    try:
        if pub.places_disponibles(p) == 0:
            s["essais"] = n - 1
            s["prochain"] = (t + timedelta(minutes=30)).isoformat()
            return                                            # file pleine : ce n'est pas un essai
        if post and post.get("status") == "scheduled":
            pub.supprimer(post["id"])                         # s'il ne part pas, on ne refait rien (doublon)
        elif post and post.get("status") == "error":
            try:
                pub.supprimer(post["id"])
            except ErreurPublication as exc:
                log.warning("%s : ancien post en erreur non effacé (%s)", cle, exc)
        pu = orch.publication(cle, f, ep, p, heure)
        pu.sans_options = n >= 2
        res = pub.programmer(pu)
    except ErreurPublication as exc:
        s["motif"] = str(exc)[:300]
        log.warning("%s : nouvel essai %d refusé sur %s : %s", cle, n, p, exc)
    else:
        f["programme"][p] = {**{k: v for k, v in (f["programme"].get(p) or {}).items() if k == "reseaux"},
                             "id": res.id_distant, "message": res.message}
        (f.get("abandon") or {}).pop(p, None)
        s["heure"] = heure.isoformat()
        s["prochain"] = (heure + DELAI).isoformat() if n == 1 else max(heure + DELAI, lire(s["prochain"])).isoformat()
        log.warning("%s : refait sur %s (essai %d, motif : %s)", cle, p, n, motif)
    if n >= ALERTE_APRES:
        orch.alerter(f"sortie-{cle}-{p}", f"{cle} ne sort pas sur {RESEAUX[p]} après {n} essais, je continue tout seul. Motif donné : {s['motif']}")
