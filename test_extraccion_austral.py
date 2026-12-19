import os
import re
import glob
import pandas as pd
import pdfplumber

# Rutas locales
CARPETA_PDFS = "Documentos"
ARCHIVO_LIBRERIA = "libreria_austral.xlsx"


def cargar_libreria(path):
    """Carga libreria_austral.xlsx y construye la lista de reglas de clasificacion."""
    df = pd.read_excel(path, sheet_name="Hoja1").fillna("")
    reglas = []
    for _, row in df.iterrows():
        alias = str(row["Alias_Remision"]).strip().upper()
        producto = str(row["Producto"]).strip().upper()
        tipo = str(row["Tipo"]).strip()
        if alias or producto:
            reglas.append({
                "alias": alias,
                "producto": producto,
                "categoria": str(row["Categoria"]).strip(),
                "subcategoria": str(row["Sub categoria"]).strip(),
                "tipo": tipo,
            })
    return reglas


def limpiar_descripcion(texto):
    """Elimina graduacion (Esf, Cil, eje, Add), sufijos Lote y ruido de columnas."""
    if not texto:
        return ""
    t = re.sub(r"\s+", " ", texto).strip()
    t = re.sub(r"\bLote\s*:.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"Esf\.?\s*[:\-+]?\s*[0-9.,+\-]+\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"Cil\.?\s*[:\-+]?\s*[0-9.,+\-]*\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"Eje\.?\s*\d+\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"Add\.?\s*[0-9.,]+\s*", "", t, flags=re.IGNORECASE)
    # Quitar prefijos ruidosos antes del nombre del lente (ej. "N0 0 ", "180 ")
    t = re.sub(r"^(N\d+\s+|\d{1,3}\s+)+", "", t, flags=re.IGNORECASE).strip()
    # Normalizar letras coladas por pdfplumber
    t = t.upper().replace("BALANCNE", "BALANCE").replace("NTALLA", "TALLA")
    return t


def clasificar_producto(desc_limpia, reglas):
    """Clasifica primero por alias/producto y agrega respaldo por palabras clave."""
    for r in reglas:
        if r["alias"] and r["alias"] in desc_limpia:
            return r["categoria"], r["subcategoria"], r["tipo"]
    for r in reglas:
        if r["producto"] and r["producto"] in desc_limpia:
            return r["categoria"], r["subcategoria"], r["tipo"]

    # Respaldo para variantes talladas (PRLT)
    if "TALLA" in desc_limpia:
        if "BLUE BALANCE" in desc_limpia:
            return "Monofocal Tallado", "Fotocromatico", "Lente"
        if "ALTO INDICE" in desc_limpia:
            return "Monofocal Tallado", "Claro", "Lente"
        if "HEV TECH" in desc_limpia:
            return "Monofocal Tallado", "Filtro Luz Azul", "Lente"

    return "Otros", "Sin clasificacion", "Otro"


def parse_monto_cop(valor_str):
    """Convierte '30.800' o '15.400' a entero/float."""
    if not valor_str:
        return 0.0
    limpio = re.sub(r"[^\d,]", "", str(valor_str)).replace(",", ".")
    try:
        return float(limpio) if limpio else 0.0
    except ValueError:
        return 0.0


def extraer_texto_pagina_1(pdf_path):
    """Lee unicamente la pagina 1 (ORIGINAL) para evitar duplicar con COPIA."""
    with pdfplumber.open(pdf_path) as pdf:
        return pdf.pages[0].extract_text() or ""


