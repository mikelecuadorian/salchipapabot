# handlers.py
# =====================================================
# COMANDOS DEL BOT
# =====================================================

import re
import sqlite3
from datetime import datetime, timedelta
import locale
from telegram import Update
from telegram.ext import ContextTypes
from config import (
    MENSAJE_BIENVENIDA, MENSAJE_ERROR, MENSAJE_BUSCANDO,
    MENSAJE_BUSCANDO_MEDIDOR, MEDIDOR_NO_ENCONTRADO_MSG,
    DB_PATH
)
from utils import log
from database import (
    buscar_medidor, buscar_tramite, buscar_solicitud, 
    buscar_medidor_avanzado, buscar_por_cuenta_contrato,
    buscar_por_cuenta_contrato_avanzado, consultar_sqlite,
    buscar_fotos_tramite, buscar_ultimo_por_cuenta_contrato,
    buscar_medidor_retirado, formatear_observaciones
)
import requests
import os
import asyncio
import json as _json
import html as _html
import fcntl

MAX_TELEGRAM_MSG = 4000  # dejar margen de seguridad del límite 4096

async def enviar_en_partes(update, texto, parse_mode='Markdown'):
    """Envía texto largo en múltiples mensajes si excede el límite de Telegram."""
    if len(texto) <= MAX_TELEGRAM_MSG:
        await update.message.reply_text(texto, parse_mode=parse_mode)
        return
    
    partes = []
    parte_actual = []
    largo_actual = 0
    
    for linea in texto.split('\n'):
        # +1 por el '\n'
        if largo_actual + len(linea) + 1 > MAX_TELEGRAM_MSG and parte_actual:
            partes.append('\n'.join(parte_actual))
            parte_actual = [linea]
            largo_actual = len(linea) + 1
        else:
            parte_actual.append(linea)
            largo_actual += len(linea) + 1
    
    if parte_actual:
        partes.append('\n'.join(parte_actual))
    
    for i, parte in enumerate(partes):
        if i == 0:
            await update.message.reply_text(parte, parse_mode=parse_mode)
        else:
            await update.message.reply_text(
                f"📎 *Continuación ({i+1}/{len(partes)})*:\n\n{parte}",
                parse_mode=parse_mode
            )


# Carpeta temporal para fotos
FOTOS_TEMP_DIR = "/data/data/com.termux/files/home/.bot_fotos"
os.makedirs(FOTOS_TEMP_DIR, exist_ok=True)


