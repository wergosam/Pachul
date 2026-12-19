"""Jeder tr()-Text des Backup-Werkzeugs braucht eine DE/FR/IT-Übersetzung."""
import ast
import re
from pathlib import Path

import pytest

import i18n

ROOT = Path(__file__).resolve().parent.parent
FILES = ("rsyncbackup.py", "backupdialog.py")


def _keys():
    keys = set()
    for name in FILES:
        for node in ast.walk(ast.parse((ROOT / name).read_text())):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr"
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                keys.add(node.args[0].value)
    return sorted(keys)


@pytest.mark.parametrize("table", ["STRINGS_DE", "STRINGS_FR", "STRINGS_IT"])
def test_all_backup_strings_are_translated(table):
    tbl = getattr(i18n, table)
    missing = [k for k in _keys() if k not in tbl]
    assert missing == []


def test_translations_keep_placeholders():
    fmt = lambda t: sorted(re.findall(r"\{[a-z]+\}", t))
    for table in (i18n.STRINGS_DE, i18n.STRINGS_FR, i18n.STRINGS_IT):
        for key in _keys():
            assert fmt(table[key]) == fmt(key), key