def procesar_prd(texto, nombre_archivo, reglas):
    """Extrae cabecera y lineas de remisiones tipo PRD (Terminados)."""
    # 1. Numero de documento (busca PRD en el texto; si no, lo saca del nombre del archivo)
    m_num = re.search(r"(PRD)\s*[-:]?\s*(\d+)", texto, re.IGNORECASE)
    if m_num:
        num_doc = f"PRD{m_num.group(2)}"
    else:
        m_file = re.search(r"remision_\d+_\d+_(\d+)_", nombre_archivo)
        num_doc = f"PRD{m_file.group(1)}" if m_file else nombre_archivo

    # 2. Fecha de generacion (solo DD/MM/YYYY, sin hora)
    m_fecha = re.search(r"FechaGeneracion:\s*(\d{2}/\d{2}/\d{4})", texto, re.IGNORECASE)
    fecha = m_fecha.group(1) if m_fecha else ""

    # 3. Totales (permite saltos de linea entre la etiqueta y el numero)
    m_total = re.search(r"GRAN\s*TOTAL[\s\S]{0,120}?(\d{1,3}(?:\.\d{3})+)", texto, re.IGNORECASE)
    m_saldo = re.search(r"Saldo[\s\S]{0,120}?(\d{1,3}(?:\.\d{3})+)", texto, re.IGNORECASE)
    m_iva = re.search(r"\bIVA\s*:\s*([\d.]+)", texto, re.IGNORECASE)

    gran_total = parse_monto_cop(m_total.group(1)) if m_total else 0.0
    saldo = parse_monto_cop(m_saldo.group(1)) if m_saldo else gran_total
    iva = parse_monto_cop(m_iva.group(1)) if m_iva else 0.0

    # 4. Extraer lineas de producto entre el encabezado y "Unidades"
    lineas_extraidas = []
    bloque_items = texto.split("Unidades")[0]
    patron_item = re.compile(
        r"(\d{3,6})\s+(\d+)\s+([\d.]+)\s+(\d+)\s+([\d.]+)\s*\n([^\n]+)",
        re.MULTILINE,
    )
    for m in patron_item.finditer(bloque_items):
        codigo, cant, v_unit, desc_pct, total_linea, raw_desc = m.groups()
        v_unit_num = parse_monto_cop(v_unit)
        total_num = parse_monto_cop(total_linea)
        desc_limpia = limpiar_descripcion(raw_desc)
        cat, subcat, tipo = clasificar_producto(desc_limpia, reglas)

        # Excluir servicios con valor 0
        if tipo == "Servicio" and total_num == 0:
            continue

        lineas_extraidas.append({
            "archivo": nombre_archivo,
            "formato": "PRD",
            "numero_doc": num_doc,
            "fecha": fecha,
            "codigo": codigo,
            "descripcion_limpia": desc_limpia,
            "cantidad": int(cant),
            "v_unitario": v_unit_num,
            "descuento_pct": float(desc_pct),
            "total_linea": total_num,
            "categoria": cat,
            "subcategoria": subcat,
        })

    if gran_total == 0.0 and lineas_extraidas:
        gran_total = sum(item["total_linea"] for item in lineas_extraidas) + iva
        saldo = gran_total

    cabecera = {
        "archivo": nombre_archivo,
        "formato": "PRD",
        "numero_doc": num_doc,
        "fecha": fecha,
        "iva": iva,
        "gran_total": gran_total,
        "saldo": saldo,
        "lineas_validas": len(lineas_extraidas),
    }
    return cabecera, lineas_extraidas


