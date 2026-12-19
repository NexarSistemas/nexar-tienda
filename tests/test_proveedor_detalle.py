import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import session


class ProveedorDetalleTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.env = patch.dict(os.environ, {"SECRET_KEY": "test-secret-key"})
        self.env.start()
        self.addCleanup(self.env.stop)

        import database
        from routes import main as routes_main
        import app as app_module

        self.db = importlib.reload(database)
        self.db.DB_PATH = str(Path(self.temp_dir.name) / "test.db")
        self.db._db_initialized = False
        self.db.init_db()
        self.routes = importlib.reload(routes_main)
        self.routes.db = self.db
        app_module = importlib.reload(app_module)
        app_module.db = self.db
        self.app = app_module.create_app()
        self.pid = self.db.add_proveedor({"nombre": "Proveedor ficticio", "dias_credito": 30})

    def _detalle(self, rol="Administrador"):
        with self.app.test_request_context(f"/proveedores/{self.pid}"):
            session["user"] = {"id": 1, "rol": rol, "username": "prueba", "nombre_completo": "Prueba"}
            return self.routes.proveedor_detalle(self.pid)

    def _factura(self, numero, importe):
        return int(self.db.crear_factura_proveedor(
            self.pid, numero, "2026-01-01", "2099-01-01", importe, "Prueba"
        ))

    def test_sin_facturas(self):
        html = self._detalle()
        self.assertIn("No hay facturas comerciales registradas", html)

    def test_facturas_vigentes_anuladas_y_con_pago(self):
        self._factura("VIGENTE-001", 1000)
        anulada = self._factura("ANULADA-001", 2000)
        self.db.anular_factura_proveedor(anulada, motivo="Error ficticio", usuario="prueba")
        pagada = self._factura("PAGO-001", 1500)
        self.db.registrar_pago_factura_proveedor(pagada, 500)
        html = self._detalle()
        self.assertIn("VIGENTE-001", html)
        self.assertIn("ANULADA-001", html)
        self.assertIn("PAGO-001", html)
        self.assertIn("ANULADA", html)
        self.assertIn('<tr class="table-warning-subtle">', html)
        self.assertEqual(self.db.get_deuda_proveedor_desde_facturas(self.pid), 2000)
        fila_pago = html.split("PAGO-001", 1)[1].split("</tr>", 1)[0]
        self.assertIn("500", fila_pago)
        self.assertIn("1.000", fila_pago)

    def test_vendedor_no_puede_acceder(self):
        self._factura("VIGENTE-001", 1000)
        response = self._detalle("Vendedor")
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(f"/proveedores/{self.pid}", response.location)


if __name__ == "__main__":
    unittest.main()
