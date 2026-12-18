#!/usr/bin/env python3
"""VIGÍA ÚNICO — un solo programa para cédula / cuenta / orden.

Reemplaza a los 4 vigías viejos:
  vigia_cedulas_operativo.py · vigia_cuentas_asignar.py
  vigia_ordenes_aciis.py     · vigia_ordenes_internas.py

Lee las reglas de la BD (`vigia_reglas`) y el estado de `vigia_estado`.

Flujo:
  1. FASE AVISOS   -> busca trámites de cada regla activa. Si hay novedad:
                      guarda estado='avisado' y lo imprime (stdout -> Hermes lo entrega).
  2. FASE ASIGNAR  -> para reglas accion='asignar' (+ reintentos 'pendiente'):
                      llama a vigia_autoasignar.intentar_autoasignar() con la clave
                      "tipo:valor". éxito -> 'asignado'; fallo -> 'pendiente'.
  try/except por regla: si una asignación revienta, los avisos YA salieron.

Silencio total (stdout vacío, exit 0) si no hay novedades.

Uso:
  python3 vigia_unico.py            # corrida real
  python3 vigia_unico.py --dry-run  # no escribe estado ni toca AFlow
"""
import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime

HOME = "/data/data/com.termux/files/home"
DB = f"{HOME}/salchipapabot/gestion_medidores.db"
SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

import vigia_cedulas_operativo as V   # búsqueda + formato de aviso (reutilizado)

now = lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S")

MAX_LOTE = 8            # máximo de asignaciones por corrida (igual que antes)

SEP = "\n\n" + "─" * 34 + "\n\n"
PIE = "\n\n_(Vigía único — cédula / cuenta / orden. Avisa una sola vez por trámite.)_"


# ── BD ────────────────────────────────────────────────────────────────────────

def conectar():
    """Conexión de lectura ESCRITURA (el vigía guarda estados)."""
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def conectar_ro():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def reglas_activas(con):
    return con.execute(
        "SELECT id,tipo,valor,accion,destino,nota FROM vigia_reglas"
        " WHERE activo=1 ORDER BY id").fetchall()


def estado_de(con, regla_id):
    """dict tramite_id -> 'avisado'|'asignado'|'pendiente'|'error'."""
    return {r["tramite_id"]: r["estado"] for r in con.execute(
        "SELECT tramite_id,estado FROM vigia_estado WHERE regla_id=?", (regla_id,))}


def guardar_estado(con, regla_id, tram, estado, error=None, dry=False):
    """INSERT/UPDATE del estado. Reintenta si la BD está ocupada (ACIIS escribe)."""
    if dry:
        return
    sql = (
        "INSERT INTO vigia_estado (regla_id,tramite_id,estado,intentos,ultimo_error,fecha)"
        " VALUES (?,?,?,1,?,?)"
        " ON CONFLICT(regla_id,tramite_id) DO UPDATE SET"
        "   estado=excluded.estado,"
        "   intentos=vigia_estado.intentos+1,"
        "   ultimo_error=excluded.ultimo_error,"
        "   fecha=excluded.fecha")
    for intento in range(6):
        try:
            con.execute(sql, (regla_id, str(tram), estado, error, now()))
            return
        except sqlite3.OperationalError as e:
            if "locked" in str(e) or "busy" in str(e):
                time.sleep(5 + intento * 5)
                continue
            raise
    print(f"⚠️ no pude guardar estado {regla_id}/{tram} (BD ocupada)", file=sys.stderr)


# ── BÚSQUEDA por tipo de llave ────────────────────────────────────────────────

def buscar_por(con, tipo, valor):
    """Devuelve (asign, ejecut) con las columnas que espera V.novedades()."""
    if tipo == "cedula":
        return V.buscar(con, valor)
    if tipo == "cuenta":
        return V.buscar_cuenta(con, valor)
    if tipo == "orden":
        return _buscar_orden(con, valor)
    return ([], [])


def _buscar_orden(con, orden):
    """ORDER INTERNA: numero_solicitud=orden. Aciis: numero_solicitud o orden_sap.

    Usa las MISMAS columnas que V.COLS_RC / V.COLS_GT para poder reusar
    V.novedades() y los bloques de formato.
    """
    sqls = (
        ("recorrido_cuadrillas", V.COLS_RC,
         " WHERE numero_solicitud=? ORDER BY fecha_ejecucion"),
        ("gestion_tramites", V.COLS_GT,
         " WHERE numero_solicitud=? ORDER BY fecha_ejecucion"),
    )
    asign, ejecut = [], []
    for tabla, cols, tail in sqls:
        try:
            filas = con.execute(f"SELECT {cols} FROM {tabla}{tail}", (orden,)).fetchall()
        except Exception:
            continue
        if tabla == "recorrido_cuadrillas":
            asign = filas
        else:
            ejecut = filas
    return asign, ejecut


