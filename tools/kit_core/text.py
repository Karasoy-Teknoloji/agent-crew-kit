"""Text helpers that more than one core module needs."""
import unicodedata


def fold(text):
    """Lower case without accents, so a word is found in any case and with or without Turkish letters."""
    text = unicodedata.normalize("NFKD", text.replace("\u0131", "i").replace("\u0130", "i"))
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()
