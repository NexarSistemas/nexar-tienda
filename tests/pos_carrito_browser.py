"""Regresión del POS con Playwright y Edge. Ejecutar: python tests/pos_carrito_browser.py."""
import os
from pathlib import Path
from random import Random
from string import ascii_letters
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server


def run_pos():
    import app
    import database as db
    from services import inventory, product_variants

    assert Path(db.DB_PATH).is_relative_to(Path(os.environ["NEXAR_DATA_DIR"]))
    assert db.count_usuarios() == 0
    assert not db.q("SELECT id FROM productos", fetchall=True)
    uid = db.add_usuario("lab", "ventas-local", "admin", "Persona Ficticia",
                         security_question="color", security_answer="azul")
    db.set_config({"activation_initial_completed": "1", "demo_mode": "1"})
    db.q("INSERT INTO caja (usuario_id, fecha_apertura, saldo_inicial, estado) "
         "VALUES (?, datetime('now'), 0, 1)", (uid,), commit=True)

    def product(name, barcode, price):
        return db.add_producto(dict(descripcion=name, codigo_barras=barcode, precio_venta=price,
                                    stock_actual=20, tipo_unidad="unidad"))

    a = product("Taza Aurora", "7790000000011", 100)
    b = product("Taza Bosque", "7790000000028", 250)
    c = product("Remera", "", 300)

    def variant(color, sku, price):
        return product_variants.create_variant(
            c, attributes=[{"attribute_name": "Color", "value_name": color}],
            sku=sku, precio=price, stock_actual=10, stock_minimo=0, stock_maximo=50,
        )

    red = variant("Roja", "REM-ROJA", 300)
    blue = variant("Azul", "REM-AZUL", 350)
    inventory.activate_variant_stock_mode(
        c, [{"variant_id": v, "stock_actual": 10} for v in (red, blue)],
        motivo="Lab POS", usuario="lab", rol="Administrador",
    )

    server = make_server("127.0.0.1", 0, app.app, threaded=True)
    Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel=os.getenv("POS_BROWSER_CHANNEL", "msedge"))
            ctx = browser.new_context()
            ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
            ctx.route("**/bootstrap*/**/*.css*", lambda r: r.fulfill(
                content_type="text/css", body=".d-none { display: none !important }"))
            page = ctx.new_page()
            page.goto(base + "/login")
            page.locator("[name=username]").fill("lab")
            page.locator("[name=password]").fill("ventas-local")
            page.locator("form").filter(has=page.locator("[name=username]")).locator("button[type=submit]").click()
            page.goto(base + "/punto-venta")

            checkout = page.locator("#btnCobrar")
            rows = page.locator("#cartBody .item-row")
            requests = []
            held = []
            hold_additions = False

            def route_add(route):
                payload = route.request.post_data_json
                if payload["producto_id"] < 0:
                    route.continue_()
                    return
                requests.append(payload)
                if hold_additions:
                    held.append(route)
                else:
                    route.continue_()

            page.route("**/api/carrito/agregar", route_add)
            expect(checkout).to_be_enabled()

            def add(term, quantity, *, name=False, tab=page):
                search = tab.locator("#busqueda")
                search.fill(term)
                if name:
                    tab.locator(".search-result").filter(has_text=term).click()
                else:
                    search.press("Enter")
                expect(search).to_have_value("")
                expect(tab.locator("#prodSuggestion")).to_be_visible()
                tab.locator("#cantInput").fill(str(quantity))
                tab.locator("#btn-confirmar-item").click()

            def pending():
                assert len(held) == 1, "Se enviaron altas simultáneas antes de liberar la primera"
                expect(checkout).to_be_disabled()
                assert not page.locator("#form-venta").evaluate(
                    """form => form.dispatchEvent(new Event('submit', {cancelable: true}))""")
                assert db.q("SELECT COUNT(*) AS n FROM ventas", fetchone=True)["n"] == 0

            # La primera solicitud sigue pendiente al confirmar tanto la segunda como
            # otra unidad del primero y dos variantes del mismo producto.
            hold_additions = True
            with page.expect_request(lambda r: r.url.endswith("/api/carrito/agregar") and
                                     r.post_data_json["producto_id"] == a):
                add("Taza Aurora", 1, name=True)
            add("7790000000028", 1)
            add("7790000000011", 2)
            add("REM-ROJA", 2)
            add("REM-AZUL", 1)
            pending()
            hold_additions = False
            held.pop().continue_()
            expect(checkout).to_be_enabled()
            assert [(r["producto_id"], r["variante_id"], r["cantidad"]) for r in requests] == [
                (a, None, 1), (b, None, 1), (a, None, 2), (c, red, 2), (c, blue, 1)]
            expect(rows).to_have_count(4)
            expect(page.locator("#dispSubtotal")).to_have_text("$1.500,00")
            page.reload()
            expect(rows).to_have_count(4)
            expect(page.locator("#dispSubtotal")).to_have_text("$1.500,00")

            # Una eliminación confirmada durante el alta espera y conserva la cantidad acumulada.
            hold_additions = True
            with page.expect_request(lambda r: r.url.endswith("/api/carrito/agregar") and
                                     r.post_data_json["producto_id"] == a):
                add("7790000000011", 1)
            rows.filter(has_text="Taza Bosque").locator(".btn-remove").click()
            pending()
            hold_additions = False
            held.pop().continue_()
            expect(checkout).to_be_enabled()
            expect(rows).to_have_count(3)
            expect(page.locator("#dispSubtotal")).to_have_text("$1.350,00")

            # Error de servidor con otra entrada pendiente. Revisar solo lee el
            # carrito y continúa la cola de entradas que todavía no se enviaron.
            hold_additions = True
            with page.expect_request(lambda r: r.url.endswith("/api/carrito/agregar") and
                                     r.post_data_json["producto_id"] == b):
                add("7790000000028", 1)
            add("REM-ROJA", 1)
            pending()
            hold_additions = False
            held.pop().fulfill(status=500, json={"ok": False, "error": "Fallo simulado"})
            expect(page.locator("#cartError")).to_contain_text("Fallo simulado")
            expect(checkout).to_be_disabled()
            assert requests[-1]["producto_id"] == b
            page.locator("#btnRevisarCarrito").click()
            expect(checkout).to_be_enabled()
            assert requests[-1]["variante_id"] == red
            expect(rows).to_have_count(3)
            expect(page.locator("#dispSubtotal")).to_have_text("$1.650,00")

            # El servidor aceptó el alta y el navegador guardó la cookie,
            # pero la página pierde el resultado. Revisar no duplica el alta.
            page.evaluate("""() => {
              const fetchOriginal = window.fetch;
              window.fetch = async (url, options) => {
                const result = await fetchOriginal(url, options);
                if (url === '/api/carrito/agregar' && JSON.parse(options.body).producto_id > 0) {
                  window.fetch = fetchOriginal;
                  throw new TypeError('Respuesta perdida');
                }
                return result;
              };
            }""")
            add("7790000000028", 1)
            expect(page.locator("#cartError")).to_contain_text("Respuesta perdida")
            expect(checkout).to_be_disabled()
            request_count = len(requests)
            page.locator("#btnRevisarCarrito").click()
            expect(checkout).to_be_enabled()
            assert len(requests) == request_count
            expect(rows).to_have_count(4)

            descuento = page.locator("#dtoAdicionalInput")
            recibido = page.locator("#recibidoInput")
            expect(page.locator("#dispSubtotal")).to_have_text("$1.900,00")

            descuento.fill("1901")
            expect(page.locator("#dispTotal")).to_have_text("—")
            checkout.click()
            expect(page.get_by_text("El descuento supera el subtotal.")).to_be_visible()
            expect(rows).to_have_count(4)
            descuento.fill("1900")
            expect(page.locator("#dispTotal")).to_have_text("$0,00")

            descuento.fill("25")
            expect(page.locator("#dispTotal")).to_have_text("$1.875,00")
            recibido.fill("100")
            checkout.click()
            expect(page.get_by_text("El efectivo recibido es menor que el total.")).to_be_visible()
            expect(rows).to_have_count(4)
            csrf = page.locator("#form-venta [name=csrf_token]").input_value()
            for campos in (
                {"descuento_adicional": "1901", "efectivo_recibido": "0"},
                {"descuento_adicional": "25", "efectivo_recibido": "100", "total": "100"},
            ):
                response = page.request.post(base + "/venta/finalizar", form={
                    "csrf_token": csrf, "medio_pago": "Efectivo",
                    "cart_revision": page.locator("#cartRevision").input_value(), **campos,
                }, max_redirects=0)
                assert response.status == 302
                assert response.headers["location"] == "/punto-venta"
            assert db.q("SELECT * FROM ventas") == []
            assert db.q("SELECT * FROM caja_movimientos") == []

            recibido.fill("1875")
            expect(page.locator("#dispVuelto")).to_have_text("$0,00")
            recibido.fill("1900")
            expect(page.locator("#dispVuelto")).to_have_text("$25,00")
            checkout.click()
            page.wait_for_url("**/ticket/*")
            expect(page.locator("body")).to_contain_text("Taza Aurora")
            expect(page.locator("body")).to_contain_text("Taza Bosque")
            expect(page.locator(".total-final strong")).to_have_text("$ 1.875,00")
            venta = db.q("SELECT * FROM ventas", fetchone=True)
            assert (venta["subtotal"], venta["descuento_adicional"], venta["total"]) == (1900, 25, 1875)
            detail = db.get_venta_detalle(venta["id"])
            assert [(r["producto_id"], r["variante_id"], r["cantidad"], r["subtotal"]) for r in detail] == [
                (a, None, 4, 400), (c, red, 3, 900), (c, blue, 1, 350), (b, None, 1, 250)]
            assert [db.q("SELECT stock_actual FROM stock WHERE producto_id=?", (pid,), fetchone=True)[0]
                    for pid in (a, b)] == [16, 19]
            assert [db.q("SELECT stock_actual FROM stock_variantes WHERE variante_id=?", (vid,), fetchone=True)[0]
                    for vid in (red, blue)] == [7, 9]
            # Cancelar con un alta pendiente espera y vacía el carrito al final.
            page.goto(base + "/punto-venta")
            expect(checkout).to_be_enabled()
            expect(rows).to_have_count(0)
            page.evaluate("window.Swal = {fire: async () => ({isConfirmed: true})}")
            hold_additions = True
            with page.expect_request(lambda r: r.url.endswith("/api/carrito/agregar") and
                                     r.post_data_json["producto_id"] == a):
                add("7790000000011", 1)
            page.locator("#btnCancelarVenta").click()
            expect(checkout).to_be_disabled()
            hold_additions = False
            with page.expect_response(lambda r: r.url.endswith("/api/carrito/vaciar")) as cleared:
                held.pop().continue_()
            assert cleared.value.json()["ok"]
            expect(checkout).to_be_enabled()
            expect(rows).to_have_count(0)
            page.reload()
            expect(checkout).to_be_enabled()
            expect(rows).to_have_count(0)
            def agregar_desde_navegador(tab, producto_id):
                return tab.evaluate("""async (productoId) => {
                    const response = await fetch('/api/carrito/agregar', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json',
                            'X-CSRFToken': document.querySelector('[name=csrf_token]').value},
                        body: JSON.stringify({producto_id: productoId, cantidad: 1,
                            revision: document.querySelector('#cartRevision').value})
                    });
                    if (!response.ok) throw new Error(await response.text());
                    const data = await response.json();
                    document.querySelector('#cartRevision').value = data.revision;
                    return data.carrito.length;
                }""", producto_id)

            rng = Random(202)
            for index in range(120):
                texto = "".join(rng.choices(ascii_letters, k=64))
                pid = product(f"Producto ficticio {index:03} {texto}", f"20201{index:04}", 10 + index)
                assert agregar_desde_navegador(page, pid) == index + 1
            page.reload()
            expect(checkout).to_be_enabled()
            expect(rows).to_have_count(120)
            expect(rows.last).to_contain_text("Producto ficticio 119")
            session_cookie = next(cookie for cookie in ctx.cookies() if cookie["name"] == "session")
            assert len(session_cookie["value"]) < 1024
            page.evaluate("window.Swal = {fire: async () => ({isConfirmed: true})}")
            page.locator("#btnCancelarVenta").click()
            expect(rows).to_have_count(0)

            # B cambia cantidad, agrega, quita y cancela. A pide cobrar en
            # cada estado anterior con efectivo suficiente para ambos totales.
            pid_a = product("Control 1250", "202000001", 1250)
            pid_b = product("Control 980", "202000002", 980)
            agregar_desde_navegador(page, pid_a)
            page.reload()
            expect(page.locator("#dispSubtotal")).to_have_text("$1.250,00")
            other = ctx.new_page()
            other.goto(base + "/punto-venta")
            expect(other.locator("#dispSubtotal")).to_have_text("$1.250,00")

            def estado():
                return (
                    db.q("SELECT COUNT(*) FROM ventas", fetchone=True)[0],
                    db.q("SELECT COUNT(*) FROM caja_movimientos", fetchone=True)[0],
                    [db.q("SELECT stock_actual FROM stock WHERE producto_id=?", (pid,), fetchone=True)[0]
                     for pid in (pid_a, pid_b)],
                )

            def impedir_cobro():
                antes = estado()
                page.locator("#recibidoInput").fill("5000")
                with page.expect_response(lambda response: response.url.endswith("/venta/finalizar")) as cobro:
                    checkout.click()
                assert cobro.value.headers["location"] == "/punto-venta"
                expect(page.get_by_text("El carrito cambió.", exact=False)).to_be_visible()
                assert estado() == antes

            add("202000002", 1, tab=other)
            expect(other.locator("#dispSubtotal")).to_have_text("$2.230,00")
            expect(page.locator("#dispSubtotal")).to_have_text("$1.250,00")
            impedir_cobro()
            expect(page.locator("#dispSubtotal")).to_have_text("$2.230,00")
            add("202000002", 1, tab=other)
            expect(other.locator("#dispSubtotal")).to_have_text("$3.210,00")
            impedir_cobro()
            expect(page.locator("#dispSubtotal")).to_have_text("$3.210,00")
            other.reload()
            expect(other.locator("#dispSubtotal")).to_have_text("$3.210,00")
            other.locator("#cartBody .item-row").filter(has_text="Control 980").locator(".btn-remove").click()
            expect(other.locator("#dispSubtotal")).to_have_text("$1.250,00")
            impedir_cobro()
            expect(page.locator("#dispSubtotal")).to_have_text("$1.250,00")
            other.evaluate("window.Swal = {fire: async () => ({isConfirmed: true})}")
            other.locator("#btnCancelarVenta").click()
            expect(other.locator("#cartBody .item-row")).to_have_count(0)
            impedir_cobro()
            expect(rows).to_have_count(0)
            browser.close()
    finally:
        server.shutdown()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    real_connect = socket.socket.connect

    def local_connect(sock, address):
        if address[0] not in ("127.0.0.1", "::1"):
            raise OSError("Red externa bloqueada para la prueba")
        return real_connect(sock, address)

    browser_env_keys = (
        "SYSTEMROOT", "PATH", "TEMP", "TMP", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "USERPROFILE", "POS_BROWSER_CHANNEL",
    )
    browser_env = {key: os.environ[key] for key in browser_env_keys if key in os.environ}
    with TemporaryDirectory(prefix="nexar-pos-") as tmp, patch.dict(
        os.environ, {
            **browser_env,
            "NEXAR_DATA_DIR": str(Path(tmp) / "data"),
            "LOCALAPPDATA": str(Path(tmp) / "local"),
            "APPDATA": str(Path(tmp) / "roaming"),
            "XDG_DATA_HOME": str(Path(tmp) / "xdg"),
            "NEXAR_SKIP_DOTENV": "1",
            "NEXAR_TEST_DISABLE_LICENSE_AUTO_REFRESH": "1",
            "SECRET_KEY": "solo-pruebas-locales",
        }, clear=True,
    ), patch.object(socket.socket, "connect", local_connect):
        from services import paths
        with patch.object(paths, "_collect_legacy_layouts", return_value=[]):
            run_pos()
    print("Regresión de carrito POS aprobada")
