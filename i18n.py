"""
Pachul — i18n.py
Sehr einfaches Wörterbuch-basiertes Übersetzungssystem.

Die Texte liegen je Sprache in einer eigenen Datei: lang/<code>.json
(de, fr, it, es, pt_BR). Schlüssel ist der englische Originaltext, deshalb
braucht Englisch keine Datei.

Verwendung:
    from i18n import tr
    label = Gtk.Label(label=tr("Install"))

Fehlt ein Text in der Sprachdatei, erscheint er auf Englisch. Platzhalter
erst nach dem Übersetzen füllen:

    tr("Remove {name}?").format(name=pkg_name)

Neue Sprache: lang/<code>.json anlegen, den Code in SUPPORTED_LANGUAGES
eintragen und in der Sprachauswahl (dialogs.py, show_preferences) ergänzen.

Die Sprache wird über backend.get_setting("language") gespeichert und kann
zur Laufzeit mit set_language() geändert werden; das Hauptfenster baut seine
Oberfläche danach neu auf.
"""

import json
import os
import sys

import backend

LANG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang")
SUPPORTED_LANGUAGES = ("en", "de", "fr", "it", "es", "pt_BR")

_LANG = None  # lazily loaded from settings
_cache = {}


def get_language():
    global _LANG
    if _LANG is None:
        _LANG = backend.get_setting("language") or "en"
    return _LANG


def set_language(lang):
    global _LANG
    _LANG = lang
    backend.save_settings({"language": lang})


def load_table(lang):
    """Übersetzungstabelle einer Sprache (einmal gelesen, dann gemerkt).

    Eine fehlende oder kaputte Datei ergibt eine leere Tabelle: Die
    Oberfläche erscheint dann auf Englisch, statt abzustürzen.
    """
    if lang not in _cache:
        table = {}
        if lang != "en" and lang in SUPPORTED_LANGUAGES:
            path = os.path.join(LANG_DIR, lang + ".json")
            try:
                with open(path, encoding="utf-8") as handle:
                    table = json.load(handle)
                if not isinstance(table, dict):
                    raise ValueError("kein JSON-Objekt")
            except (OSError, ValueError) as error:
                print(f"i18n: {path} nicht lesbar: {error}", file=sys.stderr)
                table = {}
        _cache[lang] = table
    return _cache[lang]


def tr(text):
    """Translate `text` into the active language. English text is the key."""
    return load_table(get_language()).get(text, text)
