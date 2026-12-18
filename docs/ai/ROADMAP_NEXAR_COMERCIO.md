# Roadmap estratégico de Nexar Comercio

Actualizado: 18/12/2026. Base de planificación: v1.37.2, auditoría de vigencia sobre `ae26c69b82e31337a3fdc2daa70ea3b1ec96bcf5`.

## Visión y criterios

Consolidar un sistema modular, fiable y eficiente, desde instalaciones individuales hasta supermercados con varias cajas y sucursales. Priorizar integridad de datos, continuidad operativa, seguridad y facilidad de migración. Crecer paso a paso, según ventas, ingresos recurrentes, demanda comprobada y capacidad de Nexar. No comprometer fechas ni versiones de iniciativas en análisis.

Las issues son la fuente de seguimiento y criterios de aceptación. Este documento no autoriza implementaciones, cambios de licencias ni publicaciones. Cada fase requiere aprobación independiente, MVP acotado, reutilización de código, pruebas y revisión según AGENTS.md.

## Versiones planificadas

| Versión | Alcance | Issues en orden recomendado |
|---|---|---|
| 1.37.2 | Base estable | #236 y #244 cerradas |
| 1.37.3 | Integridad operativa | #205 stock a cero; #208 compras/deuda; #209 cobros/caja; #221 diagnóstico respaldos; #196 diagnóstico precios/checkout |
| 1.37.4 | Confiabilidad y soporte | #213 offline; #212 clientes con deuda; #215 reportes/hora; #214 navegación; #216 DEMO; #218 usuarios; #219 temporadas; #247 soporte/WhatsApp/novedades |
| 1.38.0 | Catálogo Excel | #237 contrato, plantilla y exportación; #238 altas simples con revisión previa |

#196 y #221 requieren diagnóstico antes de asumir defectos. Si se confirma riesgo crítico, adelantar el arreglo sin esperar nuevas funcionalidades. No mezclar correcciones independientes en una sola PR. #239 queda fuera del MVP Excel.

## Desarrollo estratégico posterior (sin versión ni fecha comprometida)

1. **ARCA (#181–185):** prioridad estratégica alta tras consolidar el núcleo. Reutilizar fases existentes; Factura C real en homologación (#182), idempotencia y recuperación (#183), PDF fiscal (#184), producción controlada (#185). No anunciar emisión real mientras solo exista simulación ni habilitar producción sin validación.
2. **Finanzas propias (#248):** cuentas, movimientos, saldos y transferencias comerciales; reutilizar caja y cuentas corrientes. Evolucionar hacia acreditaciones, comisiones, flujo de fondos y conciliación. No depender de Nexar Finanzas ni compartir escritura directa en bases SQLite.
3. **Cobros integrados (#249):** Mercado Pago primero; QR dinámico, confirmación verificable, neto, comisiones, acreditaciones y saldo si la API oficial lo permite. Mostrar vigencia de datos; no confundir estimaciones con saldo real. Fondos directamente a cuenta del comercio, separados de cobros de licencias Nexar. Adaptadores para Naranja X, bancos y QR interoperables solo tras investigación y demanda. Idempotencia, devoluciones, conciliación y recuperación ante cortes.
4. **Fidelización (#250):** contrato común cuando sea compatible para Nexar Fidelización y Fidelización Individual (app con identidad propia del comercio). Acreditación y canje, reversión, aislamiento por comercio/sucursal, fuente única de saldo y sincronización persistente. Programa local sin app externa: idea futura, no alcance aprobado.
5. **Escalabilidad (#251):** multicaja antes de multisucursal; concurrencia, stock consistente, permisos, auditoría, recuperación, rendimiento y operación sin Internet. Investigar arquitectura cliente-servidor cuando corresponda; no compartir SQLite por carpeta de red ni migrar prematuramente.
6. **Migración (#253):** reutilizar Excel/CSV; revisión, mapeo, respaldo, deduplicación, reconciliación y rollback según demanda real.

La investigación de modularidad y licenciamiento (#252) precede a cambios de planes o activación de módulos. El orden estratégico puede ajustarse por dependencias, ventas y compromisos comerciales.

## Política comercial

- Correcciones, seguridad, rendimiento y mejoras básicas del núcleo: sin costo adicional, según plan contratado.
- Finanzas operativas básicas: parte del núcleo según plan; automatización y conciliación avanzada pueden ser módulos opcionales.
- ARCA, cobros integrados, fidelización, multicaja, multisucursal e integraciones externas: módulos opcionales, con costo inicial de implementación y abono mensual adicional.
- No fijar importes, modificar planes existentes ni prometer disponibilidad sin aprobación comercial y validación técnica. Preservar datos y funcionamiento básico ante desactivación de módulos.

## Iniciativas postergadas o congeladas

- #142 catálogo universal: paraguas de evolución local y e-commerce; #239 variantes y edición masiva Excel después del MVP y uso real.
- #174–178 campañas: postergadas hasta demanda; orden técnico #175 → #176 → #178 → #177.
- #152–154 Tiendanube: congelación indefinida hasta decisión expresa. Mantener código y CSV existente, accesos ocultos por defecto; corregir únicamente regresiones del núcleo. No ampliar integración ni gastar recursos en API/sincronización/conflictos.

## Ritmo de inversión

| Situación | Criterio |
|---|---|
| Ventas iniciales | Estabilidad, soporte y comercialización |
| Primeros clientes | Mejoras por necesidades verificadas |
| Ingresos recurrentes sostenidos | MVP de módulos adicionales |
| Demanda empresarial | Inversión en escalabilidad y migración |

## Referencias históricas del roadmap anterior

Los siguientes puntos se conservan para trazabilidad; no constituyen tareas nuevas ni se consideran pendientes sin contrastar con código e issues: edición responsable y soft delete; alta de producto/proveedor desde compra conservando borrador y retorno; filtro por proveedor; aumento masivo por proveedor/categoría; categorías configurables; carga por lotes de productos únicos; plantilla Excel/CSV (ahora #237–238); códigos internos imprimibles; reportes en DEMO; onboarding; imágenes de catálogo; OCR/IA para remitos (no priorizado).

## Seguimiento

Consultar [issues abiertas](https://github.com/NexarSistemas/nexar-tienda/issues) y CHANGELOG.md. Actualizar este roadmap cuando cambie una decisión estratégica o se cierre una versión. No duplicar criterios de aceptación ni reabrir issues resueltas sin evidencia.
