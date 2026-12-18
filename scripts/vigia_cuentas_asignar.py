#!/usr/bin/env python3
"""Vigía ACIIS por CUENTA CONTRATO -> auto-asigna cuando aparece un trámite.

POR QUÉ EXISTE (20-nov-2026, pedido de Miguel)
──────────────────────────────────────────────
`vigia_ordenes_internas.py` vigila por NUMERO DE ORDEN INTERNA (80122148, etc.).
Pero Miguel a veces da **solo la cuenta de contrato** ("cuenta 201021006568"):
no hay orden que vigilar porque la orden aún no existe — ACIIS no la ha publicado.
Ahí no sirve `asignar_por_zona` (necesita el trámite ya creado) ni el vigía de
órdenes internas (necesita el número de orden).

Este vigía cierra ese hueco: vigila una CUENTA y, en cuanto aparece cualquier
trámite suyo en la BD, lo asigna a la cuadrilla indicada.

Diferencia con los otros vigías
───────────────────────────────
  vigia_cedulas_operativo.py   → vigila CÉDULAS y reporta estado por trámite
  vigia_ordenes_internas.py    → vigila Nº DE ORDEN (asigna y avisa)
  ESTE                         → vigila CUENTA CONTRATO (asigna y avisa)

Reglas
──────
- Silencio mientras la cuenta no tenga trámites → patrón watchdog.
- UN aviso por trámite, sin reavisos (estado en `.vigia_cuentas_estado.json`).
- NO reasigna si el trámite ya está ejecutado/cerrado (`estado_tramite`).
- Si la cuadrilla destino ya lo tiene, no hace nada (evita ruido y trabajo inútil).
- Si la asignación falla, NO marca 'hecho' → reintenta en la próxima corrida.
- Probar sin efectos:
    VIGIA_ESTADO=/tmp/x.json python3 vigia_cuentas_asignar.py --dry-run
"""

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DB = "/data/data/com.termux/files/home/salchipapabot/gestion_medidores.db"
ESTADO = os.environ.get(
    "VIGIA_ESTADO", os.path.expanduser("~/.hermes/scripts/.vigia_cuentas_estado.json")
)

# ── CONFIGURACIÓN: cuenta_contrato -> cuadrilla destino ───────────────────────
# Nombre EXACTO como figura en vigia_autoasignar.CUADRILLA_CEDULA.
CUENTAS = {
    # ── 26-nov-2026 · VACÍO A PROPÓSITO (pedido de Miguel: "quita lo de Tommy
    # para que no exista error").
    #
    # La cuenta `201021006568` se movió al vigía PRINCIPAL
    # (`vigia_cedulas_operativo.CUENTAS_CONTRATO`) con destino ROBERTO BRIONES.
    # Si se dejaba aquí con TOMMY SAMANIEGO, los dos vigías se peleaban:
    #   :05/:35 principal → ROBERTO BRIONES
    #   :15/:45 este      → TOMMY SAMANIEGO  (reasignaba)
    #   ... y así un ping-pong de 2 cambios de cuadrilla por hora en AFlow.
    #
    # ⚠️ NO borrar este vigía ni su cron (`c3ada69db6fb`) sin pedido explícito:
    # con el dict vacío corre y sale en silencio (exit 0) — queda como hueco
    # listo para la próxima cuenta que Miguel quiera vigilar por separado.
    #
    # Para reactivarlo: agregar una entrada y resetear su estado en
    # `.vigia_cuentas_estado.json` (dejar `{}` para que barra desde cero).

    # ── 07-dic-2026 · pedido de Miguel: cuenta 200047539024 → CARLOS PEREZ.
    # OJO: al activarla ya tenía 1 trámite (344637015 / sol. 59492699,
    # DIVINO NIÑO) EJECUTADO el 15-oct-2026 por el propio CARLOS PEREZ.
    # Queda precargado en el estado como "ya asignado" para que no avise
    # por ese trámite viejo; vigila solo los nuevos.
    "200047539024": "CARLOS PEREZ",

    # ── 07-dic-2026 · pedido de Miguel: cuenta 201021194976 → CARLOS PEREZ.
    # Al activarla ya tenía 1 trámite (346681812 / sol. 59540598, DIVINO NIÑO,
    # INSPECCIONES) EJECUTADO el 24-nov-2026 por JULIO CUZCO — no se reasigna.
    # Precargado en el estado como "ya resuelto"; vigila solo los nuevos.
    "201021194976": "CARLOS PEREZ",

    # ── 15-dic-2026 · pedido de Miguel: cuenta 201021302066 → EDINSON QUIÑONEZ.
    # Al activarla ya tenía 1 trámite (347814586 / sol. 59568485, DURÁN (ELOY
    # ALFARO), Factibilidad de servicio) EJECUTADO el 14-dic-2026 por EDINSON
    # QUIÑONEZ (estado "Aprobada"). Se precarga en el estado como "ya ejecutado"
    # para que NO se reasigne ni avise por ese trámite viejo; vigila solo los
    # nuevos (p.ej. la instalación que CNEL aún no ha creado).
    "201021302066": "EDINSON QUIÑONEZ",

    # ── 15-dic-2026 · pedido de Miguel: cuenta 201021343433 → DARWIN INDACOCHEA.
    # Al activarla ya tenía 1 trámite (347474121 / sol. 59559333, Factibilidad
    # de servicio) EJECUTADO el 09-dic-2026 15:41 por DARWIN INDACOCHEA
    # (estado "Aprobada"). Se precarga en el estado como "ya ejecutado" para que
    # NO se reasigne ni avise por ese trámite viejo; vigila solo los nuevos.
    "201021343433": "DARWIN INDACOCHEA",

    # ── 17-dic-2026 · pedido de Miguel (Telegram): 4 cuentas → EDINSON QUIÑONEZ.
    # Al activarlas NO tienen ningún trámite en la BD (ni gestion ni recorrido),
    # así que no hay nada que precargar: el vigía barrerá desde cero y avisará
    # cuando aparezca el primer trámite de cada cuenta.
    "201021461003": "EDINSON QUIÑONEZ",
    "201021459676": "EDINSON QUIÑONEZ",
    "201021459627": "EDINSON QUIÑONEZ",
    "201021460245": "EDINSON QUIÑONEZ",

    # ── 17-dic-2026 · pedido de Miguel (Telegram): cuenta 200049289677 → EDINSON QUIÑONEZ.
    # Al activarla ya tenía 1 trámite VIEJO (344597334 / sol. 80083243, DURÁN (ELOY
    # ALFARO), 83 - Cambio de medidor) EJECUTADO 15-oct-2026 por CARLOS PEREZ
    # (estado "8 - Liberados"). Se precarga en el estado como "ya ejecutado" para
    # que NO se reasigne ni avise; vigila solo trámites nuevos.
    "200049289677": "EDINSON QUIÑONEZ",
}


