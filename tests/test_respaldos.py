import os
import sqlite3
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from flask import Flask

import database as db
from routes import main


class RespaldosTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.active = Path(temp.name) / "tienda.db"
        self.backups = Path(temp.name) / "respaldos"
        self.backups.mkdir()
        for target, name, value in (
            (db, "DB_PATH", str(self.active)),
            (db, "_db_initialized", False),
            (main, "BACKUP_DIR", self.backups),
            (main, "datetime", self.fixed_clock()),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        db.init_db()
        db.set_config({"prueba_respaldo": "original"})

        app = Flask(__name__)
        app.config.update(TESTING=True, SECRET_KEY="prueba")
        app.register_blueprint(main.main_bp)
        for endpoint in ("respaldo", "dashboard", "login"):
            app.add_url_rule(f"/{endpoint}", endpoint, lambda: "")
        self.client = app.test_client()
        self.set_role("Administrador")

    @staticmethod
    def fixed_clock():
        class FixedClock(datetime):
            @classmethod
            def now(cls):
                return cls(2026, 12, 16, 12, 0)

        return FixedClock

    def set_role(self, role):
        with self.client.session_transaction() as session:
            session["user"] = {"rol": role}

    def restore(self, source):
        return self.client.post(f"/respaldo/restaurar/{source.name}")

    @staticmethod
    def stored_value(path):
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute(
                "SELECT valor FROM config WHERE clave='prueba_respaldo'"
            ).fetchone()[0]

    def test_configuracion_de_retencion_preserva_intervalo_historico(self):
        db.set_config({"backup_intervalo_h": "7", "backup_keep": "10"})
        response = self.client.post("/respaldo/config", data={"backup_keep": "2"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.get_config()["backup_intervalo_h"], "7")
        self.assertEqual(db.get_config()["backup_keep"], "2")
        for _ in range(3):
            self.assertEqual(self.client.post("/respaldo/ahora").status_code, 302)
        copies = list(self.backups.glob("*.db"))
        self.assertEqual(len(copies), 2)
        for copy in copies:
            with closing(sqlite3.connect(copy)) as conn:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute(
                    "SELECT valor FROM config WHERE clave='backup_intervalo_h'"
                ).fetchone()[0], "7")
        db.set_config({"prueba_respaldo": "modificado"})
        self.assertEqual(self.restore(copies[-1]).status_code, 302)
        self.assertEqual(self.stored_value(self.active), "original")
        self.assertEqual(db.get_config()["backup_intervalo_h"], "7")

    def test_interfaz_muestra_retencion_sin_intervalo(self):
        from jinja2 import Environment, FileSystemLoader, DictLoader, ChoiceLoader, select_autoescape
        template_dir = Path(__file__).resolve().parent.parent / "templates"
        env = Environment(loader=ChoiceLoader([DictLoader({"base.html": "{% block content %}{% endblock %}"}), FileSystemLoader(template_dir)]), autoescape=select_autoescape())
        env.globals["url_for"] = lambda endpoint, **kwargs: "/test"
        env.globals["csrf_token"] = lambda: "test"
        env.globals["modulo_activo"] = lambda *args: False
        env.globals["get_config_valor"] = lambda key, default=None: default
        html = env.get_template("respaldo.html").render(
            keep="2", ultimo="Nunca", archivos=[], actualizaciones=[],
            can_use_updates=False, update_access={"mensaje": ""}, update_info={},
            update_state={}, session={"user": {"rol": "Administrador"}}, config={}, request=None,
        )
        self.assertIn("Retención de copias", html)
        self.assertIn('name="backup_keep"', html)
        self.assertNotIn('name="backup_intervalo_h"', html)
        self.assertNotIn("Programación", html)

    def test_respaldos_simultaneos_del_mismo_minuto(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(lambda _: main._make_backup(), range(2))
        self.assertNotEqual(first, second)
        self.assertEqual(self.stored_value(first), "original")
        self.assertEqual(self.stored_value(second), "original")

    def test_respaldos_sucesivos_del_mismo_minuto(self):
        first = main._make_backup()
        db.set_config({"prueba_respaldo": "modificado"})
        second = main._make_backup()
        self.assertNotEqual(first, second)
        self.assertEqual(self.stored_value(first), "original")
        self.assertEqual(self.stored_value(second), "modificado")

    def test_respaldo_excluye_borradores_pos(self):
        key = main.pos_cart.key_for(1, "prueba")
        with db.write_transaction() as conn:
            main.pos_cart.save(conn, key, [{"producto_id": 1}])
        source = main._make_backup()
        self.assertIsNotNone(db.q("SELECT valor FROM config WHERE clave=?", (key,), fetchone=True))
        self.assertEqual(self.stored_value(source), "original")
        self.assertEqual(self.restore(source).status_code, 302)
        self.assertIsNone(db.q("SELECT valor FROM config WHERE clave=?", (key,), fetchone=True))

    def test_indice_por_venta_en_instalacion_y_actualizacion(self):
        with closing(sqlite3.connect(self.active)) as conn:
            self.assertTrue(db.has_ventas_detalle_venta_id_index(conn))
            conn.execute("DROP INDEX idx_ventas_detalle_venta_id")
            self.assertFalse(db.has_ventas_detalle_venta_id_index(conn))

        for _ in range(2):
            with patch.object(db, "_db_initialized", False):
                db.init_db()
        with closing(sqlite3.connect(self.active)) as conn:
            self.assertEqual(
                [row[1] for row in conn.execute("PRAGMA index_list(ventas_detalle)")],
                ["idx_ventas_detalle_venta_id"],
            )

    def test_reutiliza_indice_completo_equivalente(self):
        with closing(sqlite3.connect(self.active)) as conn:
            conn.execute("DROP INDEX idx_ventas_detalle_venta_id")
            conn.execute("CREATE INDEX idx_legacy ON ventas_detalle(venta_id, producto_id)")
            db.ensure_ventas_detalle_venta_id_index(conn)
            self.assertEqual(
                [row[1] for row in conn.execute("PRAGMA index_list(ventas_detalle)")],
                ["idx_legacy"],
            )

    def test_restauracion_crea_indice_en_base_activa(self):
        source = main._make_backup()
        with closing(sqlite3.connect(source)) as conn:
            conn.execute("DROP INDEX idx_ventas_detalle_venta_id")
        original_bytes = source.read_bytes()
        db.set_config({"prueba_respaldo": "modificado"})

        self.assertEqual(self.restore(source).status_code, 302)
        self.assertEqual(self.stored_value(self.active), "original")
        with closing(sqlite3.connect(self.active)) as conn:
            self.assertTrue(db.has_ventas_detalle_venta_id_index(conn))
        self.assertEqual(source.read_bytes(), original_bytes)

    def test_restauracion_del_mismo_minuto(self):
        source = main._make_backup()
        original_bytes = source.read_bytes()
        db.set_config({"prueba_respaldo": "modificado"})
        self.assertEqual(self.restore(source).status_code, 302)
        self.assertEqual(self.stored_value(self.active), "original")
        self.assertEqual(source.read_bytes(), original_bytes)

    def test_retencion_uno_con_respaldo_legacy(self):
        source = self.backups / "nexar_comercio_2026-12-16_11-59.db"
        obsolete = self.backups / "nexar_comercio_2026-12-16_11-00.db"
        source.write_bytes(self.active.read_bytes())
        obsolete.write_bytes(source.read_bytes())
        os.utime(obsolete, (1, 1))
        os.utime(source, (2, 2))
        db.set_config({"backup_keep": "1", "prueba_respaldo": "modificado"})
        self.assertEqual(self.restore(source).status_code, 302)
        self.assertFalse(obsolete.exists())
        preventive, = set(self.backups.glob("*.db")) - {source}
        self.assertEqual(self.stored_value(preventive), "modificado")
        self.assertEqual(self.stored_value(source), "original")
        self.assertEqual(self.stored_value(self.active), "original")

    def assert_rejected_without_changes(self, source):
        active_before = self.active.read_bytes()
        self.assertEqual(self.restore(source).status_code, 400)
        self.assertEqual(self.active.read_bytes(), active_before)
        self.assertEqual(list(self.backups.glob("*.db")), [source])
        self.assertEqual(self.stored_value(self.active), "original")

    def test_rechaza_sqlite_externa_sin_efectos(self):
        external = self.backups / "ajena.db"
        with closing(sqlite3.connect(external)) as conn:
            conn.execute("CREATE TABLE otra (id INTEGER)")
        self.assert_rejected_without_changes(external)

    def test_rechaza_base_corrupta_con_cabecera_sqlite(self):
        corrupt = self.backups / "corrupta.db"
        corrupt.write_bytes(b"SQLite format 3\x00" + b"\x00" * 2048)
        self.assert_rejected_without_changes(corrupt)

    def test_wal_y_conexion_abierta(self):
        with closing(sqlite3.connect(self.active)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            db.set_config({"prueba_respaldo": "solo-en-wal"})
            source = main._make_backup()
            self.assertEqual(self.stored_value(source), "solo-en-wal")
            db.set_config({"prueba_respaldo": "modificado"})
            conn.execute("BEGIN")
            query = "SELECT valor FROM config WHERE clave='prueba_respaldo'"
            self.assertEqual(conn.execute(query).fetchone()[0], "modificado")
            self.assertEqual(self.restore(source).status_code, 302)
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(conn.execute(query).fetchone()[0], "modificado")
            conn.rollback()
            self.assertEqual(conn.execute(query).fetchone()[0], "solo-en-wal")

    def test_fallo_intermedio_revierte_paginas_y_conserva_preventiva(self):
        source = main._make_backup()
        db.set_config({"prueba_respaldo": "modificado", "backup_keep": "1"})
        obsolete = self.backups / "anterior.db"
        obsolete.write_bytes(source.read_bytes())
        original_bytes = source.read_bytes()
        copy_sqlite = main._copy_sqlite

        def interrupt_restore(origin, target, *, wait=True):
            destination = target.execute("PRAGMA database_list").fetchone()[2]
            if Path(destination) != self.active:
                return copy_sqlite(origin, target, wait=wait)

            def interrupt(status, remaining, total):
                self.assertEqual(status, sqlite3.SQLITE_OK)
                self.assertGreater(remaining, 0)
                self.assertLess(remaining, total)
                raise sqlite3.OperationalError("Fallo simulado tras copiar una página")

            origin.backup(target, pages=1, progress=interrupt)

        with patch.object(main, "_copy_sqlite", side_effect=interrupt_restore):
            with self.assertLogs(main.logger, level="ERROR"):
                self.assertEqual(self.restore(source).location, "/respaldo")
        preventive, = set(self.backups.glob("*.db")) - {source, obsolete}
        self.assertEqual(self.stored_value(preventive), "modificado")
        self.assertEqual(self.stored_value(self.active), "modificado")
        self.assertEqual(source.read_bytes(), original_bytes)
        self.assertTrue(obsolete.exists())
        with self.client.session_transaction() as session:
            self.assertIn(preventive.name, session["_flashes"][-1][1])

    def test_escritura_durante_preventiva_cancela_restauracion(self):
        source = main._make_backup()
        snapshot_backup = main._snapshot_backup

        def concurrent_write(origin, now):
            preventive = snapshot_backup(origin, now)
            db.set_config({"prueba_respaldo": "escritura concurrente"})
            return preventive

        with patch.object(main, "_snapshot_backup", side_effect=concurrent_write):
            with self.assertLogs(main.logger, level="ERROR"):
                self.assertEqual(self.restore(source).location, "/respaldo")
        self.assertEqual(self.stored_value(self.active), "escritura concurrente")

    def test_escritor_activo_en_wal_cancela_restauracion(self):
        source = main._make_backup()
        with closing(sqlite3.connect(self.active)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("UPDATE config SET valor='pendiente' WHERE clave='prueba_respaldo'")
            with self.assertLogs(main.logger, level="ERROR"):
                self.assertEqual(self.restore(source).location, "/respaldo")
            self.assertEqual(self.stored_value(self.active), "original")
            writer.commit()
            self.assertEqual(self.stored_value(self.active), "pendiente")

    def test_permisos_del_flujo_y_de_los_archivos(self):
        source = main._make_backup()
        self.set_role("Vendedor")
        response = self.restore(source)
        self.assertEqual(response.location, "/dashboard")
        self.assertEqual(self.client.post("/respaldo/ahora").location, "/dashboard")
        self.assertEqual(list(self.backups.glob("*.db")), [source])
        self.set_role("Administrador")
        self.assertEqual(self.client.post("/respaldo/ahora").location, "/respaldo")
        self.assertEqual(self.restore(source).location, "/respaldo")
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.active.stat().st_mode), 0o600)
            for path in self.backups.glob("*.db"):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