# ── CORRIDA ───────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    dry = args.dry_run

    if not os.path.exists(DB):
        print(f"❌ Vigía único: no existe la BD ({DB})")
        return 1

    try:
        con = conectar_ro() if dry else conectar()
        con.execute("SELECT COUNT(*) FROM vigia_reglas").fetchone()
    except Exception as e:
        print(f"❌ Vigía único: no pude abrir la BD ({e})")
        return 1

    reglas = reglas_activas(con)
    if not reglas:
        return 0                       # silencio

    bloques = []
    vistos_cre, vistos_eje = set(), set()
    nuevos_auto = []                   # [{'numero_tramite','clave'}]
    errores = []
    procesadas = 0                     # reglas que trajeron algo

    for r in reglas:
        rid, tipo, valor, accion, destino = r["id"], r["tipo"], r["valor"], r["accion"], r["destino"]
        try:
            asign, ejecut = buscar_por(con, tipo, valor)
        except Exception as e:
            errores.append(f"⚠️ error consultando {tipo} {valor}: {e}")
            continue
        if not asign and not ejecut:
            continue                   # todavía no existe: silencio

        est = estado_de(con, rid)
        avisados = {t for t, s in est.items() if s in ("avisado", "asignado")}
        ejecutados = avisados | set(est)

        nov = V.novedades(asign, ejecut, avisados | vistos_cre, ejecutados | vistos_eje)
        if nov is None:
            continue
        procesadas += 1

        partes = []
        ref = {"cedula": f"cédula `{valor}`", "cuenta": f"cuenta `{valor}`",
               "orden": f"orden `{valor}`"}[tipo]

        if nov["nuevos_creados"]:
            if r["nota"]:
                partes.append(V.encabezado_cuenta(valor, r["nota"]) if tipo == "cuenta"
                              else V.encabezado_cedula(valor, r["nota"]))
            partes.append(V.bloque_creacion(ref, nov))
            vistos_cre |= set(nov["nuevos_creados"])
            for tr in nov["nuevos_creados"]:
                guardar_estado(con, rid, tr, "avisado", dry=dry)
                if accion == "asignar":
                    nuevos_auto.append({"numero_tramite": tr, "clave": f"{tipo}:{valor}",
                                        "regla_id": rid, "destino": destino})
        if nov["nuevos_ejecutados"]:
            partes.append(V.bloque_ejecucion(ref, nov))
            vistos_eje |= set(nov["nuevos_ejecutados"])
            for tr in nov["nuevos_ejecutados"]:
                guardar_estado(con, rid, tr, "avisado", dry=dry)
        bloques.append(SEP.join(partes))

    # ── FASE ASIGNAR ──────────────────────────────────────────────────────────
    # No se limita a los trámites nuevos de ESTA corrida: todo trámite de una
    # regla 'asignar' que esté en 'avisado'/'pendiente'/'error' debe intentar
    # la asignación (así un aviso emitido en una corrida anterior no se pierde).
    lineas_auto = []
    if not dry:
        from vigia_autoasignar import estado_tramite, _norm
        pend = []
        for r in reglas:
            if r["accion"] != "asignar" or not r["destino"]:
                continue
            rows = con.execute(
                "SELECT tramite_id,estado FROM vigia_estado"
                " WHERE regla_id=? AND estado IN ('avisado','pendiente','error')"
                "   AND tramite_id NOT IN (SELECT tramite_id FROM vigia_estado"
                "                          WHERE regla_id=? AND estado='asignado')",
                (r["id"], r["id"])).fetchall()
            for row in rows:
                tr = row["tramite_id"]
                # PRE-FILTRO en BD (mismo criterio que _analizar): no tocar AFlow
                # para trámites terminados o que ya tienen la cuadrilla destino.
                try:
                    est = estado_tramite(con, tr)
                except Exception:
                    est = {"cuadrilla": "", "terminado": False}
                if est["terminado"]:
                    guardar_estado(con, r["id"], tr, "asignado")   # ya resuelto
                    continue
                if est["cuadrilla"] and _norm(est["cuadrilla"]) == _norm(r["destino"]):
                    guardar_estado(con, r["id"], tr, "asignado")   # ya está bien
                    continue
                pend.append({"numero_tramite": tr,
                             "clave": f"{r['tipo']}:{r['valor']}",
                             "regla_id": r["id"], "destino": r["destino"]})
        if pend:
            try:
                from vigia_autoasignar import intentar_autoasignar
                lote = pend[:MAX_LOTE]
                lineas_auto, ok, errs, cola = intentar_autoasignar(
                    lote, con, set(), pendientes=None, dry_run=False,
                    log=lambda m: print(m, file=sys.stderr))
                for n in lote:
                    tr = n["numero_tramite"]
                    if tr in (ok or set()):
                        guardar_estado(con, n["regla_id"], tr, "asignado")
                    elif tr in {x.get("numero_tramite") for x in (cola or [])}:
                        guardar_estado(con, n["regla_id"], tr, "pendiente")
                if cola:
                    lineas_auto.append(f"⏳ Quedan {len(cola)} en cola para la próxima corrida.")
            except Exception as e:
                lineas_auto = [f"⚠️ *Auto-asignación falló*: {e}"]
                for n in pend:
                    guardar_estado(con, n["regla_id"], n["numero_tramite"], "pendiente", str(e))
    elif nuevos_auto and dry:
        lineas_auto = [f"(dry-run) se asignarían {len(nuevos_auto)} trámite(s)"]

    if not dry:
        for i in range(5):
            try:
                con.commit()
                break
            except sqlite3.OperationalError as e:
                if "locked" in str(e) or "busy" in str(e):
                    time.sleep(5 + i * 5)
                    continue
                raise

    # ── Salida ────────────────────────────────────────────────────────────────
    if bloques or lineas_auto:
        cuerpo = SEP.join(bloques)
        if lineas_auto:
            cuerpo = (cuerpo + "\n\n" + "\n".join(lineas_auto)) if cuerpo else "\n".join(lineas_auto)
        print(cuerpo + PIE)
    if errores:
        print("\n".join(errores), file=sys.stderr)
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
