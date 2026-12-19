#!/usr/bin/env python3
"""EMPUJAR PENDIENTES DESDE LA BD → correo a CNEL.

POR QUÉ EXISTE (20-nov-2026)
────────────────────────────
Miguel creyó que el cambio del 15-nov ("primero la BD, después los correos")
ya bastaba. No: `revisar_pendientes_bd.py` es SOLO LECTURA. Diagnosticaba los
pendientes pero nadie los enviaba. El barrido horario
(`seguimiento_ordenes_correo.py`) solo dispara cuando llega un correo NUEVO de
CNEL; si no llega correo, la orden se queda atascada aunque la BD grite
"CIERRE_TECNICO sin avisar".

Este script cierra ese hueco: toma las filas de `seguimiento_orden_correo` y
las empuja al envío SIN esperar correo nuevo.

DIFERENCIAS CLAVE con el barrido normal
───────────────────────────────────────
• No toca el puntero IMAP ni lee correos.
• Resuelve la etapa con la MISMA lógica (cierre_tecnico → tramite_ejecutado →
  fecha_ejecucion), importando las funciones del script original. No duplica
  plantillas: si un día cambia el cuerpo del correo, cambia en un solo sitio.
• Respeta el guard anti-reenvío por columna (enviado_*).
• NO abre hilo nuevo por defecto. Se engancha al correo de origen cuando el
  último del hilo es de Antonio (regla R2). Si el hilo está muerto (correo ya
  no está en el buzón, o el último no es de Antonio), se puede forzar con
  --hilo-nuevo, que manda a antonio.morales@cnel.gob.ec con asunto propio.

MODOS
─────
  (sin flags)      MODO SECO — muestra qué enviaría, no envía nada.
  --enviar         Envía de verdad.
  --limite N       Máximo de correos por corrida (default 10, red de seguridad).
  --hilo-nuevo     Permite abrir hilo nuevo cuando no hay hilo utilizable.
  --solo-ordenes   Lista blanca separada por comas (para pruebas puntuales).
  --json           Salida JSON (para el informe / cron).

CÓDIGO DE SALIDA
────────────────
  0  ok (aunque no hubiera nada que enviar)
  1  error de BD / import
"""
import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from email import policy
from email.parser import Parser
from email.utils import getaddresses

SCRIPT_ORIGEN = "/data/data/com.termux/files/home/salchipapabot/scripts/seguimiento_ordenes_correo.py"
DB = "/data/data/com.termux/files/home/salchipapabot/gestion_medidores.db"
LOG = "/root/.hermes/cron/output/empujar_pendientes_bd.log"


def log(linea=""):
    print(linea)
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(linea + "\n")
    except Exception:
        pass