async def enviar_fotos_tramite(update, numero_tramite):
    """Busca y envía las fotos de un trámite si existen."""
    try:
        fotos = buscar_fotos_tramite(numero_tramite)
        if not fotos:
            return
        
        etiqueta_principal = list(fotos.keys())[0]
        await update.message.reply_text(
            f"📸 *Fotos del trámite {numero_tramite}:*",
            parse_mode='Markdown'
        )
        
        for etiqueta, url in fotos.items():
            try:
                r = requests.get(url, timeout=15)
                if r.status_code == 200:
                    fpath = os.path.join(FOTOS_TEMP_DIR, f"{numero_tramite}_{etiqueta.replace('/', '_').replace(' ', '_')}.jpg")
                    with open(fpath, 'wb') as f:
                        f.write(r.content)
                    with open(fpath, 'rb') as f:
                        await update.message.reply_photo(
                            photo=f,
                            caption=etiqueta
                        )
                    os.remove(fpath)
                else:
                    await update.message.reply_text(f"⚠️ {etiqueta}: no disponible (HTTP {r.status_code})")
            except Exception as e:
                log(f"⚠️ Error al descargar foto {etiqueta} del trámite {numero_tramite}: {e}")
                await update.message.reply_text(f"⚠️ {etiqueta}: error al descargar")
    except Exception as e:
        log(f"⚠️ Error en enviar_fotos_tramite({numero_tramite}): {e}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /start - Mensaje de bienvenida"""
    await update.message.reply_text(MENSAJE_BIENVENIDA, parse_mode='Markdown')
    log("Comando /start ejecutado")

async def medidor_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /medidor NUMERO - Busca en bodega del Consorcio ART"""
    if not context.args:
        await update.message.reply_text("🔢 Ejemplo: `/medidor 20230249290`")
        return
    
    nro_serie = context.args[0]
    await update.message.reply_text(MENSAJE_BUSCANDO)
    
    info = buscar_medidor(nro_serie)
    
    if info:
        cuadrilla, tramite = info
        respuesta = (
            f"🔍 **MEDIDOR {nro_serie}**\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 **Cuadrilla:** {cuadrilla or 'No registrada'}\n"
            f"📋 **Número de trámite:** {tramite or 'No registrado'}"
        )
        await update.message.reply_text(respuesta)
    else:
        await update.message.reply_text(MEDIDOR_NO_ENCONTRADO_MSG.format(nro_serie))
    
    log(f"Comando /medidor {nro_serie} ejecutado")

async def medidor_retirado_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /medidor_retirado NUMERO - Busca en tabla medidores_retirados"""
    if not context.args:
        await update.message.reply_text("🔢 Ejemplo: `/medidor_retirado 20230249290`")
        return
    
    medidor = context.args[0]
    await update.message.reply_text(MENSAJE_BUSCANDO)
    
    info = buscar_medidor_retirado(medidor)
    
    if info:
        num, marca, lugar = info
        respuesta = (
            f"🔍 **MEDIDOR RETIRADO {medidor}**\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔢 **Medidor:** {num or 'No registrado'}\n"
            f"🏷️ **Marca:** {marca or 'No registrada'}\n"
            f"📦 **Lugar de entrega:** {lugar or 'No registrado'}"
        )
        await update.message.reply_text(respuesta)
    else:
        await update.message.reply_text(MEDIDOR_NO_ENCONTRADO_MSG.format(medidor))
    
    log(f"Comando /medidor_retirado {medidor} ejecutado")

async def tramite_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /tramite NUMERO - Busca en recorrido_cuadrillas y gestion_tramites"""
    if not context.args:
        await update.message.reply_text("🔢 Ejemplo: `/tramite 269565885`")
        return
    
    numero = context.args[0]
    await update.message.reply_text(MENSAJE_BUSCANDO)
    
    recorrido, observacion = buscar_tramite(numero)
    
    if not recorrido:
        await update.message.reply_text(f"❌ No se encontró el trámite {numero}")
        return
    
    r = recorrido[0]
    obs_tuple = observacion[0] if observacion else (None, None, None)
    obs = formatear_observaciones(*obs_tuple)
    cuenta_raw = r[4]
    if cuenta_raw:
        try:
            cuenta = str(int(float(cuenta_raw)))
        except (ValueError, TypeError):
            cuenta = str(cuenta_raw).strip()
    else:
        cuenta = "No registrada"
    
    respuesta = (
        f"📋 **TRÁMITE {numero}**\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"📄 **Número de solicitud:** {r[0] or 'No registrado'}\n"
        f"🏷️ **Tipo:** {r[1] or 'No registrado'}\n"
        f"👥 **Cuadrilla:** {r[2] or 'No registrada'}\n"
        f"📅 **Fecha ejecución:** {r[3] or 'No registrada'}\n"
        f"🔢 **Cuenta contrato:** {cuenta}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"{obs}"
    )
    await update.message.reply_text(respuesta)
    log(f"Comando /tramite {numero} ejecutado")
    
    # Enviar fotos si existen
    await enviar_fotos_tramite(update, numero)


async def solicitud_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /solicitud NUMERO - Busca en recorrido_cuadrillas y gestion_tramites"""
    if not context.args:
        await update.message.reply_text("🔢 Ejemplo: `/solicitud 38545078`")
        return
    
    numero = context.args[0]
    await update.message.reply_text(MENSAJE_BUSCANDO)
    
    recorrido, observacion = buscar_solicitud(numero)
    
    if not recorrido:
        await update.message.reply_text(f"❌ No se encontró la solicitud {numero}")
        return
    
    r = recorrido[0]
    obs_tuple = observacion[0] if observacion else (None, None, None)
    obs = formatear_observaciones(*obs_tuple)
    cuenta_raw = r[4]
    if cuenta_raw:
        try:
            cuenta = str(int(float(cuenta_raw)))
        except (ValueError, TypeError):
            cuenta = str(cuenta_raw).strip()
    else:
        cuenta = "No registrada"
    
    respuesta = (
        f"📄 **SOLICITUD {numero}**\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"📋 **Número de trámite:** {r[0] or 'No registrado'}\n"
        f"🏷️ **Tipo:** {r[1] or 'No registrado'}\n"
        f"👥 **Cuadrilla:** {r[2] or 'No registrada'}\n"
        f"📅 **Fecha ejecución:** {r[3] or 'No registrada'}\n"
        f"🔢 **Cuenta contrato:** {cuenta}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"{obs}"
    )
    await update.message.reply_text(respuesta)
    log(f"Comando /solicitud {numero} ejecutado")
    
    # Enviar fotos del trámite asociado si existen
    if recorrido:
        tramite_num = str(recorrido[0][0])
        await enviar_fotos_tramite(update, tramite_num)


async def medidor_avanzado_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /medidor_avanzado NUMERO - Búsqueda en cualquier campo"""
    if not context.args:
        await update.message.reply_text("🔢 Ejemplo: `/medidor_avanzado 20230249290`")
        return
    
    numero = context.args[0]
    await update.message.reply_text(MENSAJE_BUSCANDO_MEDIDOR)
    
    datos, recorrido = buscar_medidor_avanzado(numero)
    
    if not datos:
        await update.message.reply_text(f"❌ No se encontró el número {numero} en ningún registro")
        return
    
    respuesta = (
        f"🔍 **BÚSQUEDA AVANZADA: {numero}**\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"📋 **Trámite:** {datos[0] or 'No registrado'}\n"
        f"📄 **Solicitud:** {datos[1] or 'No registrado'}\n"
        f"👥 **Cuadrilla:** {datos[2] or 'No registrada'}\n"
        f"📅 **Ejecución:** {datos[3] or 'No registrada'}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"📝 **Observación:**\n{datos[4] or 'No registrada'}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"🧰 **Nota materiales:** {datos[5] or 'No registrada'}\n"
        f"❌ **Motivo no ejecución:** {datos[6] or 'No registrado'}\n"
        f"📋 **Detalle:** {datos[7] or 'No registrado'}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"📟 **Medidor actual:** {datos[8] or '?'} / {datos[9] or '?'}\n"
        f"📊 **Contador:** {datos[10] or '?'} / {datos[11] or '?'}\n"
        f"🆕 **Medidor nuevo:** {datos[12] or '?'} / {datos[13] or '?'}\n"
        f"🔄 **Medidor retirado:** {datos[14] or '?'} / {datos[15] or '?'}"
    )
    
    if recorrido:
        r = recorrido[0]
        respuesta += (
            f"\n━━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 **Cuenta contrato:** {_fmt_sin_decimales(r[0]) or 'No registrada'}\n"
            f"📋 **Motivo solicitud:** {r[1] or 'No registrado'}"
        )
    
    await update.message.reply_text(respuesta)
    log(f"Comando /medidor_avanzado {numero} ejecutado")

def _fmt_sin_decimales(valor):
    """Limpia valores numéricos tipo '12345.0' para mostrarlos sin decimales"""
    if valor is None or str(valor).strip() == '':
        return valor
    texto = str(valor).strip()
    if texto.endswith('.0'):
        return texto[:-2]
    return valor


async def cuenta_contrato_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /cuenta_contrato NUMERO - Busca por cuenta contrato y muestra med_numero"""
    if not context.args:
        await update.message.reply_text("🔢 Ejemplo: `/cuenta_contrato 201014401131`")
        return
    
    from config import MAX_RESULTADOS
    
    numero = context.args[0]
    await update.message.reply_text(MENSAJE_BUSCANDO)
    
    resultados = buscar_por_cuenta_contrato_avanzado(numero, MAX_RESULTADOS)
    
    if not resultados:
        await update.message.reply_text(f"❌ No se encontraron resultados para cuenta contrato: {numero}")
        log(f"Comando /cuenta_contrato {numero} - sin resultados")
        return
    
    for i, (datos, cuenta_cto, motivo, rc_extra) in enumerate(resultados, 1):
        # Enviar cada resultado como mensaje individual
        if datos is None:
            # Trámite asignado en recorrido pero SIN gestión registrada
            linea = (
                f"━━━━━━━━━━━━━ #{i} ━━━━━━━━━━━━━\n"
                f"⚠️ **NO GESTIONADO**\n"
                f"📋 **Trámite:** {rc_extra['numero_tramite'] or 'No registrado'}\n"
                f"📄 **Solicitud:** {rc_extra['numero_solicitud'] or 'No registrada'}\n"
                f"👥 **Cuadrilla:** {rc_extra['cuadrilla'] or 'No asignada'}\n"
                f"📅 **Fecha solicitud:** {rc_extra['fecha_solicitud'] or 'No registrada'}\n"
                f"🗓️ **Planificación:** {rc_extra['fecha_planificacion'] or 'No registrada'}\n"
                f"📊 **Estado inspección:** {rc_extra['estado_insp'] or 'No registrado'}\n"
                f"📋 **Tipo solicitud:** {rc_extra['tipo_solicitud'] or 'No registrado'}\n"
                f"👤 **Cliente:** {rc_extra['cliente'] or 'No registrado'}\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f"📋 **Motivo solicitud:** {motivo or 'No registrado'}\n"
                f"ℹ️ Asignado en recorrido pero sin registro en gestion_tramites"
            )
        else:
            obs_bloque = formatear_observaciones(datos[4], datos[6], datos[7])
            linea = (
                f"━━━━━━━━━━━━━ #{i} ━━━━━━━━━━━━━\n"
                f"📋 **Trámite:** {datos[0] or 'No registrado'}\n"
                f"📄 **Solicitud:** {datos[1] or 'No registrado'}\n"
                f"👥 **Cuadrilla:** {datos[2] or 'No registrada'}\n"
                f"📅 **Ejecución:** {datos[3] or 'No registrada'}\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f"{obs_bloque}\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f"🧰 **Nota materiales:** {datos[5] or 'No registrada'}\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f"📟 **Medidor actual:** {datos[8] or '?'} / {datos[9] or '?'}\n"
                f"📊 **Contador:** {datos[10] or '?'} / {datos[11] or '?'}\n"
                f"🆕 **Medidor nuevo:** {_fmt_sin_decimales(datos[12]) or '?'} / {_fmt_sin_decimales(datos[13]) or '?'}\n"
                f"🔄 **Medidor retirado:** {_fmt_sin_decimales(datos[14]) or '?'} / {_fmt_sin_decimales(datos[15]) or '?'}\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f"📟 **Medidor N°:** {datos[8] or 'No registrado'}\n"
                f"📋 **Motivo solicitud:** {motivo or 'No registrado'}"
            )
        if i == 1:
            await update.message.reply_text(f"🔍 **CUENTA CONTRATO: {numero}**\n\n{linea}")
        else:
            await update.message.reply_text(linea)
    log(f"Comando /cuenta_contrato {numero} - {len(resultados)} resultados")

async def datos_cuenta_contrato_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /datos_cuenta_contrato CUENTA - Datos del cliente del último trámite"""
    if not context.args:
        await update.message.reply_text("🔢 Ejemplo: `/datos_cuenta_contrato 200046107518`")
        return
    
    numero = context.args[0]
    await update.message.reply_text("👤 Buscando datos del cliente...")
    
    datos = buscar_ultimo_por_cuenta_contrato(numero)
    
    if not datos:
        await update.message.reply_text(f"❌ No se encontraron datos para cuenta contrato: {numero}")
        log(f"Comando /datos_cuenta_contrato {numero} - sin resultados")
        return
    
    # Formatear coordenadas como enlaces Google Maps
    lon, lat = datos[7], datos[8]
    maps_link = ""
    if lon and lat:
        try:
            maps_link = f"\n🗺️ [Ver en Google Maps](https://www.google.com/maps?q={lat},{lon})"
        except:
            pass
    
    respuesta = (
        f"👤 **DATOS DEL CLIENTE**\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 **Identificación:** {datos[0] or 'No registrada'}\n"
        f"👤 **Cliente:** {datos[1] or 'No registrado'}\n"
        f"🏷️ **Tarifa:** {datos[2] or 'No registrada'}\n"
        f"📍 **Dirección:** {datos[3] or 'No registrada'}\n"
        f"📋 **MRU:** {datos[4] or 'No registrado'}\n"
        f"📟 **Medidor N°:** {datos[5] or 'No registrado'}\n"
        f"🔢 **Serie medidor:** {datos[6] or 'No registrada'}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"📍 **Coordenadas CNEL:**\n"
        f"   Lon: {lon or 'N/A'} | Lat: {lat or 'N/A'}{maps_link}"
    )
    await update.message.reply_text(respuesta)
    log(f"Comando /datos_cuenta_contrato {numero} ejecutado")

async def coordenadas_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /coordenadas CUENTA_CONTRATO - Muestra coordenadas con Google Maps"""
    if not context.args:
        await update.message.reply_text("🔢 Ejemplo: `/coordenadas 201014401131`")
        return
    
    cuenta = context.args[0]
    from config import MAX_RESULTADOS
    await update.message.reply_text("🗺️ Buscando coordenadas...")
    
    resultados = buscar_por_cuenta_contrato(cuenta, MAX_RESULTADOS)
    
    if not resultados:
        await update.message.reply_text(f"❌ No se encontraron resultados para cuenta contrato: {cuenta}")
        log(f"Comando /coordenadas {cuenta} - sin resultados")
        return
    
    lineas = []
    for i, (tramite, fecha, lon_cnel, lat_cnel, lon_gps, lat_gps) in enumerate(resultados, 1):
        # Google Maps links solo si hay coordenadas válidas
        maps_cnel = ""
        if lat_cnel is not None and lon_cnel is not None:
            maps_cnel = f"https://www.google.com/maps?q={lat_cnel},{lon_cnel}"
        
        maps_gps = ""
        if lat_gps is not None and lon_gps is not None:
            maps_gps = f"https://www.google.com/maps?q={lat_gps},{lon_gps}"
        
        linea = (
            f"━━━━━━━━━━━━━ #{i} ━━━━━━━━━━━━━\n"
            f"📋 **Trámite:** {tramite or 'N/A'}\n"
            f"📅 **Ejecución:** {fecha or 'N/A'}\n"
        )
        
        if maps_cnel:
            linea += f"🏛️ **CNEL:** [Ver en Maps]({maps_cnel})\n"
        else:
            linea += f"🏛️ **CNEL:** Sin coordenadas\n"
        
        if maps_gps:
            linea += f"📍 **Ejecución:** [Ver en Maps]({maps_gps})\n"
        else:
            linea += f"📍 **Ejecución:** Sin coordenadas\n"
        
        lineas.append(linea)
    
    respuesta = f"🗺️ **COORDENADAS**\n" + "\n".join(lineas)
    await update.message.reply_text(respuesta, parse_mode='Markdown', disable_web_page_preview=True)
    log(f"Comando /coordenadas {cuenta} - {len(resultados)} resultados")


async def resumenayer_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /resumenayer - Resumen de ejecutados del día anterior"""
    await update.message.reply_text("📊 *Generando resumen del día anterior...*", parse_mode='Markdown')

    try:
        # Calcular fecha de ayer
        ayer = datetime.now() - timedelta(days=1)
        fecha_ayer = ayer.strftime("%Y-%m-%d")
        # Intentar nombre del día en español
        try:
            locale.setlocale(locale.LC_TIME, "es_ES.UTF-8")
        except:
            pass
        dias_semana = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
        meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio",
                 "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
        nombre_dia = dias_semana[ayer.weekday()]
        nombre_mes = meses[ayer.month - 1]
        fecha_legible = f"{nombre_dia} {ayer.day} de {nombre_mes} de {ayer.year}"

        # ===== 1. TOTAL EJECUTADOS =====
        total_result, _ = consultar_sqlite(f"""
            SELECT COUNT(*) as total
            FROM gestion_tramites
            WHERE DATE(fecha_ejecucion, 'localtime') = DATE('now', 'localtime', '-1 day')
        """)
        total = total_result[0]["total"] if total_result else 0

        # ===== 2. POR TIPO DE TRÁMITE =====
        tipo_result, _ = consultar_sqlite(f"""
            SELECT tipo_solicitud, COUNT(*) as total
            FROM gestion_tramites
            WHERE DATE(fecha_ejecucion, 'localtime') = DATE('now', 'localtime', '-1 day')
              AND tipo_solicitud IS NOT NULL AND tipo_solicitud != ''
            GROUP BY tipo_solicitud
            ORDER BY total DESC
        """)
        tipos = tipo_result or []

        # ===== 3. POR CUADRILLA =====
        cuadrilla_result, _ = consultar_sqlite(f"""
            SELECT cuadrilla, COUNT(*) as total
            FROM gestion_tramites
            WHERE DATE(fecha_ejecucion, 'localtime') = DATE('now', 'localtime', '-1 day')
              AND cuadrilla IS NOT NULL AND cuadrilla != ''
            GROUP BY cuadrilla
            ORDER BY total DESC
        """)
        cuadrillas = cuadrilla_result or []

        # ===== ARMAR RESPUESTA =====
        lineas = []
        lineas.append(f"📊 *RESUMEN DEL DÍA ANTERIOR*")
        lineas.append(f"📅 {fecha_legible}")
        lineas.append("")
        lineas.append("━━━━━━━━━━━━━━━━━━━━━")
        lineas.append(f"📈 *TOTAL EJECUTADOS:* **{total}**")
        lineas.append("━━━━━━━━━━━━━━━━━━━━━")
        lineas.append("")

        if tipos:
            lineas.append("🏷️  *POR TIPO DE TRÁMITE:*")
            max_cant = max(r["total"] for r in tipos[:20])
            for row in tipos[:20]:
                tipo = row["tipo_solicitud"].strip() if row["tipo_solicitud"] else "Sin tipo"
                cant = row["total"]
                barra = "█" * max(1, round(cant * 15 / max_cant)) + f" {cant}"
                lineas.append(f"▫️ `{tipo}` — {barra}")
            resto = len(tipos) - 20
            if resto > 0:
                lineas.append(f"   *… y {resto} tipos de trámite más*")
            lineas.append("")

        if cuadrillas:
            lineas.append("👥 *POR CUADRILLA:*")
            max_cant_cuad = max(r["total"] for r in cuadrillas)
            for row in cuadrillas:
                cuad = row["cuadrilla"].strip() if row["cuadrilla"] else "Sin asignar"
                cant = row["total"]
                barra = "█" * max(1, round(cant * 15 / max_cant_cuad)) + f" {cant}"
                lineas.append(f"▫️ {cuad} — {barra}")
            lineas.append("")

        if total == 0:
            lineas.append("😴 No se registraron ejecuciones el día anterior.")
            lineas.append("")

        lineas.append("━━━━━━━━━━━━━━━━━━━━━")

        respuesta = "\n".join(lineas)
        await enviar_en_partes(update, respuesta)
        log(f"Comando /resumenayer - {total} ejecutados")

    except Exception as e:
        log(f"❌ Error en /resumenayer: {e}")
        await update.message.reply_text(f"❌ Error al generar el resumen: {e}")


async def resumendia_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /resumendia dd/mm/aaaa - Resumen de ejecutados de una fecha específica"""
    
    # Validar argumento
    if not context.args:
        await update.message.reply_text(
            "📅 *Uso correcto:* `/resumendia dd/mm/aaaa`\n\n"
            "Ejemplos:\n"
            "`/resumendia 15/06/2026`\n"
            "`/resumendia 30/06/2026`\n"
            "`/resumendia 01/06/2026`",
            parse_mode='Markdown'
        )
        return

    # Parsear fecha
    match = re.match(r'^(\d{1,2})[\/\-](\d{1,2})[\/\-](\d{4})$', context.args[0])
    if not match:
        await update.message.reply_text(
            "❌ *Formato inválido.* Usa: `/resumendia dd/mm/aaaa`\n"
            "Ejemplo: `/resumendia 15/06/2026`",
            parse_mode='Markdown'
        )
        return

    dia, mes, anio = int(match.group(1)), int(match.group(2)), int(match.group(3))
    
    try:
        fecha = datetime(anio, mes, dia)
    except ValueError:
        await update.message.reply_text(f"❌ Fecha inválida: {context.args[0]}")
        return
    
    fecha_str = fecha.strftime("%Y-%m-%d")
    
    # Intentar nombre del día en español
    try:
        locale.setlocale(locale.LC_TIME, "es_ES.UTF-8")
    except:
        pass
    dias_semana = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio",
             "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    nombre_dia = dias_semana[fecha.weekday()]
    nombre_mes = meses[fecha.month - 1]
    fecha_legible = f"{nombre_dia} {fecha.day} de {nombre_mes} de {fecha.year}"

    await update.message.reply_text(f"📊 *Generando resumen de {fecha_legible}...*", parse_mode='Markdown')

    try:
        # ===== 1. TOTAL EJECUTADOS =====
        total_result, _ = consultar_sqlite(f"""
            SELECT COUNT(*) as total
            FROM gestion_tramites
            WHERE fecha_ejecucion LIKE '{fecha_str}%'
        """)
        total = total_result[0]["total"] if total_result else 0

        # ===== 2. POR TIPO DE TRÁMITE =====
        tipo_result, _ = consultar_sqlite(f"""
            SELECT tipo_solicitud, COUNT(*) as total
            FROM gestion_tramites
            WHERE fecha_ejecucion LIKE '{fecha_str}%'
              AND tipo_solicitud IS NOT NULL AND tipo_solicitud != ''
            GROUP BY tipo_solicitud
            ORDER BY total DESC
        """)
        tipos = tipo_result or []

        # ===== 3. POR CUADRILLA =====
        cuadrilla_result, _ = consultar_sqlite(f"""
            SELECT cuadrilla, COUNT(*) as total
            FROM gestion_tramites
            WHERE fecha_ejecucion LIKE '{fecha_str}%'
              AND cuadrilla IS NOT NULL AND cuadrilla != ''
            GROUP BY cuadrilla
            ORDER BY total DESC
        """)
        cuadrillas = cuadrilla_result or []

        # ===== ARMAR RESPUESTA =====
        lineas = []
        lineas.append(f"📊 *RESUMEN DEL DÍA*")
        lineas.append(f"📅 {fecha_legible}")
        lineas.append("")
        lineas.append("━━━━━━━━━━━━━━━━━━━━━")
        lineas.append(f"📈 *TOTAL EJECUTADOS:* **{total}**")
        lineas.append("━━━━━━━━━━━━━━━━━━━━━")
        lineas.append("")

        if tipos:
            lineas.append("🏷️  *POR TIPO DE TRÁMITE:*")
            max_cant = max(r["total"] for r in tipos[:20])
            for row in tipos[:20]:
                tipo = row["tipo_solicitud"].strip() if row["tipo_solicitud"] else "Sin tipo"
                cant = row["total"]
                barra = "█" * max(1, round(cant * 15 / max_cant)) + f" {cant}"
                lineas.append(f"▫️ `{tipo}` — {barra}")
            resto = len(tipos) - 20
            if resto > 0:
                lineas.append(f"   *… y {resto} tipos de trámite más*")
            lineas.append("")

        if cuadrillas:
            lineas.append("👥 *POR CUADRILLA:*")
            max_cant_cuad = max(r["total"] for r in cuadrillas)
            for row in cuadrillas:
                cuad = row["cuadrilla"].strip() if row["cuadrilla"] else "Sin asignar"
                cant = row["total"]
                barra = "█" * max(1, round(cant * 15 / max_cant_cuad)) + f" {cant}"
                lineas.append(f"▫️ {cuad} — {barra}")
            lineas.append("")

        if total == 0:
            lineas.append("😴 No se registraron ejecuciones en esta fecha.")
            lineas.append("")

        lineas.append("━━━━━━━━━━━━━━━━━━━━━")

        respuesta = "\n".join(lineas)
        await enviar_en_partes(update, respuesta)
        log(f"Comando /resumendia {context.args[0]} - {total} ejecutados")

    except Exception as e:
        log(f"❌ Error en /resumendia: {e}")
        await update.message.reply_text(f"❌ Error al generar el resumen: {e}")


async def resumenmes_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /resumenmes [mm/aaaa] - Resumen de ejecutados de un mes (por defecto: el actual hasta ayer)"""
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio",
             "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]

    hoy = datetime.now()
    anio_actual, mes_actual = hoy.year, hoy.month
    primer_mes_con_datos = (2024, 10)  # la BD arranca en octubre 2024

    # ===== Parsear argumento opcional (mm/aaaa) =====
    anio, mes = anio_actual, mes_actual
    arg = context.args[0] if context.args else None

    if arg is not None:
        match = re.match(r'^(\d{1,2})[\/\-](\d{4})$', arg)
        if not match:
            await update.message.reply_text(
                "❌ *Formato inválido.* Usa: `/resumenmes mm/aaaa`\n\n"
                "Ejemplos:\n"
                "`/resumenmes` → mes actual (hasta ayer)\n"
                "`/resumenmes 1/2026` → enero 2026\n"
                "`/resumenmes 12/2025` → diciembre 2025",
                parse_mode='Markdown'
            )
            return

        mes, anio = int(match.group(1)), int(match.group(2))

        if not 1 <= mes <= 12:
            await update.message.reply_text(
                "❌ *Mes inválido.* Debe estar entre 1 y 12.\n"
                "Ejemplo: `/resumenmes 1/2026`",
                parse_mode='Markdown'
            )
            return

        if (anio, mes) > (anio_actual, mes_actual):
            await update.message.reply_text(
                f"❌ *{meses[mes - 1].capitalize()} {anio} todavía no ha pasado.*\n"
                f"El mes en curso es {meses[mes_actual - 1]} {anio_actual}.",
                parse_mode='Markdown'
            )
            return

        if (anio, mes) < primer_mes_con_datos:
            await update.message.reply_text(
                f"❌ *No hay datos anteriores a {meses[primer_mes_con_datos[1] - 1]} {primer_mes_con_datos[0]}.*",
                parse_mode='Markdown'
            )
            return

    # ===== Calcular rango del mes =====
    inicio = datetime(anio, mes, 1)
    es_mes_actual = (anio, mes) == (anio_actual, mes_actual)

    if es_mes_actual:
        fin = hoy - timedelta(days=1)
        if fin < inicio:
            mes_ant = inicio - timedelta(days=1)
            await update.message.reply_text(
                f"📅 *Hoy es 1 de {meses[mes_actual - 1]}:* este mes todavía no tiene días cerrados.\n\n"
                f"Proba con `/resumenmes {mes_ant.month}/{mes_ant.year}` para ver "
                f"{meses[mes_ant.month - 1].capitalize()} {mes_ant.year}.",
                parse_mode='Markdown'
            )
            return
    else:
        # último día del mes pedido
        mes_siguiente = datetime(anio + 1, 1, 1) if mes == 12 else datetime(anio, mes + 1, 1)
        fin = mes_siguiente - timedelta(days=1)

    inicio_str = inicio.strftime("%Y-%m-%d")
    fin_str = fin.strftime("%Y-%m-%d")
    nombre_mes = meses[mes - 1]
    fecha_legible = f"{nombre_mes.capitalize()} {anio} (del 1 al {fin.day})"

    await update.message.reply_text(f"📊 *Generando resumen de {fecha_legible}...*", parse_mode='Markdown')

    try:
        # ===== 1. TOTAL EJECUTADOS DEL MES =====
        total_result, _ = consultar_sqlite("""
            SELECT COUNT(*) as total
            FROM gestion_tramites
            WHERE DATE(fecha_ejecucion, 'localtime') BETWEEN ? AND ?
        """, (inicio_str, fin_str))
        total = total_result[0]["total"] if total_result else 0

        # ===== 2. POR TIPO DE TRÁMITE =====
        tipo_result, _ = consultar_sqlite("""
            SELECT tipo_solicitud, COUNT(*) as total
            FROM gestion_tramites
            WHERE DATE(fecha_ejecucion, 'localtime') BETWEEN ? AND ?
              AND tipo_solicitud IS NOT NULL AND tipo_solicitud != ''
            GROUP BY tipo_solicitud
            ORDER BY total DESC
        """, (inicio_str, fin_str))
        tipos = tipo_result or []

        # ===== 3. POR CUADRILLA =====
        cuadrilla_result, _ = consultar_sqlite("""
            SELECT cuadrilla, COUNT(*) as total
            FROM gestion_tramites
            WHERE DATE(fecha_ejecucion, 'localtime') BETWEEN ? AND ?
              AND cuadrilla IS NOT NULL AND cuadrilla != ''
            GROUP BY cuadrilla
            ORDER BY total DESC
        """, (inicio_str, fin_str))
        cuadrillas = cuadrilla_result or []

        # ===== ARMAR RESPUESTA =====
        lineas = []
        lineas.append(f"📊 *RESUMEN DEL MES*")
        lineas.append(f"📅 {fecha_legible}")
        lineas.append("")
        lineas.append("━━━━━━━━━━━━━━━━━━━━━")
        lineas.append(f"📈 *TOTAL EJECUTADOS:* **{total}**")
        lineas.append("━━━━━━━━━━━━━━━━━━━━━")
        lineas.append("")

        TOP_LIMIT = 20

        if tipos:
            lineas.append("🏷️  *POR TIPO DE TRÁMITE (Top 20):*")
            max_cant = max(r["total"] for r in tipos[:TOP_LIMIT])
            for row in tipos[:TOP_LIMIT]:
                tipo = row["tipo_solicitud"].strip() if row["tipo_solicitud"] else "Sin tipo"
                cant = row["total"]
                barra = "█" * max(1, round(cant * 20 / max_cant)) + f" {cant}"
                lineas.append(f"▫️ `{tipo}` — {barra}")
            resto = len(tipos) - TOP_LIMIT
            if resto > 0:
                lineas.append(f"   *… y {resto} tipos de trámite más*")
            lineas.append("")

        if cuadrillas:
            lineas.append("👥 *POR CUADRILLA:*")
            max_cant_cuad = max(r["total"] for r in cuadrillas)
            for row in cuadrillas:
                cuad = row["cuadrilla"].strip() if row["cuadrilla"] else "Sin asignar"
                cant = row["total"]
                barra = "█" * max(1, round(cant * 20 / max_cant_cuad)) + f" {cant}"
                lineas.append(f"▫️ {cuad} — {barra}")
            lineas.append("")

        if total == 0:
            lineas.append(f"😴 No se registraron ejecuciones en {nombre_mes} {anio}.")
            lineas.append("")

        lineas.append("━━━━━━━━━━━━━━━━━━━━━")

        respuesta = "\n".join(lineas)
        await enviar_en_partes(update, respuesta)
        log(f"Comando /resumenmes {arg or '(mes actual)'} - {total} ejecutados")

    except Exception as e:
        log(f"❌ Error en /resumenmes: {e}")
        await update.message.reply_text(f"❌ Error al generar el resumen del mes: {e}")


async def sql_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /sql SQL_QUERY - Ejecuta SQL directo en la base de datos"""
    from database import ejecutar_sql_seguro

    if not context.args:
        await update.message.reply_text(
            "🗄️ *Ejecutar SQL directo*\n\n"
            "Ejemplo: `/sql SELECT COUNT(*) FROM recorrido_cuadrillas`\n"
            "Ejemplo: `/sql SELECT * FROM medidores LIMIT 5`\n\n"
            "⚠️ Solo SELECT permitido.",
            parse_mode='Markdown'
        )
        return

    sql = " ".join(context.args).strip()
    await update.message.reply_text("🗄️ *Ejecutando consulta...*", parse_mode='Markdown')

    try:
        resultados, columnas = ejecutar_sql_seguro(sql)

        if resultados is None:
            # columnas trae el mensaje de error
            msg = columnas if columnas else "❌ Error ejecutando la consulta"
            await update.message.reply_text(f"❌ {msg}")
            return

        if len(resultados) == 0:
            await update.message.reply_text("🔍 La consulta no devolvió resultados.")
            log(f"/sql: 0 resultados")
            return

        # Formatear resultados
        if len(resultados) == 1 and len(resultados[0]) == 1:
            # Un solo valor
            valor = resultados[0][0]
            nombre_col = columnas[0] if columnas else "Resultado"
            await update.message.reply_text(f"📊 *{nombre_col}:* **{valor}**", parse_mode='Markdown')
            log(f"/sql: {valor}")
            return

        # Múltiples resultados - formato tabla simple
        header = " | ".join(columnas) if columnas else ""
        filas = []
        for fila in resultados[:20]:
            vals = [str(v) if v is not None else "-" for v in fila]
            filas.append(" | ".join(vals))

        texto_filas = "\n".join(filas)
        total = len(resultados)

        respuesta = (
            f"🗄️ *Resultados ({total} filas)*\n"
            f"`{header}`\n"
            f"`{texto_filas}`"
        )
        if total > 20:
            respuesta += f"\n\n📌 Mostrando 20 de {total} filas"

        await update.message.reply_text(respuesta, parse_mode='Markdown')
        log(f"/sql: {total} filas")

    except Exception as e:
        log(f"❌ Error en /sql: {e}")
        await update.message.reply_text(f"❌ Error: {e}")


async def orden_sap_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /orden_sap NUMERO - Busca en ordenes_sap por numero_solicitud"""
    if not context.args:
        await update.message.reply_text("🔢 Ejemplo: `/orden_sap 21881541`\nBusca en las órdenes SAP por número de solicitud.")
        return

    numero = context.args[0].strip()
    await update.message.reply_text("🔍 *Buscando en órdenes SAP...*", parse_mode='Markdown')

    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("""
            SELECT * FROM ordenes_sap 
            WHERE numero_solicitud = ? OR numero_solicitud LIKE ?
            LIMIT 5
        """, (numero, f"%{numero}%"))
        filas = c.fetchall()
        conn.close()

        if not filas:
            await update.message.reply_text(f"❌ No se encontró ninguna orden con solicitud: {numero}")
            log(f"Comando /orden_sap {numero} - sin resultados")
            return

        for fila in filas:
            respuesta = (
                f"🔍 *ORDEN SAP*\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f"📋 **N° Orden:** `{fila['numero_orden_sap']}`\n"
                f"📄 **N° Solicitud:** `{fila['numero_solicitud']}`\n"
                f"🏷️ **Estado:** `{fila['estado']}`\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f"📍 **Distrito:** {fila['distrito'] or 'No registrado'}\n"
                f"🏠 **Calle/No.:** {fila['calle_no'] or 'No registrada'}\n"
                f"👤 **Usuario:** `{fila['usuario'] or 'No registrado'}`\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f"🏘️ **Cantón:** {fila['canton'] or 'No registrado'}\n"
                f"🔧 **Actividad:** {fila['actividad_pm'] or 'No registrada'}\n"
                f"📅 **Fecha inicio:** {fila['fecha_inicio'] or 'No registrada'}"
            )
            await update.message.reply_text(respuesta, parse_mode='Markdown')

        if len(filas) == 1:
            log(f"Comando /orden_sap {numero} - 1 resultado")
        else:
            await update.message.reply_text(f"📌 *Mostrando {len(filas)} de {len(filas)} resultados*", parse_mode='Markdown')
            log(f"Comando /orden_sap {numero} - {len(filas)} resultados")

    except Exception as e:
        log(f"❌ Error en /orden_sap: {e}")
        await update.message.reply_text(f"❌ Error al buscar la orden: {e}")


# ==========================================================================
# /observacion_sap  —  Observación de una orden SAP (dato que NO llega al ACIIS)
# --------------------------------------------------------------------------
# El texto lo extrae observacion_sap.py (Playwright/Chromium) DENTRO del
# contenedor Ubuntu (proot): en Termux no hay navegador. El bot solo invoca el
# wrapper observacion_sap.sh y formatea la respuesta.
# Cache en observaciones_sap.db: positivos 24 h · "no existe" 1 h, para
# responder al instante la 2ª vez y no castigar el SAP.
# ==========================================================================
OBS_WRAPPER = "/data/data/com.termux/files/home/salchipapabot/observacion_sap.sh"
OBS_CACHE_DB = "/data/data/com.termux/files/home/salchipapabot/observaciones_sap.db"
OBS_LOCK = "/data/data/com.termux/files/home/salchipapabot/.observacion_sap.lock"
OBS_TTL_OK = 24 * 3600
OBS_TTL_NEG = 3600


def _obs_cache_init():
    conn = sqlite3.connect(OBS_CACHE_DB)
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS obs_ok (
            numero TEXT PRIMARY KEY, tab TEXT, orden TEXT, cliente TEXT, cedula TEXT,
            dir TEXT, cel TEXT, obs TEXT, capturado_en TEXT, ts REAL)""")
        # Migración: columnas de TARIFA (agregadas 2026-10-14). ALTER es idempotente
        # con el try/except: si ya existen, sqlite lanza OperationalError.
        for col in ("tarif_aplic", "tarif_verif"):
            try:
                conn.execute(f"ALTER TABLE obs_ok ADD COLUMN {col} TEXT")
            except sqlite3.OperationalError:
                pass
        conn.execute("CREATE TABLE IF NOT EXISTS obs_neg (numero TEXT PRIMARY KEY, ts REAL)")
        conn.commit()
    finally:
        conn.close()


