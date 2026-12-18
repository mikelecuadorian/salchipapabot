#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AFlow — buscar un trámite en la bandeja y mostrar su fila. SOLO LEE.

Uso:
  aflow_buscar_tramite.py --tramite 346052487
  aflow_buscar_tramite.py --tramite 346052487 --bandeja planificados
  aflow_buscar_tramite.py --cuenta 200045792492      # busca por cuenta contrato

MODO SEGURO: no selecciona, no planifica, no reasigna.

═══════════════════════════════════════════════════════════════════════════════
⚠️ POR QUÉ SE REESCRIBIÓ (2026-11-10)
La versión anterior devolvía "0 filas" incluso para trámites que SÍ existen
(verificado con un control). Dos bugs:

1. **Solo miraba «Por Planificar Med».** Todo trámite ya planificado (el caso
   normal: llevar días asignado a una cuadrilla) vive en «Planificados Med».
   Buscarlo en la bandeja equivocada da 0 filas SIEMPRE. Ahora, si no aparece en
   la primera bandeja, prueba la otra.

2. **No limpiaba el filtro PEGAJOSO del portal.** El portal es JSF: al volver a
   un nodo la grilla conserva el filtro anterior, y con 0 resultados queda una
   fila residual. Si escribes el número encima de un filtro pegado, no filtra.
   Ahora se hace `fill("") + Enter` antes de escribir el nuevo, como en
   `aflow_lote.filtrar_tramite()` (la ruta que sí funciona en producción).

3. **No validaba la fila.** Antes leía `tbody tr[0]` sin comprobar que fuera el
   trámite pedido → devolvía una fila ajena con el filtro pegado. Ahora se exige
   que el número aparezca EXACTO en alguna celda.