def cargar_estado():
    try:
        with open(ESTADO, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def guardar_estado(d):
    tmp = ESTADO + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, ESTADO)


def tramites_de_cuenta(conn, cuenta):
    """Todos los trámites de la cuenta, de las dos tablas, sin duplicar.

    Devuelve lista de dicts: numero_solicitud, numero_tramite, cuadrilla,
    origen, motivo, parroquia, estado, fecha_ejecucion.
    """
    vistos, salida = set(), []

    consultas = (
        ("recorrido_cuadrillas",
         "SELECT numero_solicitud, numero_tramite, cuadrilla, motivo_solicitud,"
         " parroquia, estado_insp, fecha_ejecucion, fecha_sincronizacion"
         " FROM recorrido_cuadrillas WHERE cuenta_contrato=?"
         " ORDER BY fecha_sincronizacion DESC"),
        ("gestion_tramites",
         "SELECT numero_solicitud, numero_tramite, cuadrilla, tipo_solicitud,"
         " parroquia, estado, fecha_ejecucion, fecha_sincronizacion"
         " FROM gestion_tramites WHERE cuenta_contrato=?"
         " ORDER BY fecha_sincronizacion DESC"),
    )
    for origen, sql in consultas:
        try:
            for r in conn.execute(sql, (cuenta,)):
                sol = str(r[0] or "")
                tram = str(r[1] or "")
                clave = (sol, tram)
                if clave in vistos:
                    continue
                vistos.add(clave)
                salida.append({
                    "origen": origen,
                    "numero_solicitud": sol,
                    "numero_tramite": tram,
                    "cuadrilla": (r[2] or "").strip(),
                    "motivo": r[3],
                    "parroquia": r[4],
                    "estado": r[5],
                    "fecha_ejecucion": (r[6] or "").strip(),
                })
        except Exception:
            continue
    return salida