def procesar_prlt(texto, nombre_archivo, reglas):
    """Extrae cabecera y lineas de remisiones tipo PRLT (Talla / Laboratorio)."""
    # 1. Numero de documento (busca PRLT en el texto; si no, lo saca del nombre del archivo)
    m_num = re.search(r"(PRLT)\s*[-:]?\s*(\d+)", texto, re.IGNORECASE)
    if m_num:
        num_doc = f"PRLT{m_num.group(2)}"
    else:
        m_file = re.search(r"remision_\d+_\d+_(\d+)_", nombre_archivo)
        num_doc = f"PRLT{m_file.group(1)}" if m_file else nombre_archivo

    # 2. Fecha de salida (solo DD/MM/YYYY, sin hora)
    m_fecha = re.search(r"Sali[oó]\s+(\d{2}/\d{2}/\d{4})", texto, re.IGNORECASE)
    fecha = m_fecha.group(1) if m_fecha else ""

    # 3. Total (permite saltos de linea entre TOTAL $ y el monto)
    m_total = re.search(r"TOTAL\s*\$?[\s\S]{0,40}?(\d{1,3}(?:\.\d{3})+)", texto, re.IGNORECASE)
    gran_total = parse_monto_cop(m_total.group(1)) if m_total else 0.0

    # 4. Lineas LD / LI
    lineas_extraidas = []
    patron_ojo = re.compile(
        r"(LD|LI):\s*[^\n]+\n([^\n]+?)\s+([\d.]+)",
        re.IGNORECASE,
    )
    for m in patron_ojo.finditer(texto):
        ojo, raw_desc, valor = m.groups()
        v_unit_num = parse_monto_cop(valor)
        desc_limpia = limpiar_descripcion(raw_desc)
        cat, subcat, tipo = clasificar_producto(desc_limpia, reglas)

        if tipo == "Servicio" and v_unit_num == 0:
            continue

        lineas_extraidas.append({
            "archivo": nombre_archivo,
            "formato": "PRLT",
            "numero_doc": num_doc,
            "fecha": fecha,
            "codigo": ojo.upper(),
            "descripcion_limpia": desc_limpia,
            "cantidad": 1,
            "v_unitario": v_unit_num,
            "descuento_pct": 0.0,
            "total_linea": v_unit_num,
            "categoria": cat,
            "subcategoria": subcat,
        })

    cabecera = {
        "archivo": nombre_archivo,
        "formato": "PRLT",
        "numero_doc": num_doc,
        "fecha": fecha,
        "iva": 0.0,
        "gran_total": gran_total,
        "saldo": gran_total,
        "lineas_validas": len(lineas_extraidas),
    }
    return cabecera, lineas_extraidas


def main():
    reglas = cargar_libreria(ARCHIVO_LIBRERIA)
    pdfs = sorted(glob.glob(os.path.join(CARPETA_PDFS, "*.pdf")))
    print(f"Encontrados {len(pdfs)} PDFs en '{CARPETA_PDFS}/'.\n")

    docs_vistos = set()
    cabeceras = []
    lineas = []

    for pdf_path in pdfs:
        nombre = os.path.basename(pdf_path)
        texto = extraer_texto_pagina_1(pdf_path)

        if "PRLT" in texto.upper():
            cab, items = procesar_prlt(texto, nombre, reglas)
        else:
            cab, items = procesar_prd(texto, nombre, reglas)

        # Deduplicacion por numero de documento
        if cab["numero_doc"] in docs_vistos:
            print(f"[OMITIDO DUPLICADO] {nombre} -> {cab['numero_doc']}")
            continue

        docs_vistos.add(cab["numero_doc"])
        cabeceras.append(cab)
        lineas.extend(items)
        print(f"[OK] {cab['formato']} | {cab['numero_doc']} | Fecha: {cab['fecha']} | "
              f"Total: {cab['gran_total']:,.0f} | Lineas lente: {cab['lineas_validas']}")

    df_cab = pd.DataFrame(cabeceras)
    df_lin = pd.DataFrame(lineas)

    print("\n--- RESUMEN LINEAS CLASIFICADAS ---")
    if not df_lin.empty:
        print(df_lin[["numero_doc", "fecha", "descripcion_limpia", "cantidad", "v_unitario", "total_linea", "categoria", "subcategoria"]].to_string(index=False))
        print(f"\nSuma total de lineas: {df_lin['total_linea'].sum():,.0f}")
        print(f"Suma GRAN TOTAL cabeceras: {df_cab['gran_total'].sum():,.0f}")
    else:
        print("No se extrajeron lineas. Revisar el texto crudo de un PDF con pdfplumber.")


if __name__ == "__main__":
    main()