REGLA: si este script dice "no está", primero corre `--control` (busca un
trámite que sabes que existe en la bandeja). Si el control también da 0, el
problema es el script/portal, NO el trámite investigado.
═══════════════════════════════════════════════════════════════════════════════
"""
import argparse
import os
import sys

USER = os.environ.get("ACIIS_USER", "0927194159")
PASS = os.environ.get("ACIIS_PASS", "")
SHOTS = "/root/.hermes/scripts/tools/aflow_shots"
BANDEJAS = {"por_planificar": "Por Planificar Med", "planificados": "Planificados Med"}

from playwright.sync_api import sync_playwright


def limpiar_overlays(fr):
    return fr.evaluate("""()=>{
      let n=0;
      document.querySelectorAll('.lean-overlay,.modal-overlay').forEach(o=>{
        const r=o.getBoundingClientRect();
        if(r.width>0){ o.remove(); n++; }
      });
      document.querySelectorAll('.modal.open,.modal').forEach(m=>{
        const r=m.getBoundingClientRect();
        if(r.width>0 && r.height>0){ m.classList.remove('open'); m.style.display='none'; n++; }
      });
      return n;
    }""")


def ir_a_bandeja(fr, nombre):
    fr.evaluate("""(nombre)=>{
      document.querySelectorAll('span.title-nodo,div.collapsible-header,li').forEach(e=>{
        if((e.innerText||'').trim()===nombre){const r=e.getBoundingClientRect();
          if(r.width>0)e.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,
            view:window,clientX:r.left+r.width/2,clientY:r.top+r.height/2}));}});
    }""", nombre)
    fr.wait_for_timeout(8000)
    limpiar_overlays(fr)


def abrir_filtro(fr):
    """Abre el panel de filtro y devuelve el índice de la columna TRAMITE."""
    try:
        fr.locator('li.opc[op="filtrar"] > a').first.click(timeout=8000)
    except Exception:
        limpiar_overlays(fr)
        fr.wait_for_timeout(800)
        fr.locator('li.opc[op="filtrar"] > a').first.click(timeout=8000, force=True)
    fr.wait_for_timeout(2500)
    heads = fr.evaluate("""()=>{
      const tab=document.querySelector('table.tabBandeja'); if(!tab) return {ths:[]};
      const thead=tab.querySelector('thead');
      const ths=[...thead.children[0].querySelectorAll('th')].map(t=>(t.innerText||'').trim());
      return {ths};
    }""")
    idx = None
    for i, h in enumerate(heads["ths"]):
        if "TRAMI" in h.upper():
            idx = i
    return idx, heads["ths"]


def filtrar(fr, idx, valor):
    """Escribe el filtro LIMPIANDO antes, y devuelve las filas que coinciden."""
    loc = fr.locator(f'table.tabBandeja thead input[index-field="{idx}"]').first
    try:
        loc.wait_for(state="visible", timeout=8000)
    except Exception:
        # El filtro se colapsó al cambiar de bandeja (la grilla se recargó entre
        # abrir_filtro() y aquí). Reabrirlo en vez de abortar — mismo bug real
        # documentado en aflow_lote.filtrar_tramite() (2026-10-27).
        idx2, _ = abrir_filtro(fr)
        if idx2 is None:
            return None, "no se pudo reabrir el filtro de la grilla"
        idx = idx2
        loc = fr.locator(f'table.tabBandeja thead input[index-field="{idx}"]').first
        try:
            loc.wait_for(state="visible", timeout=10000)
        except Exception:
            return None, "campo de filtro no visible incluso tras reabrirlo"

    for _ in range(3):
        try:
            loc.click(timeout=6000)
            break
        except Exception:
            limpiar_overlays(fr)
            fr.wait_for_timeout(1000)
    else:
        return None, "no se pudo clicar el campo (overlay persistente)"

    # ⚠️ LIMPIAR el filtro pegado ANTES de escribir (bug del portal JSF).
    try:
        loc.fill("")
        loc.press("Enter")
        fr.wait_for_timeout(1500)
    except Exception:
        pass

    loc.fill(str(valor))
    fr.wait_for_timeout(400)
    loc.press("Enter")
    fr.wait_for_timeout(7000)

    filas = fr.evaluate("""()=>{const t=document.querySelector('table.tabBandeja');
      if(!t) return [];
      return [...t.querySelectorAll('tbody tr')]
        .filter(tr=>tr.querySelectorAll('td').length>3)
        .map(tr=>[...tr.querySelectorAll('td')].map(td=>(td.innerText||'').trim()));}""")
    pie = fr.evaluate("""()=>(document.body.innerText.match(/Mostrando[^\\n]*/)||[''])[0]""")
    # Validar: el valor pedido debe aparecer EXACTO en alguna celda.
    hits = [f for f in filas if any(str(valor) == c.strip() for c in f)]
    return {"filas": filas, "hits": hits, "pie": pie}, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tramite")
    ap.add_argument("--cuenta", help="cuenta contrato (busca en la columna CUEN)")
    ap.add_argument("--bandeja", choices=list(BANDEJAS), default=None,
                    help="forzar una bandeja; por defecto prueba las dos")
    a = ap.parse_args()
    if not a.tramite and not a.cuenta:
        print("❌ falta --tramite o --cuenta"); sys.exit(2)

    valor = a.tramite or a.cuenta
    col = "TRAMI" if a.tramite else "CUEN"
    orden = [a.bandeja] if a.bandeja else ["por_planificar", "planificados"]

    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
        ctx = b.new_context(locale="es-EC", viewport={"width": 1500, "height": 950})
        pg = ctx.new_page()
        pg.goto("https://amobile.altura.systems/aportal/",
                wait_until="domcontentloaded", timeout=60000)
        pg.wait_for_timeout(2000)
        pg.fill("#usuario", USER)
        pg.fill("#clave", PASS)
        pg.query_selector('button:has-text("INICIAR SESIÓN")').click(timeout=8000)
        # 17-dic-2026: el home tardó ~13s en pintar (cascarón de 1.6KB a los 5s).
        # Esperar a los grid-app en vez de sleep fijo (ver aflow_lote.py).
        try:
            pg.wait_for_selector("div.grid-app", timeout=45000)
        except Exception:
            pass
        pg.evaluate("""()=>{document.querySelectorAll('div.grid-app').forEach(e=>{
          const t=e.querySelector('.title');
          if(t&&/AFlow/i.test(t.innerText)){const r=e.getBoundingClientRect();
            e.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,view:window,
              clientX:r.left+r.width/2,clientY:r.top+r.height/2}));}});}""")
        pg.wait_for_timeout(8000)

        fr = None
        for _ in range(15):
            el = pg.query_selector("iframe")
            if el:
                fr = el.content_frame()
                if fr:
                    break
            pg.wait_for_timeout(2000)
        if fr is None:
            print("❌ iframe del portal no apareció tras 30s"); sys.exit(5)
        # 17-dic-2026: el iframe puede aparecer vacío y pintar los nodos ~5-9s
        # después. Esperar a que haya nodos antes de intentar ir a la bandeja.
        for _ in range(12):
            try:
                if fr.evaluate("()=>document.querySelectorAll('span.title-nodo,div.collapsible-header').length") > 0:
                    break
            except Exception:
                pass
            fr.wait_for_timeout(2500)
        fr.wait_for_timeout(1500)

        encontrado = False
        for nombre_corto in orden:
            nombre = BANDEJAS[nombre_corto]
            print(f"\n── {nombre} ──")
            ir_a_bandeja(fr, nombre)
            idx, ths = abrir_filtro(fr)
            if a.tramite:
                # localizar la columna por su nombre, no por un índice fijo
                idx = None
                for i, h in enumerate(ths):
                    if "TRAMI" in h.upper():
                        idx = i
                if idx is None:
                    print("   ⚠️ sin columna TRAMITE; usando 14 por defecto")
                    idx = 14
            else:
                idx = None
                for i, h in enumerate(ths):
                    if h.upper().startswith("CUEN"):
                        idx = i
                if idx is None:
                    print("   ⚠️ sin columna CUEN; abortando esta bandeja")
                    continue
            print(f"   columna {col} en índice {idx}")
            out, err = filtrar(fr, idx, valor)
            if err:
                print(f"   ⚠️ {err}")
                continue
            print(f"   {out['pie']}")
            if out["hits"]:
                encontrado = True
                print(f"   ✅ ENCONTRADO ({len(out['hits'])} fila/s)")
                for f in out["hits"]:
                    print("   " + " | ".join(x for x in f if x))
                pg.screenshot(path=f"{SHOTS}/buscar_{valor}.png")
                break
            print(f"   sin coincidencia aquí ({len(out['filas'])} fila/s visibles)")

        if not encontrado:
            print(f"\n❌ `{valor}` NO aparece en ninguna bandeja.")
            print("   Antes de concluir que no existe, valida el buscador con un")
            print("   trámite que sepas que SÍ está (ver --control en el docstring).")
        b.close()
        sys.exit(0 if encontrado else 1)


if __name__ == "__main__":
    main()
