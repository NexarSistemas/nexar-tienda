import importlib
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class GastosSegurosTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        import database

        self.database = importlib.reload(database)
        self.database.DB_PATH = str(Path(self.temp_dir.name) / "test_tienda.db")
        self.database._db_initialized = False
        self.database.init_db()

    def _abrir_caja(self, fecha="2026-05-19"):
        return self.database.q(
            "INSERT INTO caja (usuario_id, fecha_apertura, saldo_inicial, saldo_final_real, estado) VALUES (?,?,?,?,1)",
            (1, f"{fecha} 09:00:00", 0, 0),
            fetchall=False,
            commit=True,
        )

    def _crear_gasto_efectivo(self, monto=250, fecha="2026-05-19"):
        return int(
            self.database.add_gasto(
                {
                    "fecha": fecha,
                    "tipo": "Gasto",
                    "categoria": "Servicios",
                    "clasificacion": "Operativo",
                    "descripcion": "Pago proveedor",
                    "monto": monto,
                    "medio_pago": "Efectivo",
                    "proveedor": "Proveedor Test",
                    "observaciones": "Caja chica",
                }
            )
        )

    def test_crear_gasto_efectivo_con_caja_abierta_genera_movimiento(self):
        self._abrir_caja()
        gasto_id = self._crear_gasto_efectivo()

        gasto = self.database.get_gasto(gasto_id)
        movimiento = self.database.get_caja_movimiento_activo_por_gasto(gasto_id)

        self.assertEqual(int(gasto["anulado"] or 0), 0)
        self.assertIsNotNone(movimiento)
        self.assertEqual(str(movimiento["tipo"]), "EGRESO")
        self.assertEqual(float(movimiento["monto"] or 0), 250.0)

    def test_bloquea_gasto_efectivo_sin_caja_abierta(self):
        with self.assertRaises(ValueError):
            self._crear_gasto_efectivo()

    def test_anular_gasto_conserva_historial_y_anula_caja(self):
        self._abrir_caja()
        gasto_id = self._crear_gasto_efectivo(monto=180)

        self.database.anular_gasto(gasto_id, motivo="Carga duplicada", usuario="admin")

        gasto = self.database.get_gasto(gasto_id)
        movimiento = self.database.q(
            "SELECT * FROM caja_movimientos WHERE gasto_id=? ORDER BY id DESC LIMIT 1",
            (gasto_id,),
            fetchone=True,
        )

        self.assertEqual(int(gasto["anulado"] or 0), 1)
        self.assertEqual(gasto["motivo_anulacion"], "Carga duplicada")
        self.assertEqual(gasto["anulada_por"], "admin")
        self.assertTrue(str(gasto["anulada_at"] or "").strip())
        self.assertIsNotNone(movimiento)
        self.assertEqual(int(movimiento["anulado"] or 0), 1)

        gastos_categoria = self.database.get_gastos_por_categoria_periodo("2026-05-01", "2026-05-31")
        self.assertEqual(gastos_categoria, [])

        historial = self.database.get_gastos()
        self.assertEqual(len(historial), 1)
        self.assertEqual(int(historial[0]["anulado"] or 0), 1)

    def test_impide_doble_anulacion_y_edicion_destructiva(self):
        self._abrir_caja()
        gasto_id = self._crear_gasto_efectivo(monto=90)

        with self.assertRaises(ValueError):
            self.database.update_gasto(gasto_id, {"descripcion": "Cambio"})

        self.database.anular_gasto(gasto_id, motivo="Error de carga", usuario="admin")

        with self.assertRaises(ValueError):
            self.database.anular_gasto(gasto_id, motivo="Segundo intento", usuario="admin")

    def _estado(self):
        tablas = ("gastos", "proveedores", "caja", "caja_movimientos", "auditoria")
        return [
            [tuple(row) for row in self.database.q(f"SELECT * FROM {tabla} ORDER BY id")]
            for tabla in tablas
        ], self.database.get_gastos_por_categoria_periodo("2026-05-01", "2026-05-31")

    def test_valida_importe_en_alta_y_edicion_sin_escribir(self):
        self._abrir_caja()
        gid = self._crear_gasto_efectivo()
        estado = self._estado()
        for monto in ("0", "-150", "texto", "", "nan", "inf", "-inf", "1e999"):
            with self.subTest(monto=monto):
                datos = {"fecha": "2026-05-19", "monto": monto, "medio_pago": "Efectivo"}
                for guardar in (
                    lambda: self.database.add_gasto(datos, proveedor_nuevo="Proveedor ficticio"),
                    lambda: self.database.update_gasto(gid, datos),
                ):
                    with self.assertRaises(self.database.GastoInvalido) as error:
                        guardar()
                    self.assertEqual(error.exception.campo, "monto")
                self.assertEqual(self._estado(), estado)

    def test_fecha_invalida_o_fuera_de_caja_no_crea_proveedor(self):
        self._abrir_caja()
        estado = self._estado()
        for fecha in ("2026-05-18", "2026-02-30", ""):
            datos = {"fecha": fecha, "monto": 250, "medio_pago": "Efectivo"}
            with self.assertRaises(self.database.GastoInvalido) as error:
                self.database.add_gasto(datos, proveedor_nuevo="Proveedor ficticio")
            self.assertEqual(error.exception.campo, "fecha")
            self.assertEqual(self._estado(), estado)

    def test_transferencia_positiva_crea_proveedor_y_no_mueve_caja(self):
        datos = {"fecha": "2026-05-19", "monto": 250, "medio_pago": "Transferencia"}
        gid = self.database.add_gasto(datos, proveedor_nuevo="Proveedor ficticio")
        self.assertEqual(self.database.get_gasto(gid)["proveedor"], "Proveedor ficticio")
        self.assertIsNone(self.database.get_caja_movimiento_activo_por_gasto(gid))
        self.assertEqual(len(self.database.get_proveedores()), 1)
        self.assertTrue(self.database.get_gastos_por_categoria_periodo("2026-05-01", "2026-05-31"))

    def test_fallo_en_movimiento_revierte_proveedor_gasto_y_reportes(self):
        self._abrir_caja()
        estado = self._estado()
        datos = {"fecha": "2026-05-19", "monto": 250, "medio_pago": "Efectivo"}
        with patch.object(self.database, "crear_movimiento_caja", side_effect=ValueError("Fallo simulado")):
            with self.assertRaisesRegex(ValueError, "Fallo simulado"):
                self.database.add_gasto(datos, proveedor_nuevo="Proveedor ficticio")
        self.assertEqual(self._estado(), estado)

    def test_fallo_en_auditoria_revierte_anulacion_y_movimiento(self):
        self._abrir_caja()
        gid = self._crear_gasto_efectivo()
        estado = self._estado()
        with patch.object(self.database, "registrar_auditoria", side_effect=ValueError("Fallo simulado")):
            with self.assertRaisesRegex(ValueError, "Fallo simulado"):
                self.database.anular_gasto(gid, motivo="Prueba de rollback")
        self.assertEqual(self._estado(), estado)


if __name__ == "__main__":
    unittest.main()
