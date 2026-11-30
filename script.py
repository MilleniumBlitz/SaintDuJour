from datetime import date
from discord_webhook import DiscordWebhook
from dotenv import load_dotenv
import os
import re
import requests
import logging
from textwrap import wrap
from typing import Optional
from urllib.parse import unquote, urljoin, urlsplit

from babel.dates import format_date

BASE_URL = "https://liguesaintamedee.ch/"

# Definition d'un Saint
class Saint:

  def __init__(self, nom, description, url_image = None):
    self.nom = nom
    self.description = description
    self.url_image = url_image

# Chargement des variables d'environnement contenues dans le fichier .env
load_dotenv()

API_URL = os.getenv("API_URL")
DISCORD_SAINTS_API_URL = os.getenv(
    "DISCORD_SAINTS_API_URL", "http://192.168.1.38:5001/api/v1/saints"
)
LIMITE_DISCORD = 2000
FINS_DE_PHRASE = re.compile(
    r'(?P<reference>\([^()\n]*\))|(?:[!?…]+|(?<!\b[A-Z])(?<!\bMme)(?<!\bMlle)\.+)'
    r'[»”"’\)\]]*(?=\s|$)|(?=\n[ \t]*\n)|\Z'
)

# Récupération de l'URL du webhook discord
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL")

# Récupération du token du bot Telegram
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

# Récupération de l'identifiant du chat Telegram
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

# Configuration du logger
logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    filename="saint_du_jour.log"
)
logging.getLogger("requests").setLevel(logging.ERROR)

def recuperer_saints_du_jour() -> list[Saint]:

    logger.info('Lancement de la récupération des Saints du jour')

    r = requests.get(API_URL)
    return r.json()

def recuperer_saints_du_jour_discord(date_jour: date) -> list[dict]:
    reponse = requests.get(
        DISCORD_SAINTS_API_URL,
        params={"jour": date_jour.day, "mois": date_jour.month},
        timeout=15,
    )
    reponse.raise_for_status()
    return reponse.json()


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


def envoyer_saint_du_jour_discord(saints_du_jour, date_jour: date):
    date_affichee = format_date(date_jour, format="full", locale="fr_FR").capitalize()
    if not saints_du_jour:
        publier_discord(f"{date_affichee}\nAucun saint trouvé aujourd’hui.")
        return

    for index, saint in enumerate(saints_du_jour):
        entete = f"## {saint['nom']}"
        titre = (saint.get("titre") or "").strip()
        date_biographique = (saint.get("date_naissance") or "").strip()
        if date_biographique.startswith("(") and date_biographique.endswith(")"):
            date_biographique = date_biographique[1:-1].strip()
        if date_biographique.casefold() in {"none", "null", "-"}:
            date_biographique = ""
        date_biographique = re.sub(r"†\s*(?=\d)", "† ", date_biographique)
        sous_titre = " · ".join(filter(None, (titre, date_biographique)))
        if sous_titre:
            entete = f"{entete}\n*{sous_titre}*"
        if index == 0:
            entete = f"{date_affichee}\n{entete}"
        description = (saint.get("description") or "").replace("\r\n", "\n").strip()
        source = (saint.get("source") or "").replace("\r\n", "\n").strip()
        bloc_source = f"**Source**\n{source}" if source else ""
        texte = f"{entete}\n\n{description}"
        messages = decouper_texte_discord(texte)
        if messages is None:
            publier_discord(entete, fichier=(description.encode("utf-8"), "description.txt"))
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
                publier_discord("**Source**", fichier=(source.encode("utf-8"), "source.txt"))

        if chemin_image := saint.get("image_url"):
            url_image = urljoin(DISCORD_SAINTS_API_URL, chemin_image)
            try:
                reponse = requests.get(url_image, timeout=15)
                reponse.raise_for_status()
            except requests.RequestException:
                logger.warning("Impossible de télécharger la photo de %s", saint["nom"])
                continue
            nom_image = unquote(urlsplit(url_image).path.rsplit("/", 1)[-1])
            publier_discord(fichier=(reponse.content, nom_image))

def envoyer_saint_du_jour_telegram(saints_du_jour: list[Saint]):

    base_url_telegram = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/"
    url_message = base_url_telegram + "sendMessage"
    url_photo = base_url_telegram + "sendPhoto"

    for saint in saints_du_jour:

        if saint['image'] is not None:
            payload_photo = {"chat_id": TELEGRAM_CHAT_ID, "photo": saint['image']}
            try:
                reponse_requete_photo = requests.post(url_photo, json=payload_photo)
                reponse_requete_photo.raise_for_status()
            except requests.RequestException as e:
                logger.error("Une erreur est survenue lors de l'envoi de la photo vers Telegram")
                logger.error(e.response.content)  
        
        # Découpage du texte en bloc de 4096 caractères (limite d'envoi de Telegram)
        paragraphes = wrap(saint['description'], 4096)

        # Pour chacun des blocs de 4096 caractères, les envoyer
        for paragraphe in paragraphes:
            payload_text = {"chat_id": TELEGRAM_CHAT_ID, "text": paragraphe}
            try:
                reponse_requete_text = requests.post(url_message, json=payload_text)
                reponse_requete_text.raise_for_status()
            except requests.RequestException as e:
                logger.error("Une erreur est survenue lors de l'envoi du texte vers Telegram")
                logger.error(e.response.content)  

if __name__ == "__main__":
    date_jour = date.today()
    try:
        saints_discord = recuperer_saints_du_jour_discord(date_jour)
        envoyer_saint_du_jour_discord(saints_discord, date_jour)
    finally:
        envoyer_saint_du_jour_telegram(recuperer_saints_du_jour())
