"""Lire les commentaires sans réponse et y répondre, par l'API officielle de Buffer.

Sert au PC (clé locale) et à GitHub (branche « commentaires », clé dans les secrets du dépôt).
Quota Buffer gratuit : 100 requêtes / 24 h, partagées avec la publication des vidéos -> MAX_REPONSES bas.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request

URL = "https://api.buffer.com"
MAX_REPONSES = 25

Q_INBOX = """query($i:EngagementInboxByChannelIdsInput!,$n:Int){engagementInboxByChannelIds(first:$n,input:$i){
 pageInfo{hasNextPage} edges{node{... on Comment{id text status author{username} serviceType isOwnEngagement
 isDeleted isHidden parentId postId publishedAt publicUrl}}}}}"""
Q_POSTS = """query($o:OrganizationId!){posts(first:50,input:{organizationId:$o,filter:{status:[sent]}}){edges{node{id text}}}}"""
Q_ETAT = """query($i:EngagementByIdInput!){engagementById(input:$i){... on Comment{id status isOwnEngagement}}}"""
M_REPONDRE = """mutation($i:ReplyToEngagementInput!){replyToEngagement(input:$i){__typename
 ... on ReplyToEngagementSuccess{engagement{id ... on Comment{status}} usageLimit{used limit}}
 ... on LimitReachedError{message} ... on VoidMutationError{message}}}"""


class Erreur(Exception):
    pass


def gql(cle, requete, variables=None):
    r = urllib.request.Request(URL, json.dumps({"query": requete, "variables": variables or {}}).encode(), {
        "Authorization": "Bearer " + cle, "Content-Type": "application/json", "User-Agent": "robot-commentaires/1.0"})
    try:
        with urllib.request.urlopen(r, timeout=40) as f:
            corps = json.load(f)
    except urllib.error.HTTPError as e:
        raise Erreur(f"Buffer HTTP {e.code} : {e.read().decode('utf-8', 'replace')[:300]}")
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise Erreur(f"Buffer injoignable : {e}")
    if corps.get("errors"):
        raise Erreur("; ".join(e.get("message", "?") for e in corps["errors"])[:500])
    return corps["data"]


def lire(cle):
    """3 requêtes au plus."""
    org = gql(cle, "{account{organizations{id}}}")["account"]["organizations"][0]["id"]
    boite = gql(cle, Q_INBOX, {"n": 100, "i": {"organizationId": org, "engagementType": "comment",
                                              "filters": {"status": "unreplied"}}})["engagementInboxByChannelIds"]
    coms = [e["node"] for e in boite["edges"]]
    coms = [c for c in coms if not (c["isOwnEngagement"] or c["isDeleted"] or c["isHidden"])]
    textes = {}
    if coms:
        try:
            textes = {e["node"]["id"]: e["node"]["text"] for e in gql(cle, Q_POSTS, {"o": org})["posts"]["edges"]}
        except Erreur:
            pass  # le texte de la vidéo aide à répondre, mais n'est pas indispensable
    return [{"id": c["id"], "reseau": c["serviceType"], "auteur": c["author"]["username"], "texte": c["text"] or "",
             "date": c["publishedAt"], "lien": c["publicUrl"], "reponse_a_un_commentaire": bool(c["parentId"]),
             "video": (textes.get(c["postId"]) or "")[:300]} for c in coms]


def refus(texte):
    """Dernier filet avant publication : raison du refus, ou None."""
    if not isinstance(texte, str) or not texte.strip():
        return "vide"
    if len(texte) > 220:
        return "trop long"
    if re.search(r"https?://|www\.|\b[\w-]+\.(com|net|org|io|gg|ly|tn|fr|me|co)\b|\S+@\S+\.\w+|\d{7,}", texte, re.I):
        return "lien, adresse ou numéro interdit"
    return None


def repondre(cle, reponses):
    bilan = []
    for r in reponses[:MAX_REPONSES]:
        ligne = {"id": r.get("id"), "texte": r.get("texte")}
        try:
            motif = refus(r.get("texte"))
            if motif:
                ligne["resultat"] = "refusé : " + motif
            else:
                etat = gql(cle, Q_ETAT, {"i": {"engagementId": r["id"], "engagementType": "comment"}})["engagementById"]
                if etat["status"] != "unreplied" or etat["isOwnEngagement"]:
                    ligne["resultat"] = "déjà traité"
                else:
                    rep = gql(cle, M_REPONDRE, {"i": {"engagementId": r["id"], "engagementType": "comment",
                                                     "text": r["texte"].strip()}})["replyToEngagement"]
                    ok = rep["__typename"] == "ReplyToEngagementSuccess"
                    ligne["resultat"] = "envoyé" if ok else "refusé par Buffer : " + str(rep.get("message"))
                    if rep["__typename"] == "LimitReachedError":
                        bilan.append(ligne)
                        break
        except (Erreur, KeyError, TypeError) as e:
            ligne["resultat"] = f"erreur : {e}"
        bilan.append(ligne)
    return bilan


def traiter(cle, demande):
    """demande = {"id": …, "action": "lire"} ou {"id": …, "action": "repondre", "reponses": [{id, texte}]}"""
    sortie = {"id": demande.get("id"), "action": demande.get("action")}
    try:
        if not cle:
            raise Erreur("clé Buffer absente")
        if demande.get("action") == "lire":
            sortie["commentaires"] = lire(cle)
        elif demande.get("action") == "repondre":
            sortie["bilan"] = repondre(cle, demande.get("reponses") or [])
        else:
            raise Erreur("action inconnue")
        sortie["ok"] = True
    except Exception as e:  # le PC doit toujours recevoir une réponse lisible
        sortie.update(ok=False, erreur=str(e)[:500])
    return sortie


if __name__ == "__main__":  # côté GitHub
    with open("demande.json", encoding="utf-8") as f:
        demande = json.load(f)
    sortie = traiter(os.environ.get("BUFFER_API_KEY", "").strip(), demande)
    with open("resultat.json", "w", encoding="utf-8") as f:
        json.dump(sortie, f, ensure_ascii=False, indent=1)
    print("ok" if sortie["ok"] else sortie["erreur"])
    sys.exit(0)
