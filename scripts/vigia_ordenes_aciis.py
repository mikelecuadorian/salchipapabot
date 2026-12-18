#!/usr/bin/env python3
"""Vigía ACIIS para órdenes SAP puntuales de Miguel.

Avisa UNA SOLA VEZ por orden cuando esa orden SAP ya "refleja" en ACIIS,
es decir cuando aparece en la BD (gestion_tramites o recorrido_cuadrillas).

- Silencio (stdout vacío) mientras nada nuevo -> patrón watchdog, no molesta.
- Un aviso por orden, sin reavisos: el estado queda en .vigia_ordenes_aciis_estado.json
- Se puede probar sin efectos: VIGIA_ESTADO=/tmp/x.json python3 vigia_ordenes_aciis.py
"""

import json
import os
import sqlite3
import sys

DB = "/data/data/com.termux/files/home/salchipapabot/gestion_medidores.db"
ESTADO = os.environ.get(
    "VIGIA_ESTADO", os.path.expanduser("~/.hermes/scripts/.vigia_ordenes_aciis_estado.json")
)

# Orden SAP -> descripción para el aviso
ORDENES = {
    "42848198": "000042848198 · Instalar medidor · Samborondón",
    "42847925": "000042847925 · Instalar medidor · Samborondón",
    # 2026-12-02 · pedido de Miguel (Telegram): orden 59552078 → asignar a la
    # cuadrilla CORREA ORTEGA ANA BELEN (céd. 0926265059).
    # Verificado al agregarla: NO existe aún en la BD (0 en gestion_tramites,
    # 0 en recorrido_cuadrillas y 0 en ordenes_sap) → nada que sembrar; el
    # primer aviso será cuando AReports la cargue.
    "59552078": "59552078 · asignar a CORREA ORTEGA ANA BELEN",
}

# Orden SAP -> cuadrilla destino para AUTO-ASIGNAR en AFlow al detectarla.
# Requiere que el nombre exista EXACTO en vigia_autoasignar.CUADRILLA_CEDULA.
# Si la asignación falla NO se marca como avisada -> reintenta en la próxima corrida.
AUTO_ASIGNAR = {
    "59552078": "CORREA ORTEGA ANA BELEN",
}

# Permite probar con otras órdenes sin tocar el archivo: VIGIA_ORDENES=38545078
_override = os.environ.get("VIGIA_ORDENES", "").strip()
if _override:
    ORDENES = {o.strip(): "(prueba)" for o in _override.split(",") if o.strip()}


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


def consultar(conn, tabla, orden):
    """Devuelve la fila del trámite si la orden ya refleja en esa tabla."""
    cols = {
        "gestion_tramites": "numero_tramite, estado, cuadrilla, fecha_solicitud, fecha_ejecucion, cliente",
        "recorrido_cuadrillas": "numero_tramite, estado_insp, cuadrilla, fecha_solicitud, fecha_ejecucion, cliente",
    }[tabla]
    try:
        cur = conn.execute(
            f"SELECT {cols} FROM {tabla} WHERE numero_solicitud=?"
            " ORDER BY fecha_solicitud DESC LIMIT 1",
            (orden,),
        )
        return cur.fetchone()
    except Exception:
        return None


def main():
    if not os.path.exists(DB):
        print(f"⚠️ Vigía ACIIS: no encuentro la BD ({DB})", file=sys.stdout)
        return 1

    estado = cargar_estado()
    pendientes = [o for o in ORDENES if estado.get(o) not in ("refleja",)]
    if not pendientes:
        return 0  # nada que vigilar -> silencio

    try:
        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
    except Exception as e:
        print(f"⚠️ Vigía ACIIS: no pude abrir la BD ({e})")
        return 1

    avisos = []
    try:
        for orden in pendientes:
            fila = None
            origen = ""
            for tabla in ("gestion_tramites", "recorrido_cuadrillas"):
                fila = consultar(conn, tabla, orden)
                if fila:
                    origen = tabla
                    break
            if not fila:
                continue
            numero_tramite, estado_tram, cuadrilla, f_sol, f_ejec, cliente = fila

            # ── AUTO-ASIGNACIÓN en AFlow (solo ordenes de AUTO_ASIGNAR) ──
            # 2026-12-02 · Miguel pidio que la orden 59552078 se asigne sola a
            # la cuadrilla. Si falla, NO se marca 'refleja' -> reintenta.
            destino_auto = AUTO_ASIGNAR.get(orden)
            auto_txt = ""
            if destino_auto and numero_tramite:
                try:
                    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                    import vigia_autoasignar as VA
                    # El vigia principal carga las credenciales ACIIS en os.environ
                    try:
                        from vigia_cedulas_operativo import _cargar_env
                        _cargar_env()
                    except Exception:
                        pass
                    cedula = VA.CUADRILLA_CEDULA.get(destino_auto.upper())
                    if not cedula:
                        auto_txt = f" ⚠️ cuadrilla '{destino_auto}' no esta en el directorio"
                    else:
                        ok, det = VA.asignar_en_aflow(numero_tramite, cedula)
                        if ok:
                            auto_txt = f" ✅ Asignada sola → {destino_auto} ({det})"
                        else:
                            auto_txt = f" ⚠️ Auto-asignacion fallo ({det}) — reintento"
                            continue  # NO marcar refleja -> reintenta
                except Exception as e:  # noqa: BLE001
                    auto_txt = f" ⚠️ Auto-asignacion fallo (error interno: {e}) — reintento"
                    continue

            estado[orden] = "refleja"
            detalle = " · ".join(
                str(x) for x in [
                    f"trámite {numero_tramite}",
                    f"estado {estado_tram}",
                    f"cuadrilla {cuadrilla}" if cuadrilla else None,
                    f"ejec. {f_ejec}" if f_ejec else None,
                ] if x
            )
            avisos.append(f"- **{orden}** → {detalle}  _({origen})_{auto_txt}")
    finally:
        conn.close()
        guardar_estado(estado)

    if not avisos:
        return 0  # silencio

    print("✅ **ACIIS — ya refleja**  " + f"({len(avisos)} orden(es))")
    print("\n".join(avisos))
    print("_Vigía de órdenes SAP → lo dejé revisando las demás._")
    return 0


if __name__ == "__main__":
    sys.exit(main())
