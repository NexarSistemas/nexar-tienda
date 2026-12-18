import csv
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class ProductosCsvGeneralTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {
            "SECRET_KEY": "csv-test", "FLASK_ENV": "development",
        }))
        import database

        self.db = database
        self.enterContext(mock.patch.object(database, "DB_PATH", str(Path(temp) / "productos.db")))
        self.enterContext(mock.patch.object(database, "_db_initialized", False))
        from app import create_app

        self.client = create_app().test_client()
        self.db.set_rubro_configurado("tienda")
        self.db.add_usuario("admin", "1234", "Administrador", "Admin",
                            security_question="color", security_answer="azul")
        user_id = self.db.get_usuario_by_username("admin")["id"]
        with self.client.session_transaction() as session:
            session["user"] = {"id": user_id, "username": "admin", "rol": "Administrador"}
            session["_csrf_token"] = "csv-csrf"

    def subir(self, filas, *, generar=False, decision=None, delimitador=",", bom=False):
        contenido = io.StringIO()
        writer = csv.writer(contenido, delimiter=delimitador)
        writer.writerow(("descripcion", "costo", "precio_venta", "stock_actual", "unidad", "codigo_barras"))
        writer.writerows(filas)
        data = {
            "archivo_csv": (io.BytesIO(contenido.getvalue().encode("utf-8-sig" if bom else "utf-8")), "productos.csv"),
            "csrf_token": "csv-csrf",
            "generar_codigo_barras_interno": str(int(generar)),
        }
        if decision:
            data["resolver_coincidencias"] = decision
        return self.client.post("/productos/importar", data=data)

    def productos(self):
        return [tuple(row) for row in self.db.q(
            """SELECT p.descripcion, p.codigo_barras, p.precio_venta, s.stock_actual
               FROM productos p JOIN stock s ON s.producto_id=p.id ORDER BY p.id"""
        )]

    def test_alta_de_productos_distintos_con_el_mismo_nombre_y_reimportacion_con_codigo(self):
        filas = [("Mate", 10, 20, 1, "unidad", "M-01"), ("Mate", 15, 30, 2, "unidad", "M-02")]
        self.assertEqual(self.subir(filas).status_code, 302)
        originales = [("Mate", "M-01", 20, 1), ("Mate", "M-02", 30, 2)]
        self.assertEqual(self.productos(), originales)
        revision = self.subir(filas).get_data(as_text=True)
        self.assertIn("Fila 2", revision)
        self.assertIn("Fila 3", revision)
        self.assertIn("ya existe en el catálogo", revision)
        self.assertEqual(self.subir(filas, decision="omitir").status_code, 302)
        self.assertEqual(self.productos(), originales)

    def test_reimportacion_sin_codigo_y_con_generacion_automatica(self):
        for nombre, generar, codigo in (("Llavero", False, ""), ("Maceta", True, "NXR00000001")):
            with self.subTest(generar=generar):
                filas = [(nombre, 10, 20, 1, "unidad", "")]
                self.assertEqual(self.subir(filas, generar=generar).status_code, 302)
                antes = self.productos()
                self.assertEqual(antes[-1], (nombre, codigo, 20, 1))
                revision = self.subir(filas, generar=generar)
                self.assertEqual(revision.status_code, 200)
                self.assertIn("coincide por nombre con el catálogo", revision.get_data(as_text=True))
                self.assertEqual(self.productos(), antes)
                self.assertEqual(self.subir(filas, generar=generar, decision="omitir").status_code, 302)
                self.assertEqual(self.productos(), antes)

    def test_codigos_repetidos_y_lote_mixto_preservan_el_producto_existente(self):
        self.subir([("Original", 10, 20, 1, "unidad", "EXISTE")])
        filas = [
            ("Renombrado", 90, 100, 80, "unidad", "existe"),
            ("Nueva", 12, 24, 2, "unidad", "NUEVO"),
            ("Repetida", 3, 6, 10, "unidad", "nuevo"),
        ]
        revision = self.subir(filas).get_data(as_text=True)
        self.assertIn("Fila 2", revision)
        self.assertIn("ya existe en el catálogo", revision)
        self.assertIn("Fila 4", revision)
        self.assertIn("se repite en Fila 3", revision)
        self.assertEqual(self.productos(), [("Original", "EXISTE", 20, 1)])
        self.assertEqual(self.subir(filas, decision="omitir").status_code, 302)
        self.assertEqual(self.productos(), [("Original", "EXISTE", 20, 1), ("Nueva", "NUEVO", 24, 2)])

    def test_coincidencia_sin_codigo_dentro_del_csv_requiere_decision(self):
        filas = [("Taza", 5, 10, 2, "unidad", ""), (" taza ", 8, 16, 3, "unidad", "")]
        revision = self.subir(filas, generar=True, decision="crear_posibles").get_data(as_text=True)
        self.assertIn("Fila 3", revision)
        self.assertIn("coincide por nombre con Fila 2", revision)
        self.assertEqual(self.productos(), [])
        self.assertEqual(self.subir(filas, generar=True, decision="crear_posibles").status_code, 302)
        self.assertEqual(self.productos(), [("Taza", "NXR00000001", 10, 2), ("taza", "NXR00000002", 16, 3)])
        self.assertEqual(self.subir(filas, generar=True).status_code, 200)
        self.assertEqual(len(self.productos()), 2)

    def test_confirmacion_invalida_si_el_catalogo_cambio_desde_la_revision(self):
        filas = [("Té", 5, 10, 1, "unidad", ""), ("Otro", 5, 10, 1, "unidad", "")]
        self.db.add_producto({"descripcion": "Té"})
        self.assertEqual(self.subir(filas).status_code, 200)
        self.db.add_producto({"descripcion": "Otro"})
        revision = self.subir(filas, decision="crear_posibles")
        self.assertEqual(revision.status_code, 200)
        self.assertIn("0 filas nuevas y 2 con coincidencias", revision.get_data(as_text=True))
        self.assertEqual(len(self.productos()), 2)

    def test_generacion_respeta_codigos_explicitos_pendientes(self):
        filas = [("Automático", 5, 10, 2, "unidad", ""),
                 ("Manual", 8, 16, 3, "unidad", "NXR00000001")]
        self.assertEqual(self.subir(filas, generar=True).status_code, 302)
        self.assertEqual(self.productos(), [("Automático", "NXR00000002", 10, 2),
                                             ("Manual", "NXR00000001", 16, 3)])

    def test_error_en_fila_posterior_no_guarda_y_detalla_los_motivos(self):
        filas = [
            ("Válido", 5, 10, 2, "unidad", ""),
            ("", "", "", "", "", ""),
            ("Fraccionario", 8, 16, "1,5", "unidad", ""),
            ("Negativo", 8, 16, -1, "kg", ""),
            ("No finito", 8, 16, "nan", "kg", ""),
        ]
        response = self.subir(filas)
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertRegex(body, r"Fila 4: .*decimales")
        self.assertIn("Fila 5: stock_actual no puede ser negativo.", body)
        self.assertIn("Fila 6: stock_actual debe ser finito.", body)
        self.assertEqual(self.productos(), [])

    def test_delimitadores_bom_comillas_y_duplicados(self):
        for delimitador in (",", ";"):
            for bom in (False, True):
                with self.subTest(delimitador=delimitador, bom=bom):
                    nombre = f'Café "especial", té; {ord(delimitador)} {bom}'
                    filas = [(nombre, "12,5", 20, 1, "unidad", "")]
                    self.assertEqual(self.subir(filas, delimitador=delimitador, bom=bom).status_code, 302)
                    self.assertEqual(self.productos()[-1], (nombre, "", 20, 1))
                    antes = self.productos()
                    revision = self.subir(filas, delimitador=delimitador, bom=bom)
                    self.assertIn("coincide por nombre con el catálogo", revision.get_data(as_text=True))
                    self.assertEqual(self.productos(), antes)
                    self.assertEqual(self.subir(filas, delimitador=delimitador, bom=bom, decision="omitir").status_code, 302)
                    self.assertEqual(self.productos(), antes)

    def test_persiste_importes_inequivocos_y_stock_fraccionario_con_ambos_delimitadores(self):
        importes = [
            ("1,2340", "20.15", 1.234, 20.15),
            ("0,126875", "1234,56", 0.126875, 1234.56),
            ("1234.567", "+0", 1234.567, 0),
            ("0.123", "-0", 0.123, 0),
            (".123", "20,", 0.123, 20),
        ]
        for delimitador in (",", ";"):
            with self.subTest(delimitador=delimitador):
                filas = [(f"Producto {i}", costo, precio, "1,25", "kg", f"{ord(delimitador)}-{i}")
                         for i, (costo, precio, _, _) in enumerate(importes)]
                self.assertEqual(self.subir(filas, delimitador=delimitador).status_code, 302)
                guardados = self.db.q(
                    """SELECT p.costo, p.precio_venta, s.stock_actual
                       FROM productos p JOIN stock s ON s.producto_id=p.id ORDER BY p.id DESC LIMIT ?""",
                    (len(importes),),
                )
                self.assertEqual([tuple(row) for row in reversed(guardados)],
                                 [(costo, precio, 1.25) for _, _, costo, precio in importes])

    def test_rechaza_importes_invalidos_y_no_persiste_el_lote_con_ambos_delimitadores(self):
        self.assertEqual(self.subir([("Original", 5, 10, 4, "unidad", "EXISTE")]).status_code, 302)
        antes = self.productos()
        config = self.db.get_config()
        invalidos = ("1.234", "1,234", "+123,456", "1.234,56", "1,234.56", "1.234.567",
                     "1 234", "1_234", "1e2", "no-numérico", "NaN", "Infinity", ".", "", "-0,01", "9" * 309)
        casos = ([(valor, 10, "costo", "12,345678") for valor in (*invalidos, "0.1234567")]
                 + [(5, valor, "precio_venta", "1234,56") for valor in (*invalidos, "0,120")])
        for delimitador in (",", ";"):
            with self.subTest(delimitador=delimitador):
                filas = [("Válido", "1,2340", "12.50", 2, "unidad", "")]
                filas.extend((f"Inválido {i}", costo, precio, 1, "unidad", "")
                             for i, (costo, precio, _, _) in enumerate(casos))
                respuesta = self.subir(filas, generar=True, delimitador=delimitador, bom=True)
                self.assertEqual(respuesta.status_code, 200)
                body = respuesta.get_data(as_text=True)
                for fila, (_, _, campo, ejemplo) in enumerate(casos, start=3):
                    self.assertRegex(body, rf"Fila {fila}: {campo} [^<]+Ejemplo válido: {ejemplo}\.")
                self.assertEqual(self.productos(), antes)
                self.assertEqual(self.db.q("SELECT COUNT(*) FROM productos", fetchone=True)[0], 1)
                self.assertEqual(self.db.q("SELECT COUNT(*) FROM stock", fetchone=True)[0], 1)
                for clave in ("siguiente_codigo", "siguiente_codigo_barras_interno"):
                    self.assertEqual(self.db.get_config().get(clave), config.get(clave))

    def test_stock_cero_y_fraccionario_segun_unidad(self):
        filas = [("Agotado", 5, 10, 0, "unidad", ""), ("Café", 8, 16, "250,5", "gramo", "")]
        self.assertEqual(self.subir(filas).status_code, 302)
        self.assertEqual(self.productos(), [("Agotado", "", 10, 0), ("Café", "", 16, 0.251)])

    def test_fallo_en_stock_revierte_productos_stock_y_ambos_contadores(self):
        self.db.add_producto({"descripcion": "Existente", "stock_actual": 4})
        antes = self.productos()
        config = self.db.get_config()
        self.db.q(
            """CREATE TRIGGER error_stock_prueba BEFORE INSERT ON stock
               WHEN (SELECT descripcion FROM productos WHERE id=NEW.producto_id)='Falla'
               BEGIN SELECT RAISE(ABORT, 'fallo simulado'); END""",
            commit=True,
        )
        filas = [("Primera", 5, 10, 2, "unidad", ""), ("Falla", 8, 16, 3, "unidad", "")]
        response = self.subir(filas, generar=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Fila 3: SQLite no pudo guardar el producto.", response.get_data(as_text=True))
        self.assertEqual(self.productos(), antes)
        self.assertEqual(self.db.q("SELECT COUNT(*) FROM productos", fetchone=True)[0], 1)
        self.assertEqual(self.db.q("SELECT COUNT(*) FROM stock", fetchone=True)[0], 1)
        for clave in ("siguiente_codigo", "siguiente_codigo_barras_interno"):
            self.assertEqual(self.db.get_config().get(clave), config.get(clave))