def _obs_cache_get(numero):
    import time as _t
    ahora = _t.time()
    conn = sqlite3.connect(OBS_CACHE_DB)
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute("SELECT * FROM obs_ok WHERE numero=?", (numero,)).fetchone()
        if r and (ahora - (r["ts"] or 0)) <= OBS_TTL_OK:
            return dict(r)
        if r:
            conn.execute("DELETE FROM obs_ok WHERE numero=?", (numero,)); conn.commit()
        r2 = conn.execute("SELECT ts FROM obs_neg WHERE numero=?", (numero,)).fetchone()
        if r2 and (ahora - (r2["ts"] or 0)) <= OBS_TTL_NEG:
            return {"no_existe": True}
    finally:
        conn.close()
    return None


def _obs_cache_put_ok(d):
    import time as _t
    conn = sqlite3.connect(OBS_CACHE_DB)
    try:
        conn.execute("""INSERT OR REPLACE INTO obs_ok
            (numero,tab,orden,cliente,cedula,dir,cel,obs,capturado_en,ts,tarif_aplic,tarif_verif)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (d.get("num"), d.get("tab"), d.get("orden"), d.get("cliente"), d.get("cedula"),
             d.get("dir"), d.get("cel"), d.get("obs"), d.get("capturado_en"), _t.time(),
             d.get("tarif_aplic"), d.get("tarif_verif")))
        conn.execute("DELETE FROM obs_neg WHERE numero=?", (d.get("num"),))
        conn.commit()
    finally:
        conn.close()


def _obs_cache_put_neg(numero):
    import time as _t
    conn = sqlite3.connect(OBS_CACHE_DB)
    try:
        conn.execute("INSERT OR REPLACE INTO obs_neg (numero, ts) VALUES (?,?)", (numero, _t.time()))
        conn.commit()
    finally:
        conn.close()


def _obs_tarifa(txt):
    """Formatea un valor de tarifa SAP ('BTCRSD01O | BT Residencial') a
    'BT Residencial (BTCRSD01O)'. Si viene vacío/NULL devuelve 'N/D'."""
    if not txt:
        return None
    t = str(txt).strip()
    if not t:
        return None
    if "|" in t:
        partes = [p.strip() for p in t.split("|", 1)]
        cod, desc = partes[0], partes[1] if len(partes) > 1 else ""
        if desc and cod:
            return f"{desc} ({cod})"
        return desc or cod
    return t


def _obs_formato(d):
    e = _html.escape
    verif = _obs_tarifa(d.get('tarif_verif'))
    aplic = _obs_tarifa(d.get('tarif_aplic'))
    lineas = [
        f"📌 <b>OBSERVACIÓN SAP</b> — orden <code>{e(str(d.get('orden') or d.get('num')))}</code>",
        f"🗂️ Bandeja: <b>{e(str(d.get('tab') or 'N/D'))}</b>",
        "────────────────────",
        f"🧑 <b>Cliente:</b> {e(str(d.get('cliente') or 'N/D'))}",
        f"🪪 <b>Cédula:</b> {e(str(d.get('cedula') or 'N/D'))}",
        f"🏠 <b>Dirección:</b> {e(str(d.get('dir') or 'N/D'))}",
        f"📞 <b>Celular:</b> {e(str(d.get('cel') or 'N/D'))}",
        "────────────────────",
    ]
    # Tarifas: solo se muestran las que traen dato
    if verif:
        lineas.append(f"⚡ <b>Tarifa verificada:</b> {e(verif)}")
    if aplic:
        lineas.append(f"📋 <b>Tarifa aplicada:</b> {e(aplic)}")
    if verif and aplic and verif != aplic:
        lineas.append("⚠️ <i>La tarifa aplicada difiere de la verificada.</i>")
    if not verif and not aplic:
        lineas.append("⚡ <b>Tarifa:</b> N/D (SAP no la trae en esta orden)")
    lineas += [
        "────────────────────",
        "📝 <b>Observación:</b>",
        e((d.get('obs') or '(sin observación)').strip()),
    ]
    return "\n".join(lineas)


# --- Navegador "tibio" (daemon en 127.0.0.1): responde ~5 s vs ~20 s en frío ---
OBS_WARM_SH = "/data/data/com.termux/files/home/salchipapabot/observacion_sap_warm.sh"
OBS_WARM_PORT = 8754
OBS_WARM_URL = f"http://127.0.0.1:{OBS_WARM_PORT}"


def _obs_warm_pedir(numero, timeout=25):
    """Pide la observación al daemon tibio. Devuelve dict si respondió; None si no
    está corriendo / no respondió (→ se usa el camino frío)."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"{OBS_WARM_URL}/obs?nro={numero}", timeout=timeout) as r:
            return _json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _obs_warm_arrancar():
    """Arranca el daemon tibio (detached). Si ya responde /ping, no hace nada."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"{OBS_WARM_URL}/ping", timeout=2):
            return
    except Exception:
        pass
    import subprocess as _sp
    try:
        _sp.Popen([OBS_WARM_SH], stdin=_sp.DEVNULL, stdout=_sp.DEVNULL,
                  stderr=_sp.DEVNULL, start_new_session=True)
    except Exception as e:
        log(f"no pude arrancar el daemon tibio: {e}")


async def observacion_sap_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /observacion_sap NUMERO — Observación de la orden SAP (no llega al ACIIS)."""
    if not context.args:
        await update.message.reply_text(
            "🔢 Ejemplo: `/observacion_sap 21970326`\n"
            "Trae la *Observación* de la orden SAP (dirección correcta, teléfono de contacto, etc.)\n"
            "y la *Tarifa* (aplicada y verificada).\n"
            "Busca en POR ASIGNAR y EN TRATAMIENTO.",
            parse_mode='Markdown')
        return

    numero = context.args[0].strip()
    if not numero.isdigit():
        await update.message.reply_text(f"❌ Número inválido: {numero}. Debe ser solo dígitos.")
        return
    numero = numero.lstrip('0') or numero

    _obs_cache_init()
    cache = _obs_cache_get(numero)
    if cache is not None:
        if cache.get("no_existe"):
            await update.message.reply_text(
                f"❌ La orden *{numero}* no está en la bandeja\n(ni POR ASIGNAR ni EN TRATAMIENTO).",
                parse_mode='Markdown')
            return
        cache["num"] = numero
        await enviar_en_partes(update, _obs_formato(cache), parse_mode='HTML')
        log(f"/observacion_sap {numero} (cache)")
        return

    await update.message.reply_text(
        "🔎 *Consultando SAP…* (la 1ª vez ~20 s; luego ~5 s)", parse_mode='Markdown')

    # ---- 1) Intento TIBIO (daemon): ~5 s ----
    tibio = await asyncio.to_thread(_obs_warm_pedir, numero)
    if tibio is not None and tibio.get("motivo") != "error":
        if tibio.get("ok"):
            _obs_cache_put_ok(tibio)
            await enviar_en_partes(update, _obs_formato(tibio), parse_mode='HTML')
            log(f"/observacion_sap {numero}: OK tibio ({tibio.get('tab')})")
        else:
            _obs_cache_put_neg(numero)
            await update.message.reply_text(
                f"❌ La orden *{numero}* no está en la bandeja\n(ni POR ASIGNAR ni EN TRATAMIENTO).",
                parse_mode='Markdown')
            log(f"/observacion_sap {numero}: no_existe (tibio)")
        return

    # ---- 2) Camino FRÍO (Chromium nuevo ~20 s) ----
    if not os.path.exists(OBS_WRAPPER):
        await update.message.reply_text("❌ Falta el wrapper observacion_sap.sh en el bot.")
        return

    frio_usado = False
    lf = open(OBS_LOCK, "w")
    try:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            await update.message.reply_text("⏳ Ya hay una consulta SAP en curso. Intenta en unos segundos.")
            return
        frio_usado = True

        proc = await asyncio.create_subprocess_exec(
            OBS_WRAPPER, numero,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=220)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            await update.message.reply_text("⏱️ SAP tardó demasiado. Reintenta en un momento.")
            log(f"/observacion_sap {numero}: timeout")
            return

        datos = None
        for ln in out.decode("utf-8", "replace").splitlines():
            if ln.startswith("@@OBS@@"):
                try:
                    datos = _json.loads(ln[len("@@OBS@@"):].strip())
                except Exception:
                    datos = None
        if not datos:
            await update.message.reply_text("❌ No obtuve respuesta del SAP. Reintenta.")
            log(f"/observacion_sap {numero}: sin salida válida")
            return

        if not datos.get("ok"):
            if datos.get("motivo") == "no_existe":
                _obs_cache_put_neg(numero)
                await update.message.reply_text(
                    f"❌ La orden *{numero}* no está en la bandeja\n(ni POR ASIGNAR ni EN TRATAMIENTO).",
                    parse_mode='Markdown')
            else:
                await update.message.reply_text(f"❌ Error al consultar SAP: {datos.get('motivo')}")
            log(f"/observacion_sap {numero}: {datos.get('motivo')}")
            return

        _obs_cache_put_ok(datos)
        await enviar_en_partes(update, _obs_formato(datos), parse_mode='HTML')
        log(f"/observacion_sap {numero}: OK frío ({datos.get('tab')})")
    finally:
        try:
            fcntl.flock(lf, fcntl.LOCK_UN)
        except Exception:
            pass
        lf.close()
        if frio_usado:
            _obs_warm_arrancar()   # dejar el navegador tibio para la próxima consulta


async def resumen_reclamos_dia_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /resumen_reclamos_dia - Reclamos RECL del día con detalle de no ejecutados"""
    await update.message.reply_text("📊 *Generando resumen de reclamos del día...*", parse_mode='Markdown')

    try:
        # Determinar fecha: argumento opcional (dd/mm/aaaa) o hoy por defecto
        if context.args:
            match = re.match(r'^(\d{1,2})[\/\-](\d{1,2})[\/\-](\d{4})$', context.args[0])
            if not match:
                await update.message.reply_text(
                    "❌ *Formato inválido.* Usa: `/resumen_reclamos_dia dd/mm/aaaa`\n"
                    "Ejemplo: `/resumen_reclamos_dia 15/06/2026`\n"
                    "O sin parámetro para usar la fecha de hoy.",
                    parse_mode='Markdown'
                )
                return
            dia, mes, anio = int(match.group(1)), int(match.group(2)), int(match.group(3))
            try:
                fecha = datetime(anio, mes, dia)
            except ValueError:
                await update.message.reply_text(f"❌ Fecha inválida: {context.args[0]}")
                return
            fecha_str = fecha.strftime("%Y-%m-%d")
        else:
            fecha = datetime.now()
            fecha_str = fecha.strftime("%Y-%m-%d")

        dias_semana = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
        meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio",
                 "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
        nombre_dia = dias_semana[fecha.weekday()]
        fecha_legible = f"{nombre_dia} {fecha.day} de {meses[fecha.month - 1]} de {fecha.year}"

        # Keywords de no ejecución
        keywords = [
            "no permite", "no conoce", "no responde", "no contesta",
            "no hay nadie", "no se encuentra", "se reprograma",
            "nadie en el predio", "no localizado"
        ]

        # ===== 1. TOTAL RECL ATENDIDOS =====
        total_result, _ = consultar_sqlite(f"""
            SELECT COUNT(*) as total
            FROM gestion_tramites
            WHERE codigo_cliente = 'RECL'
              AND fecha_ejecucion LIKE '{fecha_str}%'
        """)
        total = total_result[0]["total"] if total_result else 0

        # ===== 2. NO EJECUTADOS (por keywords en observacion_gestion) =====
        # Construir condiciones LIKE para cada keyword
        like_conditions = " OR ".join([f"LOWER(observacion_gestion) LIKE '%{kw}%'" for kw in keywords])

        no_ejec_result, _ = consultar_sqlite(f"""
            SELECT COUNT(*) as total
            FROM gestion_tramites
            WHERE codigo_cliente = 'RECL'
              AND fecha_ejecucion LIKE '{fecha_str}%'
              AND ({like_conditions})
        """)
        no_ejecutados = no_ejec_result[0]["total"] if no_ejec_result else 0

        # ===== 2b. TRÁMITES NO EJECUTADOS (con detalle) =====
        tramites_no_ejec, _ = consultar_sqlite(f"""
            SELECT numero_tramite, numero_solicitud, cuadrilla, observacion_gestion
            FROM gestion_tramites
            WHERE codigo_cliente = 'RECL'
              AND fecha_ejecucion LIKE '{fecha_str}%'
              AND ({like_conditions})
            ORDER BY cuadrilla
        """)
        no_ejec_detalle = tramites_no_ejec or []

        # ===== 3. POR CUADRILLA (top 5) =====
        cuadrilla_result, _ = consultar_sqlite(f"""
            SELECT cuadrilla, COUNT(*) as total
            FROM gestion_tramites
            WHERE codigo_cliente = 'RECL'
              AND fecha_ejecucion LIKE '{fecha_str}%'
              AND cuadrilla IS NOT NULL AND cuadrilla != ''
            GROUP BY cuadrilla
            ORDER BY total DESC
        """)
        cuadrillas = cuadrilla_result or []

        # ===== ARMAR RESPUESTA =====
        ejecutados = total - no_ejecutados
        porcentaje_no_ejec = round((no_ejecutados / total * 100), 1) if total > 0 else 0

        lineas = []
        lineas.append(f"📊 *RESUMEN DE RECLAMOS DEL DÍA*")
        lineas.append(f"📅 {fecha_legible}")
        lineas.append("")
        lineas.append("━━━━━━━━━━━━━━━━━━━━━")
        lineas.append(f"📈 *TOTAL RECL ATENDIDOS:* **{total}**")
        lineas.append(f"✅ *Ejecutados:* **{ejecutados}**")
        lineas.append(f"⚠️ *No ejecutados:* **{no_ejecutados}** ({porcentaje_no_ejec}%)")
        lineas.append("━━━━━━━━━━━━━━━━━━━━━")

        if no_ejec_detalle:
            lineas.append("")
            lineas.append("🚫 *TRÁMITES NO EJECUTADOS:*")
            for t in no_ejec_detalle:
                tramite = t["numero_tramite"]
                solicitud = t["numero_solicitud"] or "—"
                cuad = t["cuadrilla"] or "?"
                obs = (t["observacion_gestion"] or "")[:60].replace("\n", " ")
                lineas.append(f"▫️ (ACIIS `{tramite}`)(SAP `{solicitud}`) — {cuad}")
                lineas.append(f"   _{obs}_")
            lineas.append("")

        if cuadrillas:
            lineas.append("👥 *POR CUADRILLA:*")
            max_cuad = cuadrillas[0]["total"]
            for row in cuadrillas:
                cuad = row["cuadrilla"].strip()
                cant = row["total"]
                barra = "█" * max(1, int(cant / max_cuad * 12)) if max_cuad > 0 else "▎"
                lineas.append(f"▫️ {cuad} — {barra} {cant}")
            lineas.append("")

        if total == 0:
            lineas.append("😴 No se registraron reclamos RECL atendidos hoy.")
            lineas.append("")

        lineas.append("━━━━━━━━━━━━━━━━━━━━━")

        respuesta = "\n".join(lineas)
        await enviar_en_partes(update, respuesta)
        log(f"Comando /resumen_reclamos_dia - {total} RECL, {no_ejecutados} no ejecutados")

    except Exception as e:
        log(f"❌ Error en /resumen_reclamos_dia: {e}")
        await update.message.reply_text(f"❌ Error al generar el resumen de reclamos: {e}")


# =====================================================
# VIGÍA ÚNICO — /vigia (17-dic-2026)
# =====================================================
# Administra la tabla `vigia_reglas` (la lee vigia_unico.py cada hora :07).
#
#   /vigia                                  → ayuda
#   /vigia listar [cedula|cuenta|orden]     → lista reglas
#   /vigia agregar <tipo> <valor> avisar
#   /vigia agregar <tipo> <valor> asignar <CUADRILLA>
#   /vigia desactivar <id>
#   /vigia activar <id>
#
# Solo desde chats/usuarios autorizados.
#   VIGIA_CHAT_IDS  → chat_id (DM: chat_id == user_id del destinatario)
#   VIGIA_USER_IDS  → user_id de la persona (sirve también si escribe en grupo)

VIGIA_CHAT_IDS = (917073696,)
VIGIA_USER_IDS = (917073696, 7118001852)   # Miguel + autorizado (7118001852)
VIGIA_CHAT_ID = VIGIA_CHAT_IDS[0]          # compatibilidad (referencias viejas)
VIGIA_TIPOS = ("cedula", "cuenta", "orden")


def _vigia_es_miguel(update) -> bool:
    """Autoriza si el chat O el usuario están en las listas."""
    try:
        if int(update.effective_chat.id) in [int(x) for x in VIGIA_CHAT_IDS]:
            return True
    except Exception:
        pass
    try:
        u = update.effective_user
        if u and int(u.id) in [int(x) for x in VIGIA_USER_IDS]:
            return True
    except Exception:
        pass
    return False


def _vigia_cuadrillas_validas():
    """Nombres exactos de cuadrilla (de vigia_autoasignar.CUADRILLA_CEDULA)."""
    try:
        import sys as _sys, os as _os
        # El bot corre sin proot: /root/.hermes/scripts NO es accesible para su
        # uid (ModuleNotFoundError). La copia propia vive en scripts/ del bot.
        _base = _os.path.dirname(_os.path.abspath(__file__))
        for _p in (_os.path.join(_base, "scripts"), "/root/.hermes/scripts"):
            if _p not in _sys.path:
                _sys.path.insert(0, _p)
        from vigia_autoasignar import CUADRILLA_CEDULA
        return dict(CUADRILLA_CEDULA)
    except Exception as e:
        log(f"❌ _vigia_cuadrillas_validas: {type(e).__name__}: {e}")
        return {}


VIGIA_AYUDA = (
    "🧭 *VIGÍA ÚNICO* — administrar reglas\n\n"
    "`/vigia listar` · `/vigia listar cuenta`\n"
    "`/vigia agregar cedula 0706367380 avisar`\n"
    "`/vigia agregar cuenta 200047539024 asignar EDINSON QUIÑONEZ`\n"
    "`/vigia agregar orden 59558975 asignar ROBERTO BRIONES`\n"
    "`/vigia desactivar 12`\n"
    "`/vigia activar 12`\n\n"
    "• `avisar` = solo avisa por Telegram\n"
    "• `asignar` = avisa *y* asigna en AFlow a esa cuadrilla\n"
    "• El destino debe ser el nombre EXACTO de una cuadrilla\n"
    "• Corre cada hora en el minuto :07"
)


async def vigia_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _vigia_es_miguel(update):
        await update.message.reply_text("🔒 Este comando es solo para el jefe.")
        return

    args = list(context.args or [])
    if not args:
        await update.message.reply_text(VIGIA_AYUDA, parse_mode="Markdown")
        return

    accion = args[0].lower().strip()
    DB = DB_PATH

    try:
        con = sqlite3.connect(DB, timeout=30)
        con.row_factory = sqlite3.Row

        # ── LISTAR ────────────────────────────────────────────────────────────
        if accion == "listar":
            filtro = args[1].lower() if len(args) > 1 else None
            if filtro and filtro not in VIGIA_TIPOS:
                await update.message.reply_text("❌ tipo inválido. Use: cedula | cuenta | orden")
                con.close(); return
            sql = ("SELECT id,tipo,valor,accion,destino,activo,creado_en,nota"
                   " FROM vigia_reglas")
            params = ()
            if filtro:
                sql += " WHERE tipo=?"
                params = (filtro,)
            sql += " ORDER BY tipo, valor"
            rows = con.execute(sql, params).fetchall()
            con.close()

            if not rows:
                await update.message.reply_text("😴 No hay reglas en el vigía.")
                return

            lineas = [f"🧭 *REGLAS DEL VIGÍA* ({len(rows)})", ""]
            activos = sum(1 for r in rows if r["activo"])
            lineas.append(f"✅ activas: {activos} · ⏸️ inactivas: {len(rows)-activos}")
            lineas.append("")
            for r in rows:
                marca = "✅" if r["activo"] else "⏸️"
                dest = f" → *{r['destino']}*" if r["accion"] == "asignar" else ""
                lineas.append(
                    f"{marca} `{r['id']}` · {r['tipo']} `{r['valor']}` · "
                    f"{r['accion']}{dest}")
            lineas.append("")
            lineas.append("_`/vigia desactivar <id>` · `/vigia activar <id>`_")
            await enviar_en_partes(update, "\n".join(lineas))
            return

        # ── AGREGAR ───────────────────────────────────────────────────────────
        if accion == "agregar":
            # /vigia agregar <tipo> <valor> avisar
            # /vigia agregar <tipo> <valor> asignar <CUADRILLA...>
            if len(args) < 4:
                await update.message.reply_text(
                    "❌ Falta algo.\n\n"
                    "`/vigia agregar cedula 0706367380 avisar`\n"
                    "`/vigia agregar cuenta 200047539024 asignar EDINSON QUIÑONEZ`",
                    parse_mode="Markdown")
                con.close(); return

            tipo = args[1].lower().strip()
            valor = args[2].strip()
            acc = args[3].lower().strip()
            resto = " ".join(args[4:]).strip()

            if tipo not in VIGIA_TIPOS:
                await update.message.reply_text("❌ tipo inválido. Use: cedula | cuenta | orden")
                con.close(); return
            if acc not in ("avisar", "asignar"):
                await update.message.reply_text("❌ acción inválida. Use: avisar | asignar")
                con.close(); return
            if not valor.isdigit():
                await update.message.reply_text(f"❌ `{valor}` no es numérico.", parse_mode="Markdown")
                con.close(); return

            destino = None
            if acc == "asignar":
                if not resto:
                    # Sin cuadrilla → mostrar botones con las 23 para elegir
                    validas_all = _vigia_cuadrillas_validas()
                    if not validas_all:
                        await update.message.reply_text(
                            "❌ No pude cargar la lista de cuadrillas (import falló).",
                            parse_mode="Markdown")
                        con.close(); return
                    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                    nombres = sorted(validas_all)
                    botones = []
                    fila = []
                    for i, nom in enumerate(nombres):
                        fila.append(InlineKeyboardButton(
                            nom, callback_data=f"vr|{tipo}|{valor}|{nom}"))
                        if len(fila) == 2:
                            botones.append(fila); fila = []
                    if fila:
                        botones.append(fila)
                    teclado = InlineKeyboardMarkup(botones)
                    await update.message.reply_text(
                        f"👷 ¿A qué cuadrilla asigno *{tipo} `{valor}`*?\n"
                        f"Tocá una ({len(nombres)}):",
                        reply_markup=teclado, parse_mode="Markdown")
                    con.close(); return
                validas = _vigia_cuadrillas_validas()
                import unicodedata as _ud

                def _n(s):
                    s = _ud.normalize("NFKD", (s or "").upper())
                    s = "".join(c for c in s if not _ud.combining(c))
                    return " ".join(s.split())   # colapsa espacios repetidos

                match = [c for c in validas if _n(c) == _n(resto)]
                if not match:
                    await update.message.reply_text(
                        f"❌ La cuadrilla *{resto}* no existe en AFlow.\n"
                        f"No la doy de alta con un nombre inventado.",
                        parse_mode="Markdown")
                    con.close(); return
                destino = match[0]

            # duplicado?
            dup = con.execute(
                "SELECT id,activo,accion,destino FROM vigia_reglas WHERE tipo=? AND valor=?",
                (tipo, valor)).fetchone()
            if dup:
                await update.message.reply_text(
                    f"⚠️ Ya existe la regla `{dup['id']}`: {tipo} `{valor}` · "
                    f"{dup['accion']}"
                    + (f" → {dup['destino']}" if dup["destino"] else "")
                    + ("" if dup["activo"] else " (inactiva)")
                    + "\n\nBorrarla no se puede: use `/vigia desactivar <id>`",
                    parse_mode="Markdown")
                con.close(); return

            cur = con.execute(
                "INSERT INTO vigia_reglas (tipo,valor,accion,destino,activo,creado_por,creado_en)"
                " VALUES (?,?,?,?,1,?,strftime('%Y-%m-%d %H:%M:%S','now','localtime'))",
                (tipo, valor, acc, destino, f"telegram:{update.effective_chat.id}"))
            con.commit()
            nuevo_id = cur.lastrowid
            fech = con.execute(
                "SELECT creado_en FROM vigia_reglas WHERE id=?", (nuevo_id,)).fetchone()[0]
            con.close()

            await update.message.reply_text(
                f"✅ *Regla {nuevo_id} creada* — {fech}\n"
                f"{tipo} `{valor}` · {acc}"
                + (f" → *{destino}*" if destino else ""),
                parse_mode="Markdown")
            log(f"/vigia agregar → id {nuevo_id}: {tipo} {valor} {acc} {destino or ''}")
            return

        # ── DESACTIVAR / ACTIVAR ──────────────────────────────────────────────
        if accion in ("desactivar", "activar", "borrar"):
            if len(args) < 2 or not args[1].isdigit():
                await update.message.reply_text("❌ Falta el id. Ej: `/vigia desactivar 12`",
                                                parse_mode="Markdown")
                con.close(); return
            rid = int(args[1])
            row = con.execute("SELECT id,tipo,valor,accion,destino,activo FROM vigia_reglas"
                              " WHERE id=?", (rid,)).fetchone()
            if not row:
                await update.message.reply_text(f"❌ No existe la regla {rid}.")
                con.close(); return

            if accion == "borrar":
                await update.message.reply_text(
                    "🔒 No borro reglas (se pierde el historial).\n"
                    f"Use `/vigia desactivar {rid}` — deja de correr igual.")
                con.close(); return

            nuevo = 0 if accion == "desactivar" else 1
            con.execute(
                "UPDATE vigia_reglas SET activo=?, modificado_en="
                "strftime('%Y-%m-%d %H:%M:%S','now','localtime') WHERE id=?",
                (nuevo, rid))
            con.commit()
            con.close()

            etiqueta = "⏸️ desactivada" if nuevo == 0 else "✅ activada"
            await update.message.reply_text(
                f"{etiqueta} — regla `{rid}`: {row['tipo']} `{row['valor']}` · "
                f"{row['accion']}" + (f" → {row['destino']}" if row["destino"] else ""),
                parse_mode="Markdown")
            log(f"/vigia {accion} → id {rid} activo={nuevo}")
            return

        await update.message.reply_text(
            f"❌ No conozco `{accion}`.\n\n" + VIGIA_AYUDA, parse_mode="Markdown")

    except Exception as e:
        log(f"❌ Error en /vigia: {e}")
        await update.message.reply_text(f"❌ Error: {e}")


# =====================================================
# VIGÍA — botón de cuadrilla (callback vr|tipo|valor|cuadrilla)
# =====================================================
async def vigia_cuadrilla_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Crea la regla cuando el usuario toca un botón de cuadrilla."""
    q = update.callback_query
    try:
        await q.answer()
    except Exception:
        pass
    if not _vigia_es_miguel(update):
        await q.message.reply_text("🔒 Este comando es solo para el jefe.")
        return

    data = (q.data or "").split("|")
    if len(data) != 4 or data[0] != "vr":
        return
    _, tipo, valor, cuadrilla = data

    try:
        con = sqlite3.connect(DB_PATH, timeout=30)
        con.row_factory = sqlite3.Row

        dup = con.execute(
            "SELECT id,activo,accion,destino FROM vigia_reglas WHERE tipo=? AND valor=?",
            (tipo, valor)).fetchone()
        if dup:
            await q.edit_message_text(
                f"⚠️ Ya existe la regla `{dup['id']}`: {tipo} `{valor}` · "
                f"{dup['accion']}"
                + (f" → {dup['destino']}" if dup["destino"] else "")
                + ("" if dup["activo"] else " (inactiva)")
                + "\n\nBorrarla no se puede: use `/vigia desactivar <id>`",
                parse_mode="Markdown")
            con.close(); return

        cur = con.execute(
            "INSERT INTO vigia_reglas (tipo,valor,accion,destino,activo,creado_por,creado_en)"
            " VALUES (?,?,'asignar',?,1,?,strftime('%Y-%m-%d %H:%M:%S','now','localtime'))",
            (tipo, valor, cuadrilla, f"telegram:{q.message.chat.id}"))
        con.commit()
        nuevo_id = cur.lastrowid
        fech = con.execute(
            "SELECT creado_en FROM vigia_reglas WHERE id=?", (nuevo_id,)).fetchone()[0]
        con.close()

        await q.edit_message_text(
            f"✅ *Regla {nuevo_id} creada* — {fech}\n"
            f"{tipo} `{valor}` · asignar → *{cuadrilla}*\n\n"
            f"⏰ El vigía revisa cada hora (al :07).",
            parse_mode="Markdown")
        log(f"/vigia botón → id {nuevo_id}: {tipo} {valor} asignar {cuadrilla}")
    except Exception as e:
        log(f"❌ Error creación de regla por botón: {e}")
        try:
            await q.edit_message_text(f"❌ Error: {e}")
        except Exception:
            pass
