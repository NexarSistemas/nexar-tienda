import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from pathlib import Path
from unittest.mock import patch

from flask import Flask

import database as db
from routes import main


class PosCobrosTests(unittest.TestCase):
    def setUp(self):
        temp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(db, "DB_PATH", str(Path(temp_dir) / "pos.db")))
        self.enterContext(patch.object(db, "_db_initialized", False))
        db.init_db()
        self.caja = db.q(
            "INSERT INTO caja (fecha_apertura, saldo_inicial, estado) VALUES (datetime('now'), 0, 1)",
            commit=True,
        )

        app = Flask(__name__)
        app.config.update(TESTING=True, SECRET_KEY="solo-pruebas-pos")
        app.register_blueprint(main.main_bp)
        for path, view in (("/punto-venta", main.punto_venta), ("/ticket/<int:vid>", main.ticket)):
            app.add_url_rule(path, view.__name__, view)
        self.app = app
        self.client = self.nueva_sesion()

    def nueva_sesion(self, user_id=1):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": user_id, "username": "caja-lab", "rol": "admin"}
            session["pos_cart_id"] = uuid4().hex
        return client

    def carrito(self, client=None):
        return (client or self.client).post("/api/carrito/agregar", json={"producto_id": -1}).json

    def agregar(self, precio):
        producto = db.add_producto({
            "descripcion": f"Producto ficticio {precio}", "precio_venta": precio,
            "stock_actual": 5, "tipo_unidad": "unidad",
        })
        response = self.client.post("/api/carrito/agregar", json={
            "producto_id": producto, "cantidad": 1, "revision": self.carrito()["revision"],
        })
        self.assertTrue(response.json["ok"], response.json)
        return producto

    def cobrar(self, **campos):
        campos.setdefault("cart_revision", self.carrito()["revision"])
        return self.client.post("/venta/finalizar", data=campos)

    def estado(self, producto):
        ventas = [fila["total"] for fila in db.q("SELECT total FROM ventas ORDER BY id")]
        caja = [fila["monto"] for fila in db.q("SELECT monto FROM caja_movimientos ORDER BY id")]
        stock = db.q("SELECT stock_actual FROM stock WHERE producto_id=?", (producto,), fetchone=True)[0]
        movimientos_stock = db.q("SELECT COUNT(*) FROM stock_movimientos", fetchone=True)[0]
        detalles = db.q("SELECT COUNT(*) FROM ventas_detalle", fetchone=True)[0]
        return ventas, caja, stock, movimientos_stock, detalles

    def verificar_rechazo(self, producto, mensaje, **campos):
        antes = self.estado(producto)
        ticket = db.get_config_valor("siguiente_ticket")
        response = self.cobrar(**campos)
        despues = self.estado(producto)
        self.assertEqual(response.location, "/punto-venta", despues)
        self.assertEqual(despues, antes)
        self.assertEqual(db.get_config_valor("siguiente_ticket"), ticket)
        self.assertEqual([item["producto_id"] for item in self.carrito()["carrito"]], [producto])
        with self.client.session_transaction() as session:
            self.assertNotIn("cart", session)
            self.assertIn(("warning", mensaje), session["_flashes"])

    def test_rechaza_descuento_superior_al_subtotal(self):
        producto = self.agregar(1250)
        self.verificar_rechazo(producto, "El descuento supera el subtotal.", descuento_adicional="1300", efectivo_recibido="0")

    def test_rechaza_efectivo_declarado_insuficiente(self):
        producto = self.agregar(980)
        self.verificar_rechazo(producto, "El efectivo recibido es menor que el total.", efectivo_recibido="100")

    def test_descuento_igual_al_subtotal_permite_total_cero(self):
        producto = self.agregar(1250)
        respuesta = self.cobrar(descuento_adicional="1250", efectivo_recibido="0")
        self.assertTrue(respuesta.location.startswith("/ticket/"))
        self.assertEqual(self.estado(producto)[:3], ([0], [0], 4))

    def test_rechaza_importes_invalidos_en_descuento_y_efectivo(self):
        producto = self.agregar(980)
        for importe in ("-1", "abc", "NaN", "Infinity", "1e999", "1000.001", "1_000"):
            for campo, etiqueta in (("descuento_adicional", "El descuento"), ("efectivo_recibido", "El efectivo recibido")):
                with self.subTest(campo=campo, importe=importe):
                    datos = {"descuento_adicional": "0", "efectivo_recibido": "1000", campo: importe}
                    self.verificar_rechazo(producto, f"{etiqueta} debe ser un importe válido de hasta dos decimales.", **datos)

    def test_post_sin_efectivo_recibido_tampoco_puede_cobrar_total_positivo(self):
        producto = self.agregar(980)
        self.verificar_rechazo(producto, "El efectivo recibido es menor que el total.")

    def test_efectivo_exacto_con_decimales_y_con_vuelto(self):
        producto = self.agregar(0.1)
        self.agregar(0.7)
        exacto = self.cobrar(descuento_adicional="0.01", efectivo_recibido="0.79")
        self.agregar(980)
        con_vuelto = self.cobrar(efectivo_recibido="1000")
        for respuesta in (exacto, con_vuelto):
            self.assertTrue(respuesta.location.startswith("/ticket/"))
        self.assertEqual(self.estado(producto)[:3], ([0.79, 980], [0.79, 980], 4))
        self.assertEqual(
            [tuple(fila) for fila in db.q("SELECT caja_id, motivo FROM caja_movimientos ORDER BY id")],
            [(self.caja, "Venta #1"), (self.caja, "Venta #2")],
        )

    def test_medios_no_efectivos_conservan_su_turno_sin_ingreso_de_efectivo(self):
        cliente = db.add_cliente({"nombre": "Cliente ficticio"})
        for medio in ("Débito", "Crédito", "Transferencia", "QR", "Cuenta Corriente"):
            with self.subTest(medio=medio):
                self.agregar(1250)
                respuesta = self.cobrar(medio_pago=medio, cliente_id=cliente, descuento_adicional="100")
                self.assertTrue(respuesta.location.startswith("/ticket/"))
        self.assertEqual(len(db.q("SELECT * FROM ventas WHERE total=1150")), 5)
        self.assertEqual(
            [tuple(fila) for fila in db.q("SELECT caja_id, monto FROM caja_movimientos ORDER BY id")],
            [(self.caja, 0)] * 5,
        )

    def test_importes_invalidos_desde_la_capa_de_persistencia(self):
        for subtotal in (-1, float("nan"), float("inf")):
            with self.subTest(subtotal=subtotal):
                with self.assertRaisesRegex(ValueError, "El subtotal debe ser un importe válido"):
                    db.crear_venta([{"subtotal": subtotal}], "Mostrador", "Transferencia", 0, "lab")
        self.assertEqual(db.q("SELECT * FROM ventas"), [])
        self.assertEqual(db.q("SELECT * FROM caja_movimientos"), [])

    def test_confirma_en_paralelo_una_sola_venta(self):
        producto = self.agregar(1250)
        revision = self.carrito()["revision"]
        session_cookie = self.client.get_cookie("session").value
        barrera = Barrier(2)

        def confirmar():
            cliente = self.app.test_client()
            cliente.set_cookie("session", session_cookie)
            barrera.wait(timeout=5)
            return cliente.post("/venta/finalizar", data={
                "cart_revision": revision, "efectivo_recibido": "1250",
            }).location

        with ThreadPoolExecutor(max_workers=2) as grupo:
            primera = grupo.submit(confirmar)
            segunda = grupo.submit(confirmar)
            destinos = sorted([primera.result(timeout=10), segunda.result(timeout=10)])

        self.assertEqual(destinos, ["/punto-venta", "/ticket/1"])
        self.assertEqual(self.estado(producto)[:3], ([1250], [1250], 4))
        self.assertEqual(self.carrito()["carrito"], [])

    def test_aisla_sesiones_y_usuarios(self):
        producto = self.agregar(1250)
        revision = self.carrito()["revision"]
        for user_id in (1, 2):
            client = self.nueva_sesion(user_id)
            if user_id == 2:
                with self.client.session_transaction() as original:
                    cart_id = original["pos_cart_id"]
                with client.session_transaction() as other:
                    other["pos_cart_id"] = cart_id
            self.assertEqual(self.carrito(client)["carrito"], [])
            response = client.post("/venta/finalizar", data={
                "cart_revision": revision, "efectivo_recibido": "1250",
            })
            self.assertEqual(response.location, "/punto-venta")

        self.assertEqual(self.estado(producto)[:3], ([], [], 5))
        self.assertEqual(self.carrito()["revision"], revision)
        self.assertFalse(any(key.startswith(db.POS_CART_PREFIX) for key in db.get_config()))

    def test_revision_ausente_o_vieja_no_afecta_venta_stock_ni_caja(self):
        producto = self.agregar(1250)
        revision = self.carrito()["revision"]
        self.agregar(980)
        antes = self.estado(producto)
        ticket = db.get_config_valor("siguiente_ticket")
        for campos in ({}, {"cart_revision": revision}):
            response = self.client.post("/venta/finalizar", data={"efectivo_recibido": "3000", **campos})
            self.assertEqual(response.location, "/punto-venta")
            self.assertEqual(self.estado(producto), antes)
            self.assertEqual(db.get_config_valor("siguiente_ticket"), ticket)
        self.assertEqual(len(self.carrito()["carrito"]), 2)

    def test_si_falla_el_consumo_del_carrito_revierte_la_venta_completa(self):
        producto = self.agregar(1250)
        revision = self.carrito()["revision"]
        antes = self.estado(producto)
        ticket = db.get_config_valor("siguiente_ticket")
        with patch.object(main.pos_cart, "clear", side_effect=ValueError("Fallo de prueba")):
            response = self.cobrar(efectivo_recibido="1250")
        self.assertEqual(response.location, "/punto-venta")
        self.assertEqual(self.estado(producto), antes)
        self.assertEqual(db.get_config_valor("siguiente_ticket"), ticket)
        self.assertEqual(self.carrito()["revision"], revision)
        self.assertEqual(self.cobrar(efectivo_recibido="1250").location, "/ticket/1")
