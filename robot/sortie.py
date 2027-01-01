"""Instagram et TikTok : chaque vidéo doit vraiment sortir (Chahine, 01/01/2027). Même fichier dans les 4 robots.

Après l'heure prévue, Buffer est interrogé : « sent » = sortie. En erreur ou bloquée = le post est refait, encore et
encore pendant 48 h (30 min, 1 h, 2 h… entre deux essais), dès le 2e essai sans le choix de la miniature (option la plus fragile).
Un réseau abandonné après des refus de Buffer est repris de la même façon. Jamais de doublon : rien n'est refait sans une lecture
réussie de Buffer qui montre que la vidéo n'est ni sortie ni en route. Le 01/01, un filtre de date de Buffer rendait une liste vide :
des vidéos sorties semblaient absentes. Une vidéo n'est donc « absente » que si la liste remonte plus loin qu'elle, à 2 lectures
de suite, et un post que Buffer avait accepté n'est jamais refait pour cette raison (alerte seulement). config.yaml > publication.relancer_sorties: false = on note ce qu'on ferait, sans rien refaire.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from .etat import PROGRAMME, PUBLIE, VALIDE
from .publieurs import ErreurPublication

log = logging.getLogger(__name__)
RESEAUX = {"instagram": "Instagram", "tiktok": "TikTok"}
DELAI = timedelta(minutes=30)            # Buffer met jusqu'à 12 min à publier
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


def controler(orch) -> None:
    if orch.etat.donnees["pause"] or orch.essai:
        return
    t, memo = orch.maintenant(), orch.etat.donnees.setdefault("sorties_lues", {})
    for p in RESEAUX:
        liste = [(cle, f) for cle, f in sorted(orch.etat.episodes.items()) if a_suivre(f, p, t)]
        pub = orch.publieurs.get(p)
        if not liste or not hasattr(pub, "posts_recents") or (memo.get(p) and t - lire(memo[p]) < PAUSE):
            continue
        memo[p] = t.isoformat()
        try:
            posts = pub.posts_recents(p)
        except ErreurPublication as exc:                      # Buffer illisible : on ne refait rien à l'aveugle
            log.warning("Sorties %s : Buffer illisible (%s)", p, exc)
            orch.alerter(f"sorties-{p}", f"Je n'arrive pas à lire Buffer pour vérifier {RESEAUX[p]} : {exc}")
            continue
        for cle, f in liste:
            s = f.get("sorties", {}).get(p) or {}
            if s.get("annule") or (s.get("motif") == "absent de Buffer" and "vues_absente" not in s and not s.get("ok")):
                f["sorties"].pop(p)                           # fausse alerte du 01/01 : on repart de zéro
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
        f["programme"][p] = {**(f["programme"].get(p) or {"message": "sorti"}), "id": post["id"]}
        for k in ("vues_absente", "ferait", "introuvable"):
            s.pop(k, None)
        (f.get("abandon") or {}).pop(p, None)
        if s.get("essais"):
            orch.bot.envoyer_message(f"✅ {cle} est bien sorti sur {RESEAUX[p]} après {s['essais']} nouvel(s) essai(s).")
        return
    if statut in ("scheduled", "sending") and t - prevu < BLOQUE:
        f["programme"].setdefault(p, {"id": post["id"], "message": f"programmé pour {post.get('dueAt')}"})
        (f.get("abandon") or {}).pop(p, None)
        s["vues_absente"] = 0
        return                                                # en route : revu au prochain passage
    if statut == "sending":
        orch.alerter(f"sortie-{cle}-{p}", f"{cle} est bloqué en cours d'envoi sur {RESEAUX[p]} dans Buffer, je continue de vérifier.")
        return                                                # peut encore sortir : le refaire créerait un doublon
    if not post:
        dates = [lire(n["dueAt"]) for n in posts if n.get("dueAt") and n.get("status") == "sent"]
        if not dates or min(dates) > prevu - timedelta(hours=1):
            orch.alerter(f"sorties-{p}", f"La liste de Buffer est incomplète pour {RESEAUX[p]}, je ne peux pas vérifier {cle}.")
            return                                            # liste vide ou trop courte : elle ne prouve rien
        s["vues_absente"] = s.get("vues_absente", 0) + 1
        if s["vues_absente"] < 2:
            return
        if ident:                                             # accepté par Buffer puis introuvable : souvent déjà sorti (Swamp EP146, EP147 TikTok)
            s["introuvable"] = [[n["id"], n.get("status"), n["dueAt"], debut(n.get("text"))[:60]] for n in posts
                                if n.get("dueAt") and abs(lire(n["dueAt"]) - prevu) <= timedelta(hours=2)]
            s["prochain"] = (t + timedelta(hours=6)).isoformat()
            orch.alerter(f"sortie-{cle}-{p}", f"{cle} : Buffer ne montre plus ce post {RESEAUX[p]}. Je ne le refais pas pour éviter un doublon, regarde s'il est sur le compte.")
            return
    if not orch.conf["publication"].get("relancer_sorties"):
        s["ferait"] = f"refaire ({(post or {}).get('status') or 'absent'})"
        return
    relancer(orch, pub, p, cle, f, s, ep, post, t)


def relancer(orch, pub, p: str, cle: str, f: dict, s: dict, ep: dict, post: dict | None, t: datetime) -> None:
    motif = ((post or {}).get("error") or {}).get("message") or ("bloqué dans Buffer" if post else "absent de Buffer")
    n = s.get("essais", 0) + 1
    heure = max(datetime.fromisoformat(f["creneau"]), t + timedelta(minutes=10)).astimezone(timezone.utc)
    s.update(essais=n, vues_absente=0, motif=motif[:300], prochain=(t + min(timedelta(minutes=30 * 2 ** (n - 1)), timedelta(hours=8))).isoformat())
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
