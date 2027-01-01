"""Publication via l'API GraphQL de Buffer (ouverte à l'offre gratuite depuis 2026).

Documentation : https://developers.buffer.com
- Point d'accès unique : POST https://api.buffer.com (GraphQL), en-tête « Authorization: Bearer <clé> ».
- Vidéo : pas d'envoi de fichier, uniquement une URL publique (assets: [{video: {url}}]).
- Programmation : mode customScheduled + dueAt (UTC), schedulingType automatic.
- Offre gratuite (doc Buffer, oct. 2026) : 1 clé d'API, 100 requêtes / 24 h, 3 000 / 30 jours.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from ..reseau import ErreurHTTP, requete
from .base import ErreurPublication, Publication, Publieur, Resultat

log = logging.getLogger(__name__)

URL = "https://api.buffer.com"

Q_ORGANISATIONS = "query { account { organizations { id name } } }"
Q_CANAUX = """query Canaux($org: OrganizationId!) {
  channels(input: {organizationId: $org}) { id name displayName service isQueuePaused }
}"""
Q_FILE = """query File($org: OrganizationId!, $canal: ChannelId!) {
  posts(first: 50, input: {organizationId: $org, filter: {status: [scheduled], channelIds: [$canal]}}) {
    edges { node { id dueAt text } }
  }
}"""
Q_RECENTS = """query Recents($org: OrganizationId!, $canal: ChannelId!, $depuis: DateTime!) {
  posts(first: 50, input: {organizationId: $org, sort: [{field: dueAt, direction: desc}],
        filter: {status: [scheduled, sending, sent, error], channelIds: [$canal], startDate: $depuis}}) {
    edges { node { id status dueAt text externalLink error { message } } }
  }
}"""
Q_STATS = """query Stats($org: OrganizationId!, $canal: ChannelId!) {
  posts(first: 30, input: {organizationId: $org, filter: {status: [sent], channelIds: [$canal]}}) {
    edges { node { id text dueAt metrics { name value } } }
  }
}"""
M_CREER = """mutation Creer($input: CreatePostInput!) {
  createPost(input: $input) {
    __typename
    ... on PostActionSuccess { post { id dueAt } }
    ... on MutationError { message }
  }
}"""


M_SUPPRIMER = """mutation Supprimer($input: DeletePostInput!) {
  deletePost(input: $input) { __typename ... on DeletePostSuccess { id } }
}"""


class PublieurBuffer(Publieur):
    nom = "buffer"
    programmation_distante = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reglages = self.conf["publication"]["buffer"]
        self._org: str | None = self.reglages.get("organisation_id") or None
        self._canaux: dict[str, dict] | None = None
        self._file: dict[str, list[dict]] = {}          # posts programmés vus dans Buffer, par réseau

    @property
    def limite_file(self) -> int | None:
        return int(self.conf["publication"].get("limite_file_par_canal", 10))

    # ------------------------------------------------------------------ GraphQL
    def gql(self, requete_gql: str, variables: dict | None = None, tentatives: int = 3) -> dict:
        if not self.secrets.buffer:
            raise ErreurPublication("BUFFER_API_KEY absente", temporaire=False)
        try:
            rep = requete(self.session, "POST", URL, json={"query": requete_gql, "variables": variables or {}},
                          headers={"Authorization": f"Bearer {self.secrets.buffer}"},
                          tentatives=tentatives, etiquette="Buffer")
        except ErreurHTTP as exc:
            raise ErreurPublication(f"Buffer : {exc}", temporaire=exc.statut not in (400, 401, 403)) from exc
        corps = rep.json()
        if corps.get("errors"):
            messages = "; ".join(e.get("message", "?") for e in corps["errors"])
            raise ErreurPublication(f"Buffer GraphQL : {messages}", temporaire=False)
        return corps.get("data") or {}

    def organisation(self) -> str:
        if not self._org:
            orgs = self.gql(Q_ORGANISATIONS)["account"]["organizations"]
            if not orgs:
                raise ErreurPublication("aucune organisation Buffer", temporaire=False)
            self._org = orgs[0]["id"]
        return self._org

    def canaux(self) -> dict[str, dict]:
        """Canaux par plateforme (« service » Buffer en minuscules)."""
        if self._canaux is None:
            liste = self.gql(Q_CANAUX, {"org": self.organisation()})["channels"]
            imposes = {p: c for p, c in (self.reglages.get("canaux") or {}).items() if c}
            self._canaux = {}
            for canal in liste:
                service = str(canal.get("service", "")).lower()
                if service in imposes and canal["id"] != imposes[service]:
                    continue
                self._canaux.setdefault(service, canal)
        return self._canaux

    def canal(self, plateforme: str) -> dict:
        canal = self.canaux().get(plateforme)
        if not canal:
            raise ErreurPublication(f"aucun canal {plateforme} connecté dans Buffer", temporaire=False)
        return canal

    # ------------------------------------------------------------------ interface
    def tester_connexion(self) -> str:
        canaux = self.canaux()
        voulues = [p for p in self.conf["publication"]["plateformes"]
                   if self.conf["publication"]["publieurs"].get(p) == "buffer"]
        manquants = [p for p in voulues if p not in canaux]
        resume = ", ".join(f"{s} ({c.get('displayName') or c.get('name')})" for s, c in canaux.items())
        if manquants:
            raise ErreurPublication(f"canaux absents dans Buffer : {', '.join(manquants)} (trouvés : {resume or 'aucun'})",
                                    temporaire=False)
        en_pause = [s for s, c in canaux.items() if c.get("isQueuePaused") and s in voulues]
        if en_pause:
            resume += f" — ATTENTION file en pause : {', '.join(en_pause)}"
        return f"Buffer OK : {resume}"

    def places_disponibles(self, plateforme: str) -> int | None:
        canal = self.canal(plateforme)
        data = self.gql(Q_FILE, {"org": self.organisation(), "canal": canal["id"]})
        self._file[plateforme] = [e["node"] for e in data["posts"]["edges"]]
        return max(0, (self.limite_file or 10) - len(self._file[plateforme]))

    def posts_recents(self, plateforme: str, depuis: datetime) -> list[dict]:
        """Posts programmés, en cours, sortis ou en erreur depuis cette date (robot/sortie.py)."""
        data = self.gql(Q_RECENTS, {"org": self.organisation(), "canal": self.canal(plateforme)["id"], "depuis": self.date_utc(depuis)})
        return [e["node"] for e in data["posts"]["edges"] or []]

    def deja_programme(self, pub: Publication, quand: str) -> str | None:
        """Post Buffer identique (même réseau, même heure, même première ligne) : évite les doublons du 27/12."""
        def debut(t): return (t or "").strip().split("\n")[0].strip()
        if not debut(pub.texte):
            return None
        return next((n["id"] for n in self._file.get(pub.plateforme, [])
                     if n.get("dueAt") and datetime.fromisoformat(n["dueAt"].replace("Z", "+00:00")) == datetime.fromisoformat(quand.replace("Z", "+00:00"))
                     and debut(n.get("text")) == debut(pub.texte)), None)

    def metadonnees(self, pub: Publication) -> dict:
        """Uniquement des champs qui existent dans le schéma Buffer (vérifié sur developers.buffer.com).

        YouTube : title, privacy, categoryId, license, notifySubscribers, embeddable, madeForKids.
        Instagram : type, firstComment, geolocation, shouldShareToFeed, stickerFields.
        TikTok : title (photos), isAiGenerated (vidéos).
        Il n'existe PAS de champ « IA » pour YouTube/Instagram dans l'API : `aiAssisted` (niveau post) suffit.
        """
        if pub.plateforme == "youtube":
            return {"youtube": {
                "title": (pub.titre or pub.texte.splitlines()[0])[:100],
                "categoryId": str(self.reglages.get("youtube_categorie", "24")),
                "privacy": "public",
                "madeForKids": False,
                "notifySubscribers": True,
                "embeddable": True,
            }}
        if pub.plateforme == "instagram" and pub.story:
            return {"instagram": {"type": "story", "shouldShareToFeed": False}}
        if pub.plateforme == "instagram":
            # firstComment est réservé aux plans payants de Buffer : le sondage est déjà dans la légende
            return {"instagram": {"type": "reel", "shouldShareToFeed": True}}
        if pub.plateforme == "tiktok":
            return {"tiktok": {"isAiGenerated": True}} if pub.contenu_ia else {}
        return {}

    def _programmer(self, pub: Publication) -> Resultat:
        if not pub.video_url:
            raise ErreurPublication("adresse publique de la vidéo manquante", temporaire=False)
        canal = self.canal(pub.plateforme)
        au_plus_tot = datetime.now(timezone.utc) + timedelta(minutes=5)
        date = max(pub.date, au_plus_tot)
        video: dict = {"url": pub.video_url}
        if pub.plateforme in ("tiktok", "instagram") and not pub.story and not pub.sans_options:
            video["metadata"] = {"thumbnailOffset": int(pub.miniature_ms)}
        entree = {
            "channelId": canal["id"],
            "text": pub.texte,
            "schedulingType": "automatic",
            "mode": "customScheduled",
            "dueAt": self.date_utc(date),
            "assets": [{"video": video}],
            "metadata": self.metadonnees(pub),
            "aiAssisted": pub.contenu_ia,
        }
        if not pub.brouillon and pub.plateforme not in self._file:
            self.places_disponibles(pub.plateforme)     # jamais de création sans avoir lu la file (doublons) ; illisible = prochain passage
        deja = None if pub.brouillon else self.deja_programme(pub, entree["dueAt"])
        if deja:
            log.warning("Buffer : %s déjà programmé sur %s (post %s), pas de doublon", pub.episode_id, pub.plateforme, deja)
            return Resultat(id_distant=deja, message=f"programmé pour {entree['dueAt']}")
        if pub.brouillon:                       # test : rien ne sera publié
            entree.pop("dueAt"); entree["mode"] = "addToQueue"; entree["saveToDraft"] = True
        res = self.gql(M_CREER, {"input": entree}, tentatives=1)["createPost"]
        if not res.get("post") and re.search(r"plan|upgrade|paid|payant", str(res.get("message", "")), re.I):
            log.warning("Buffer %s : option payante refusée (%s), nouvel essai sans option", pub.plateforme, res.get("message"))
            entree["assets"] = [{"video": {"url": pub.video_url}}]          # sans choix de miniature
            res = self.gql(M_CREER, {"input": entree}, tentatives=1)["createPost"]
        if res.get("__typename") == "PostActionSuccess" or res.get("post"):
            post = res["post"]
            quand = "BROUILLON (rien publié)" if pub.brouillon else f"programmé pour {entree['dueAt']}"
            log.info("Buffer : %s %s sur %s (post %s)", pub.episode_id, quand, pub.plateforme, post["id"])
            return Resultat(id_distant=post["id"], message=quand)
        raise ErreurPublication(f"Buffer a refusé le post : {res.get('message', res)}", temporaire=False)

    def supprimer(self, id_distant: str) -> None:
        """Retire un post programmé de Buffer (ne touche pas une vidéo déjà publiée sur le réseau)."""
        res = self.gql(M_SUPPRIMER, {"input": {"id": id_distant}}, tentatives=1)["deletePost"]
        if res.get("__typename") != "DeletePostSuccess":
            raise ErreurPublication(f"Buffer n'a pas supprimé le post {id_distant} : {res}", temporaire=False)

    def statistiques(self, depuis: datetime) -> dict | None:
        resultat: dict = {}
        for service, canal in self.canaux().items():
            try:
                edges = self.gql(Q_STATS, {"org": self.organisation(), "canal": canal["id"]})["posts"]["edges"]
            except ErreurPublication as exc:
                log.warning("Statistiques Buffer %s indisponibles : %s", service, exc)
                continue
            posts = []
            for e in edges:
                n = e["node"]
                due = n.get("dueAt")
                if due and datetime.fromisoformat(due.replace("Z", "+00:00")) < depuis:
                    continue
                mesures = {m["name"]: m.get("value") for m in (n.get("metrics") or []) if m.get("name")}
                posts.append({"id": n["id"], "texte": (n.get("text") or "")[:80], "date": due, "mesures": mesures})
            resultat[service] = {"posts": posts}
        return resultat
