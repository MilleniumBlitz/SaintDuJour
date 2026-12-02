from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from discord_webhook import DiscordWebhook
from dotenv import load_dotenv
from html import escape
import os
import re
import requests
import logging
from typing import Optional
from urllib.parse import unquote, urljoin, urlsplit

from babel.dates import format_date

# Chargement des variables d'environnement contenues dans le fichier .env
load_dotenv()

SAINTS_API_URL = os.getenv("SAINTS_API_URL") or os.getenv("DISCORD_SAINTS_API_URL")
LIMITE_DISCORD = 2000
LIMITE_TELEGRAM = 4096
AUCUN_SAINT = "Aucun saint trouvé aujourd’hui."
FINS_DE_PHRASE = re.compile(
    r'(?P<reference>\([^()\n]*\))|(?:[!?…]+|(?<!\b[A-Z])(?<!\bMme)(?<!\bMlle)\.+)'
    r'[»”"’\)\]]*(?=\s|$)|(?=\n[ \t]*\n)|\Z'
)

# Récupération de l'URL du webhook discord
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL")
DISCORD_ENABLED = os.getenv("DISCORD_ENABLED") == "1"

# Configuration de Telegram
TELEGRAM_ENABLED = os.getenv("TELEGRAM_ENABLED", "1") == "1"
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

# Configuration du logger
logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    filename="saint_du_jour.log"
)
logging.getLogger("requests").setLevel(logging.ERROR)


@dataclass(frozen=True)
class SaintDuJour:
    nom: str
    sous_titre: str
    description: str
    source: str
    image_url: Optional[str]


def recuperer_saints_du_jour(date_jour: date) -> list[dict]:
    if not SAINTS_API_URL:
        raise RuntimeError("Définis SAINTS_API_URL pour configurer l’API des saints.")

    reponse = requests.get(
        SAINTS_API_URL,
        params={"jour": date_jour.day, "mois": date_jour.month},
        timeout=15,
    )
    reponse.raise_for_status()
    return reponse.json()


def telecharger_image(saint: SaintDuJour) -> Optional[tuple[bytes, str]]:
    if not saint.image_url:
        return None

    url_image = urljoin(SAINTS_API_URL, saint.image_url)
    try:
        reponse = requests.get(url_image, timeout=15)
        reponse.raise_for_status()
    except requests.RequestException:
        logger.warning("Impossible de télécharger la photo de %s", saint.nom)
        return None

    nom_image = unquote(urlsplit(url_image).path.rsplit("/", 1)[-1]) or "photo.jpg"
    return reponse.content, nom_image


def formater_sous_titre(saint: dict) -> str:
    titre = (saint.get("titre") or "").strip()
    date_biographique = (saint.get("date_naissance") or "").strip()
    if date_biographique.startswith("(") and date_biographique.endswith(")"):
        date_biographique = date_biographique[1:-1].strip()
    if date_biographique.casefold() in {"none", "null", "-"}:
        date_biographique = ""
    date_biographique = re.sub(r"†\s*(?=\d)", "† ", date_biographique)
    return " · ".join(filter(None, (titre, date_biographique)))


def preparer_saints(saints: list[dict]) -> list[SaintDuJour]:
    return [
        SaintDuJour(
            nom=saint["nom"],
            sous_titre=formater_sous_titre(saint),
            description=(saint.get("description") or "").replace("\r\n", "\n").strip(),
            source=(saint.get("source") or "").replace("\r\n", "\n").strip(),
            image_url=saint.get("image_url"),
        )
        for saint in saints
    ]


def longueur_discord(texte: str) -> int:
    return len(texte.encode("utf-16-le")) // 2


def decouper_texte_discord(texte: str) -> Optional[list[str]]:
    messages = []
    debut = fin = 0
    for limite in FINS_DE_PHRASE.finditer(texte):
        # Les points des références entre parenthèses ne terminent pas la phrase.
        if limite.group("reference"):
            continue
        position = limite.end()
        bloc = texte[debut:position].strip()
        if longueur_discord(bloc) > LIMITE_DISCORD:
            if debut == fin:
                return None
            messages.append(texte[debut:fin].strip())
            debut = fin
            if longueur_discord(texte[debut:position].strip()) > LIMITE_DISCORD:
                return None
        fin = position

    if dernier_bloc := texte[debut:].strip():
        messages.append(dernier_bloc)
    return messages


def publier_discord(contenu=None, fichier=None):
    webhook = DiscordWebhook(
        url=DISCORD_WEBHOOK_URL,
        content=contenu,
        rate_limit_retry=True,
        timeout=15,
        allowed_mentions={"parse": []},
    )
    if fichier is not None:
        donnees, nom = fichier
        webhook.add_file(donnees, nom)
    webhook.execute().raise_for_status()