def main():
    ap = argparse.ArgumentParser(description="Vigía por cuenta contrato → auto-asigna")
    ap.add_argument("--dry-run", action="store_true",
                    help="no asigna en AFlow, solo muestra qué haría")
    args = ap.parse_args()

    if not os.path.exists(DB):
        print(f"⚠️ Vigía cuentas: no encuentro la BD ({DB})")
        return 1

    estado = cargar_estado()

    pendientes = [c for c in CUENTAS if estado.get(c, {}).get("cerrado") != "si"]
    if not pendientes:
        return 0  # nada que vigilar -> silencio

    try:
        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=15)
    except Exception as e:
        print(f"⚠️ Vigía cuentas: no pude abrir la BD ({e})")
        return 1

    avisos, esperando = [], []
    try:
        for cuenta in pendientes:
            destino = CUENTAS[cuenta]
            st = estado.setdefault(cuenta, {})
            tramites = tramites_de_cuenta(conn, cuenta)

            if not tramites:
                # Todavía no baja a la BD → silencio (watchdog).
                continue

            hechos = st.setdefault("tramites", {})
            todo_listo = True

            for t in tramites:
                tram = t["numero_tramite"] or t["numero_solicitud"]
                if not tram:
                    continue
                if hechos.get(tram, {}).get("aviso") == "enviado":
                    continue

                todo_listo = False
                ht = hechos.setdefault(tram, {})
                ht.setdefault("detectado_en",
                              datetime.now().isoformat(timespec="seconds"))
                ht["origen"] = t["origen"]
                ht["cuadrilla_actual"] = t["cuadrilla"]

                # Sin número de trámite no se puede asignar en AFlow.
                if not t["numero_tramite"]:
                    ht["aviso"] = "pendiente"
                    esperando.append(f"{cuenta} ({t['numero_solicitud']}, sin trámite)")
                    continue

                # Ya ejecutado/cerrado → no se reasigna, solo se informa.
                if t["fecha_ejecucion"]:
                    ht["aviso"] = "enviado"
                    ht["resultado"] = "ya ejecutado"
                    avisos.append(
                        f"- **{cuenta}** → solicitud `{t['numero_solicitud']}` · "
                        f"trámite `{t['numero_tramite']}`\n"
                        f"   **ya ejecutado** ({t['fecha_ejecucion']}) por "
                        f"{t['cuadrilla'] or 'sin cuadrilla'} — **no se reasigna**"
                    )
                    continue

                # Ya lo tiene la cuadrilla destino → nada que hacer.
                if t["cuadrilla"].upper() == destino.upper():
                    ht["aviso"] = "enviado"
                    ht["resultado"] = "ya asignado"
                    avisos.append(
                        f"- **{cuenta}** → trámite `{t['numero_tramite']}`\n"
                        f"   ya está en **{destino}** — sin cambios"
                    )
                    continue

                # ── ASIGNACIÓN ────────────────────────────────────────────
                detalle, ok = "", False
                try:
                    import vigia_autoasignar as VA
                    cedula = VA.CUADRILLA_CEDULA.get(destino.upper())
                    if not cedula:
                        ht["resultado"] = "cuadrilla no existe"
                        detalle = f"'{destino}' no está en el directorio de cuadrillas"
                    else:
                        ok, detalle = VA.asignar_en_aflow(
                            t["numero_tramite"], cedula, dry_run=args.dry_run)
                except Exception as e:  # noqa: BLE001
                    detalle = f"error interno: {e}"

                if ok:
                    ht["aviso"] = "enviado"
                    ht["resultado"] = "asignado"
                else:
                    ht["aviso"] = "pendiente"   # reintentar en la próxima corrida
                    ht["resultado"] = "fallo"
                ht["detalle"] = detalle

                linea = (
                    f"- **{cuenta}** → solicitud `{t['numero_solicitud']}` · "
                    f"trámite `{t['numero_tramite']}`\n"
                    f"   parroquia: {t['parroquia'] or '-'} · "
                    f"motivo: {t['motivo'] or '-'}\n"
                    f"   cuadrilla anterior: {t['cuadrilla'] or 'sin asignar'}\n"
                    f"   destino: **{destino}**"
                )
                if ok:
                    linea += ("\n   ✅ **Asignada en AFlow**"
                              + (" (DRY-RUN)" if args.dry_run else f" ({detalle})"))
                else:
                    linea += (f"\n   ⚠️ **No se pudo asignar** ({detalle}) "
                              "— reintento en la próxima corrida")
                avisos.append(linea)

            if todo_listo:
                st["cerrado"] = "si"

    finally:
        conn.close()
        guardar_estado(estado)

    if not avisos:
        return 0  # silencio

    print(f"🏠 **ACIIS — cuenta(s) con trámite nuevo** ({len(avisos)})")
    print("\n".join(avisos))
    if esperando:
        print(f"\n_En BD sin número de trámite aún, reintento en la próxima "
              f"corrida: {', '.join(esperando)}_")
    return 0


if __name__ == "__main__":
    sys.exit(main())