def cargar_motor():
    """Importa el script del barrido como módulo, sin ejecutar main()."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("motor_correos", SCRIPT_ORIGEN)
    mod = importlib.util.module_from_spec(spec)
    _argv = sys.argv
    sys.argv = ["motor_correos"]           # evita que argparse del motor lea los nuestros
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.argv = _argv
    return mod


def clasificar(mod, fila, con):
    """Devuelve (etapa, cuerpo, rec, sap, gt, motivo).

    Misma precedencia que el barrido: SAP cerrado manda; luego gestión de
    trámites; luego ejecución en campo sin trámite. Sin etapa → None.
    """
    ahora = datetime.now()
    orden = fila["numero_orden"]
    rec = con.execute("""
        SELECT numero_solicitud, numero_tramite, cuenta_contrato, cliente,
               cuadrilla, tipo_solicitud, fecha_analisis, fecha_planificacion,
               fecha_ejecucion, accion_ejecutada
          FROM recorrido_cuadrillas
         WHERE numero_solicitud = ?
         ORDER BY fecha_analisis DESC
         LIMIT 1
    """, (orden,)).fetchone()
    if not rec:
        return None, None, None, None, None, "no está en recorrido_cuadrillas"

    # ⚠️ Se validan las DOS fuentes por separado. Ver nota en el informe:
    # recorrido_cuadrillas y SAP pueden discrepar; aquí manda SAP para cierre.
    sap = mod.cierre_tecnico(con, rec["numero_solicitud"])
    if sap:
        return "CERRADA", mod.correo_cierre(sap, ahora), rec, sap, None, "SAP en CIERRE_TECNICO"

    gt = mod.tramite_ejecutado(con, rec["numero_tramite"])
    if gt:
        return "EJECUTADA", mod.correo_ejecutada(rec, gt, ahora), rec, None, gt, \
               "gestion_tramites con ejecución"

    if (rec["fecha_ejecucion"] or "").strip():
        cuerpo = mod.correo_ejecutada(
            rec, None, ahora,
            nota_origen=("ejecución registrada en el recorrido de cuadrillas; "
                         "gestion_tramites aún sin registro"))
        return "EJECUTADA", cuerpo, rec, None, None, "recorrido con fecha_ejecucion"

    return "EN_PROCESO", mod.correo_en_proceso(rec, ahora), rec, None, None, \
           "orden en BD sin ejecución"


COLUMNA_ETAPA = {
    "ASIGNADA": "enviado_asignacion",
    "EN_PROCESO": "enviado_en_proceso",
    "EJECUTADA": "enviado_ejecutada",
    "CERRADA": "enviado_cierre",
}


_CACHE = {}


def _titulo(asunto):
    """Título del hilo: el asunto sin Re:/Fwd: y en minúsculas."""
    return re.sub(r"^\s*(re|rv|fw|fwd)\s*:\s*", "", asunto or "",
                  flags=re.I).strip().lower()


def _clave_busqueda(titulo):
    """himalaya no maneja acentos: primera palabra ASCII alfanumérica."""
    partes = re.split(r"[^A-Za-z0-9]+", titulo)
    return next((p for p in partes if p), None)


def _listar(mod, carpeta):
    """Lista envelopes de una carpeta, con caché por corrida.

    ⚠️ POR QUÉ ESTO EXISTE: `mod.ultimo_del_hilo()` hace DOS listados completos
    (100 mensajes) por cada orden. Con 31 pendientes son 62 listados de IMAP y
    la corrida se iba a >10 minutos. Aquí se cachea por carpeta+título.
    """
    if carpeta not in _CACHE:
        try:
            raw = mod.himalaya(["envelope", "list", "-a", mod.CUENTA,
                                "--folder", carpeta, "-s", "500",
                                "--output", "json"])
            _CACHE[carpeta] = json.loads(raw)
        except Exception:
            _CACHE[carpeta] = []
    return _CACHE[carpeta]


def hilo_utilizable(mod, cid, asunto):
    """Devuelve (ok, detalle). Ok = se puede encadenar la respuesta.

    Se encadena solo si el hilo sigue vivo en INBOX y su último mensaje es de
    Antonio Morales (regla R2 del motor). Antes se hacía con
    `ultimo_del_hilo` + `_es_de_antonio`, que cuestan ~3 llamadas a himalaya
    por orden; aquí se resuelve con los listados cacheados y un solo export.
    """
    if not cid:
        return False, "sin correo de origen"

    # Asunto real del correo de origen (una llamada por orden, cacheada por cid).
    if cid not in _CACHE:
        try:
            mime = mod.himalaya(["message", "export", cid, "--full", "-a", mod.CUENTA])
            _CACHE[cid] = Parser(policy=policy.default).parsestr(mime)
        except Exception as e:
            return False, f"no pude exportar el correo {cid} ({e})"
    msg = _CACHE[cid]
    titulo = _titulo(msg.get("Subject") or asunto)
    clave = _clave_busqueda(titulo)
    if not clave:
        return False, "asunto sin palabra clave buscable"

    inbox = _listar(mod, "INBOX")
    cands = [x for x in inbox if _titulo(x.get("subject")) == titulo]
    if not cands:
        return False, "el hilo ya no está en INBOX"

    # El más reciente por fecha, igual que ultimo_del_hilo.
    cands.sort(key=lambda x: mod.parse_fecha(x.get("date") or ""), reverse=True)
    ultimo = str(cands[0].get("id"))
    if ultimo not in _CACHE:
        try:
            mime = mod.himalaya(["message", "export", ultimo, "--full", "-a", mod.CUENTA])
            _CACHE[ultimo] = Parser(policy=policy.default).parsestr(mime)
        except Exception as e:
            return False, f"no pude leer el último del hilo ({e})"
    frm = [a for _, a in getaddresses([_CACHE[ultimo].get("From", "")]) if a]
    autorizados = {x.lower() for x in getattr(mod, "REMITENTES_AUTORIZADOS",
                                                 {mod.DESTINATARIO})}
    if frm and frm[0].lower() in autorizados:
        return True, f"hilo vivo, último de {frm[0]} (Uid {ultimo})"
    return False, f"último del hilo es de {frm[0] if frm else 'desconocido'}"


def enviar_hilo_nuevo(mod, orden, cuenta, asunto, cuerpo):
    """Abre un correo NUEVO cuando el hilo de origen ya no sirve.

    ⚠️ Se usa SOLO con --hilo-nuevo. Rompe la regla R2 (contestar dentro de un
    hilo de Antonio) a propósito: son órdenes cuyo correo original ya salió del
    buzón o cuya última respuesta no fue de CNEL. El asunto lleva la orden y la
    cuenta para que CNEL pueda casarlo sin el hilo.
    """
    import smtplib
    from email.message import EmailMessage
    from email.utils import formatdate, make_msgid

    msg = EmailMessage()
    msg["From"] = mod.REMITENTE
    msg["To"] = mod.DESTINATARIO
    msg["Subject"] = asunto
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="normalizacionart.com")
    msg.set_content(cuerpo)
    try:
        with smtplib.SMTP(mod.SMTP_HOST, mod.SMTP_PORT, timeout=60) as s:
            s.starttls()
            s.login(mod.REMITENTE, mod.SMTP_PASS)
            s.send_message(msg)
    except Exception as e:
        return False, str(e)
    mod._etiquetar_enviado(msg["Subject"])
    return True, "hilo nuevo"


def main():
    ap = argparse.ArgumentParser(description="Empujar pendientes de la BD a CNEL")
    ap.add_argument("--enviar", action="store_true", help="envío real (sin esto: seco)")
    ap.add_argument("--limite", type=int, default=10, help="máximo de correos por corrida")
    ap.add_argument("--hilo-nuevo", action="store_true",
                    help="permite abrir hilo nuevo cuando el original no sirve")
    ap.add_argument("--solo-ordenes", default="", help="lista blanca: 9001,9002")
    ap.add_argument("--json", action="store_true", help="salida JSON")
    args = ap.parse_args()

    if not os.path.exists(DB):
        print(f"❌ No existe la BD: {DB}", file=sys.stderr)
        return 1
    try:
        m = cargar_motor()
    except Exception as e:
        print(f"❌ No pude cargar el motor: {e}", file=sys.stderr)
        return 1

    con = m.conexion()
    solo = {o.strip() for o in args.solo_ordenes.split(",") if o.strip()}

    filas = con.execute("""
        SELECT * FROM seguimiento_orden_correo
         WHERE estado NOT IN ('CERRADA_ENVIADA','IGNORADA_USUARIO','IGNORADA_CUADRILLA')
         ORDER BY COALESCE(fecha_cierre_sap, fecha_ejecucion, creado_en)
    """).fetchall()

    log("=" * 62)
    log(f"EMPUJAR PENDIENTES BD → CNEL — {datetime.now():%Y-%m-%d %H:%M:%S}")
    log(f"Modo: {'ENVÍO REAL' if args.enviar else 'MODO SECO (no envía)'}"
        f" · límite {args.limite} · hilo nuevo: {'sí' if args.hilo_nuevo else 'no'}")
    log("=" * 62)

    resultados, enviados, omitidos, fallidos = [], 0, 0, 0

    for mf in filas:
        orden = mf["numero_orden"]
        if solo and orden not in solo:
            continue

        etapa, cuerpo, rec, sap, gt, motivo = clasificar(m, mf, con)
        if not etapa:
            omitidos += 1
            resultados.append({"orden": orden, "accion": "omitido", "motivo": motivo})
            continue

        col = COLUMNA_ETAPA[etapa]
        if (mf[col] or "").strip():
            omitidos += 1
            resultados.append({"orden": orden, "etapa": etapa, "accion": "omitido",
                               "motivo": f"{etapa} ya avisada {mf[col]}"})
            continue

        cid = (mf["correo_id_origen"] or "").strip()
        asunto = (mf["asunto_origen"] or "").strip() or f"ORDEN {orden}"
        hilo_ok, detalle_hilo = hilo_utilizable(m, cid, asunto)
        if not hilo_ok and not args.hilo_nuevo:
            omitidos += 1
            resultados.append({"orden": orden, "etapa": etapa, "accion": "omitido",
                               "motivo": f"{detalle_hilo} — usar --hilo-nuevo para forzar"})
            continue

        usados = sum(1 for r in resultados if r["accion"] in ("enviado", "seco"))
        if usados >= args.limite:
            omitidos += 1
            resultados.append({"orden": orden, "etapa": etapa, "accion": "omitido",
                               "motivo": "límite de la corrida alcanzado"})
            continue

        if not args.enviar:
            log(f"\n🧪 [SECO] {orden} · {etapa} · cta {mf['cuenta_contrato'] or '-'}")
            log(f"   cuadrilla: {rec['cuadrilla'] or '-'} · {detalle_hilo}")
            for linea in cuerpo.splitlines()[:6]:
                log(f"   | {linea}")
            resultados.append({"orden": orden, "etapa": etapa, "accion": "seco",
                               "hilo": detalle_hilo, "cuadrilla": rec["cuadrilla"]})
            continue

        # ── ENVÍO REAL ────────────────────────────────────────────────────
        # Se sella la etapa DESPUÉS de enviar; si falla, la nota deja rastro y
        # el próximo ciclo lo reintenta (no se sella en falso).
        ok, detalle = m.enviar_correo(asunto, cuerpo, correo_id=(cid or None)) if hilo_ok \
            else enviar_hilo_nuevo(
                m, orden, mf["cuenta_contrato"],
                f"ORDEN {orden}" + (f" / AC {mf['cuenta_contrato']}" if mf["cuenta_contrato"] else "")
                + " - AVISO DE GESTION",
                cuerpo)
        if ok:
            enviados += 1
            con.execute(f"""UPDATE seguimiento_orden_correo
                              SET {col} = datetime('now','localtime'),
                                  etapa_actual = COALESCE(etapa_actual, ?),
                                  estado = 'EN_CICLO',
                                  notas = ?,
                                  actualizado_en = datetime('now','localtime')
                            WHERE numero_orden = ?""",
                        (etapa, f"avisada desde BD ({motivo})", orden))
            con.commit()
            log(f"\n📤 ENVIADO {orden} · {etapa} · {detalle_hilo}")
            resultados.append({"orden": orden, "etapa": etapa, "accion": "enviado",
                               "hilo": detalle_hilo})
        else:
            fallidos += 1
            con.execute("""UPDATE seguimiento_orden_correo SET notas = ?,
                           actualizado_en = datetime('now','localtime')
                           WHERE numero_orden = ?""",
                        (f"ENVIO FALLIDO (BD): {detalle[:180]}", orden))
            con.commit()
            log(f"\n❌ FALLÓ {orden} · {etapa} · {detalle[:160]}")
            resultados.append({"orden": orden, "etapa": etapa, "accion": "fallido",
                               "motivo": detalle[:180]})

    log("")
    log("-" * 62)
    log(f"RESUMEN: enviados={enviados} · seco={sum(1 for r in resultados if r['accion']=='seco')}"
        f" · omitidos={omitidos} · fallidos={fallidos}")
    log("-" * 62)
    con.close()

    if args.json:
        print(json.dumps({"enviados": enviados, "omitidos": omitidos,
                          "fallidos": fallidos, "resultados": resultados},
                         ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