def envoyer_saint_du_jour_discord(saints_du_jour: list[SaintDuJour], date_affichee: str):
    if not saints_du_jour:
        publier_discord(f"{date_affichee}\n{AUCUN_SAINT}")
        return

    for index, saint in enumerate(saints_du_jour):
        entete = f"## {saint.nom}"
        if saint.sous_titre:
            entete = f"{entete}\n*{saint.sous_titre}*"
        if index == 0:
            entete = f"{date_affichee}\n{entete}"
        bloc_source = f"**Source**\n{saint.source}" if saint.source else ""
        texte = f"{entete}\n\n{saint.description}"
        messages = decouper_texte_discord(texte)
        if messages is None:
            publier_discord(entete, fichier=(saint.description.encode("utf-8"), "description.txt"))
        else:
            if bloc_source:
                dernier_message = f"{messages[-1]}\n\n{bloc_source}"
                if longueur_discord(dernier_message) <= LIMITE_DISCORD:
                    messages[-1] = dernier_message
                    bloc_source = ""
            for message in messages:
                publier_discord(message)

        if bloc_source:
            if longueur_discord(bloc_source) <= LIMITE_DISCORD:
                publier_discord(bloc_source)
            else:
                publier_discord("**Source**", fichier=(saint.source.encode("utf-8"), "source.txt"))

        if fichier := telecharger_image(saint):
            publier_discord(fichier=fichier)


def publier_telegram(methode: str, **parametres) -> bool:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{methode}"
    try:
        reponse = requests.post(url, timeout=15, **parametres)
        reponse.raise_for_status()
        resultat = reponse.json()
    except requests.RequestException as erreur:
        detail = erreur.response.status_code if erreur.response is not None else type(erreur).__name__
        logger.error("Échec de l’envoi Telegram (%s) : %s", methode, detail)
        return False

    if not isinstance(resultat, dict) or resultat.get("ok") is not True:
        logger.error("Échec de l’envoi Telegram (%s) : réponse sans confirmation de succès", methode)
        return False
    return True


def assembler_messages_telegram(blocs: list[tuple[str, str, str, str]]) -> Iterator[str]:
    message = ""
    longueur = 0
    for separateur, texte, ouverture, fermeture in blocs:
        texte = texte.strip()
        while texte:
            liaison = separateur if message else ""
            espace = LIMITE_TELEGRAM - longueur - len(liaison)
            if espace <= 0 or (message and ouverture and espace < len(texte) <= LIMITE_TELEGRAM):
                yield message
                message, longueur = "", 0
                continue

            fin = min(len(texte), espace)
            if fin < len(texte):
                # Préserver les paragraphes et les mots quand une coupure est nécessaire.
                for limite in ("\n\n", "\n", " "):
                    position = texte.rfind(limite, fin // 2, fin + 1)
                    if position > 0:
                        fin = position
                        break

            fragment = texte[:fin].rstrip()
            message += f"{liaison}{ouverture}{escape(fragment, quote=False)}{fermeture}"
            longueur += len(liaison) + len(fragment)
            texte = texte[fin:].lstrip()
            if texte:
                yield message
                message, longueur = "", 0

    if message:
        yield message


def publier_message_telegram(texte: str) -> bool:
    return publier_telegram(
        "sendMessage",
        json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": texte,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        },
    )


def envoyer_saint_du_jour_telegram(saints_du_jour: list[SaintDuJour], date_affichee: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logger.error("TELEGRAM_BOT_TOKEN et TELEGRAM_CHAT_ID sont requis pour publier sur Telegram")
        return False

    calendrier = f"📅 {date_affichee}"
    if not saints_du_jour:
        return publier_message_telegram(f"<i>{escape(calendrier)}</i>\n\n{AUCUN_SAINT}")

    succes = True
    for index, saint in enumerate(saints_du_jour):
        if fichier := telecharger_image(saint):
            donnees, nom = fichier
            photo_envoyee = publier_telegram(
                "sendPhoto",
                data={"chat_id": TELEGRAM_CHAT_ID},
                files={"photo": (nom, donnees)},
            )
            if not photo_envoyee:
                succes = False
        elif saint.image_url:
            succes = False

        blocs = []
        if index == 0:
            blocs.append(("", calendrier, "<i>", "</i>"))
        blocs.extend([
            ("\n\n", saint.nom, "<b>", "</b>"),
            ("\n", saint.sous_titre, "<i>", "</i>"),
            ("\n\n", saint.description, "", ""),
        ])

        source = saint.source
        if re.fullmatch(r"https?://[^\s<>\"']+", source, flags=re.IGNORECASE):
            blocs.append(("\n\n", "Consulter la source", f'<a href="{escape(source)}">', "</a>"))
        elif source:
            blocs.extend([
                ("\n\n", "Source", "<b>", "</b>"),
                ("\n", source, "", ""),
            ])

        for message in assembler_messages_telegram(blocs):
            if not publier_message_telegram(message):
                succes = False

    return succes


if __name__ == "__main__":
    date_jour = date.today()
    saints_du_jour = preparer_saints(recuperer_saints_du_jour(date_jour))
    date_affichee = format_date(date_jour, format="full", locale="fr_FR").capitalize()
    succes_telegram = True
    try:
        if DISCORD_ENABLED:
            envoyer_saint_du_jour_discord(saints_du_jour, date_affichee)
    finally:
        if TELEGRAM_ENABLED:
            succes_telegram = envoyer_saint_du_jour_telegram(saints_du_jour, date_affichee)
    if not succes_telegram:
        raise SystemExit(1)
