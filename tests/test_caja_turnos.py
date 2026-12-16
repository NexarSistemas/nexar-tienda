import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import database as db
from routes import main


class CajaTurnosTests(unittest.TestCase):
    def setUp(self):
        temp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(db, "DB_PATH", str(Path(temp_dir) / "caja.db")))
        self.enterContext(patch.object(db, "_db_initialized", False))
        db.init_db()

    def abrir(self, momento, saldo=0):
        return db.q(
            "INSERT INTO caja (fecha_apertura, saldo_inicial, estado) VALUES (?, ?, 1)",
            (momento, saldo), commit=True,
        )

    def cerrar(self, caja_id, momento, saldo):
        db.q(
            "UPDATE caja SET fecha_cierre=?, saldo_final_real=?, estado=0 WHERE id=?",
            (momento, saldo, caja_id), commit=True,
        )

    def vender(self, momento, total, medio="Efectivo", **kwargs):
        with patch.object(db, "datetime") as reloj:
            reloj.now.return_value = datetime.fromisoformat(momento)
            return db.crear_venta([{"subtotal": total}], "Mostrador", medio, 0, "test", **kwargs)

    def resumen(self, caja_id):
        caja = db.q("SELECT * FROM caja WHERE id=?", (caja_id,), fetchone=True)
        return main._caja_resumen(caja)

    def test_dos_turnos_del_mismo_dia(self):
        primero = self.abrir("2026-12-16 08:00:00")
        self.vender("2026-12-16 09:00:00", 1250)
        self.cerrar(primero, "2026-12-16 12:00:00", 1250)
        segundo = self.abrir("2026-12-16 13:00:00", 300)
        with self.subTest("apertura del segundo turno"):
            self.assertEqual(self.resumen(segundo)["total"], 300)
        self.vender("2026-12-16 14:00:00", 980)
        with self.subTest("arqueo histórico del primer turno"):
            self.assertEqual(self.resumen(primero)["ventas"], 1250)
        with self.subTest("arqueo del segundo turno"):
            self.assertEqual(self.resumen(segundo)["total"], 1280)

    def test_anulacion_durante_el_turno_y_despues_del_cierre(self):
        primero = self.abrir("2026-12-16 08:00:00")
        venta_cerrada = self.vender("2026-12-16 09:00:00", 200)
        self.cerrar(primero, "2026-12-16 12:00:00", 200)
        segundo = self.abrir("2026-12-16 13:00:00", 50)
        venta_activa = self.vender("2026-12-16 14:00:00", 100)

        db.anular_venta(venta_activa, motivo="Venta duplicada", usuario="test")
        self.assertEqual(self.resumen(segundo)["total"], 50)
        db.anular_venta(venta_cerrada, motivo="Corrección posterior", usuario="test")
        self.assertEqual(self.resumen(primero)["total"], 200)
        self.assertEqual(self.resumen(segundo)["total"], 50)
        ventas = db.q("SELECT anulada FROM ventas ORDER BY id")
        self.assertEqual([venta["anulada"] for venta in ventas], [1, 1])

    def test_turno_atraviesa_medianoche_y_siguiente_turno_empieza_en_cero(self):
        noche = self.abrir("2026-12-16 22:00:00")
        self.vender("2026-12-16 23:59:59", 100)
        self.vender("2026-12-17 00:00:00", 200)
        self.cerrar(noche, "2026-12-17 01:00:00", 300)
        dia = self.abrir("2026-12-17 09:00:00")
        with self.subTest("turno nocturno"):
            self.assertEqual(self.resumen(noche)["ventas"], 300)
        with self.subTest("apertura del día siguiente"):
            self.assertEqual(self.resumen(dia)["ventas"], 0)
        self.vender("2026-12-17 10:00:00", 400)
        self.assertEqual(self.resumen(dia)["ventas"], 400)

    def test_venta_historica_sin_vinculo_permanece_en_historial(self):
        caja = self.abrir("2026-12-16 08:00:00", 300)
        venta = db.q(
            "INSERT INTO ventas (fecha, hora, medio_pago, total) VALUES (?, ?, 'Efectivo', 1250)",
            ("2026-12-16", "09:00:00"), commit=True,
        )
        self.assertEqual(self.resumen(caja)["total"], 300)
        self.cerrar(caja, "2026-12-16 12:00:00", 1550)
        self.assertEqual(self.resumen(caja)["ventas"], 0)
        self.assertEqual(db.q("SELECT * FROM caja_movimientos"), [])
        self.assertIn(venta, [fila["id"] for fila in db.get_ventas_historial()])

    def test_solo_efectivo_suma_al_arqueo(self):
        caja = self.abrir("2026-12-16 08:00:00", 20)
        medios = ("Efectivo", "Débito", "Crédito", "Transferencia", "QR", "Cuenta Corriente")
        cliente = db.add_cliente({"nombre": "Cliente ficticio"})
        ventas = [self.vender("2026-12-16 09:00:00", 100, medio, cliente_id=cliente) for medio in medios]
        db.registrar_movimiento_caja_abierta("INGRESO", 30, "Aporte")
        db.registrar_movimiento_caja_abierta("EGRESO", 10, "Retiro")

        self.assertEqual(self.resumen(caja), {"ventas": 100, "ingresos": 30, "egresos": 10, "total": 140})
        movimientos = db.q(
            "SELECT caja_id, motivo, monto FROM caja_movimientos WHERE tipo=? ORDER BY id",
            (db.MOVIMIENTO_VENTA_POS,),
        )
        self.assertEqual(
            [tuple(fila) for fila in movimientos],
            [(caja, f"Venta #{venta}", 100 if medio == "Efectivo" else 0) for venta, medio in zip(ventas, medios)],
        )

    def test_cobro_rechaza_un_turno_que_cerro_antes_de_guardar(self):
        primero = self.abrir("2026-12-16 08:00:00")
        self.cerrar(primero, "2026-12-16 12:00:00", 0)
        self.abrir("2026-12-16 12:00:00")
        with self.assertRaisesRegex(ValueError, "La caja del turno cambió"):
            self.vender("2026-12-16 12:00:01", 100, caja_id=primero)
        self.assertEqual(db.q("SELECT * FROM ventas"), [])
        self.assertEqual(db.q("SELECT * FROM caja_movimientos"), [])

    def test_movimiento_de_venta_no_se_crea_ni_anula_manualmente(self):
        self.abrir("2026-12-16 08:00:00")
        self.vender("2026-12-16 09:00:00", 100)
        movimiento = db.q("SELECT * FROM caja_movimientos", fetchone=True)
        with self.assertRaises(ValueError):
            db.registrar_movimiento_caja_abierta(db.MOVIMIENTO_VENTA_POS, 100, "Venta inexistente")
        with self.assertRaises(ValueError):
            db.anular_caja_movimiento(movimiento["id"], "Error", usuario="test")
        self.assertEqual(db.get_caja_movimiento(movimiento["id"])["anulado"], 0)
