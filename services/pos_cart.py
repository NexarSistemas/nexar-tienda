"""Persistencia local de borradores POS en el almacén clave-valor existente."""

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import database as db


REVIEW_MESSAGE = "El carrito cambió. Revisá los productos y el total antes de volver a cobrar."
_RETENTION = timedelta(days=7)


def key_for(user_id, cart_id):
    return f"{db.POS_CART_PREFIX}{user_id}:{cart_id}"


def _expiry_cutoff():
    return (datetime.now(timezone.utc) - _RETENTION).isoformat(timespec="seconds")


def load(conn, key):
    row = conn.execute("SELECT valor FROM config WHERE clave = ?", (key,)).fetchone()
    if row:
        updated_at, _, payload = row["valor"].partition("\n")
        if updated_at >= _expiry_cutoff():
            items, revision = json.loads(payload)
            return items, revision
    return [], ""


def save(conn, key, items):
    if not items:
        clear(conn, key)
        return ""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    revision = uuid4().hex
    conn.execute(
        "DELETE FROM config WHERE clave GLOB ? AND substr(valor, 1, ?) < ?",
        (db.POS_CART_PREFIX + "*", len(now), _expiry_cutoff()),
    )
    conn.execute(
        "INSERT OR REPLACE INTO config (clave, valor) VALUES (?, ?)",
        (key, now + "\n" + json.dumps([items, revision])),
    )
    return revision


def clear(conn, key):
    conn.execute("DELETE FROM config WHERE clave = ?", (key,))
