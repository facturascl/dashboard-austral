import os
import re
import json
import base64
import sqlite3
from datetime import datetime
import pandas as pd
import pdfplumber
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
import time
from googleapiclient.errors import HttpError

# Configuracion de rutas
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "data", "facturas.db")
OUTPUTS_DIR = os.path.join(BASE_DIR, "outputs")
TEMP_PDFS_DIR = os.path.join(BASE_DIR, "temp_pdfs")
TOKEN_PATH = os.path.join(BASE_DIR, "token.json")
PROCESSED_PATH = os.path.join(BASE_DIR, "processed_messages.json")
LAST_PROCESSED_PATH = os.path.join(BASE_DIR, "last_processed.txt")

ARCHIVO_LIBRERIA = os.path.join(BASE_DIR, "scripts", "libreria_austral.xlsx")
if not os.path.exists(ARCHIVO_LIBRERIA):
    ARCHIVO_LIBRERIA = os.path.join(BASE_DIR, "libreria_austral.xlsx")

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
GMAIL_QUERY = "from:tickets@australlens.com has:attachment filename:pdf"


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    os.makedirs(OUTPUTS_DIR, exist_ok=True)
    os.makedirs(TEMP_PDFS_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS facturas (
            numerofactura TEXT PRIMARY KEY,
            formato TEXT,
            fechaemision TEXT,
            subtotal REAL,
            iva REAL,
            total REAL,
            saldo REAL,
            cantidad_lineas INTEGER,
            archivo_origen TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS lineas_factura (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            numerofactura TEXT NOT NULL,
            linea_numero INTEGER,
            codigo TEXT,
            descripcion TEXT,
            cantidad REAL,
            precio_unitario REAL,
            descuento_porcentaje REAL,
            total_linea REAL,
            clasificacion_categoria TEXT,
            clasificacion_subcategoria TEXT,
            UNIQUE(numerofactura, linea_numero),
            FOREIGN KEY (numerofactura) REFERENCES facturas(numerofactura)
        )
    """)

    conn.commit()
    conn.close()


def get_gmail_service():
    if not os.path.exists(TOKEN_PATH):
        raise FileNotFoundError(
            f"No se encontro {TOKEN_PATH}. Ejecuta primero: python scripts/get_gmail_token.py"
        )
    creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(TOKEN_PATH, "w", encoding="utf-8") as token:
            token.write(creds.to_json())
    return build("gmail", "v1", credentials=creds)

def execute_con_reintento(request, max_reintentos=5):
    """Ejecuta una llamada a Gmail API con espera automatica si excede la cuota."""
    for intento in range(max_reintentos):
        try:
            return request.execute()
        except HttpError as e:
            if e.resp.status in (403, 429) and (
                "rateLimitExceeded" in str(e) or "userRateLimitExceeded" in str(e)
            ):
                espera = min(10 * (2 ** intento), 60)
                print(f"[CUOTA] Limite alcanzado. Esperando {espera}s antes de reintentar...")
                time.sleep(espera)
            else:
                raise
    raise RuntimeError("Se supero el maximo de reintentos por cuota de Gmail API.")

def cargar_processed_messages():
    if os.path.exists(PROCESSED_PATH):
        with open(PROCESSED_PATH, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def guardar_processed_messages(processed_set):
    with open(PROCESSED_PATH, "w", encoding="utf-8") as f:
        json.dump(sorted(list(processed_set)), f, indent=2)


def cargar_libreria(path):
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
    if not texto:
        return ""
    t = re.sub(r"\s+", " ", texto).strip()
    t = re.sub(r"\bLote\s*:.*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"Esf\.?\s*[:\-+]?\s*[0-9.,+\-]+\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"Cil\.?\s*[:\-+]?\s*[0-9.,+\-]*\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"Eje\.?\s*\d+\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"Add\.?\s*[0-9.,]+\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"^(N\d+\s+|\d{1,3}\s+)+", "", t, flags=re.IGNORECASE).strip()
    t = t.upper().replace("BALANCNE", "BALANCE").replace("NTALLA", "TALLA")
    return t


def clasificar_producto(desc_limpia, reglas):
    for r in reglas:
        if r["alias"] and r["alias"] in desc_limpia:
            return r["categoria"], r["subcategoria"], r["tipo"]
    for r in reglas:
        if r["producto"] and r["producto"] in desc_limpia:
            return r["categoria"], r["subcategoria"], r["tipo"]

    if "TALLA" in desc_limpia:
        if "BLUE BALANCE" in desc_limpia:
            return "Monofocal Tallado", "Fotocromatico", "Lente"
        if "ALTO INDICE" in desc_limpia:
            return "Monofocal Tallado", "Claro", "Lente"
        if "HEV TECH" in desc_limpia:
            return "Monofocal Tallado", "Filtro Luz Azul", "Lente"

    return "Otros", "Sin clasificacion", "Otro"


def parse_monto_cop(valor_str):
    if not valor_str:
        return 0.0
    limpio = re.sub(r"[^\d,]", "", str(valor_str)).replace(",", ".")
    try:
        return float(limpio) if limpio else 0.0
    except ValueError:
        return 0.0


def fecha_a_iso(fecha_ddmmyyyy):
    m = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", fecha_ddmmyyyy.strip())
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return fecha_ddmmyyyy


def extraer_texto_pagina_1(pdf_path):
    with pdfplumber.open(pdf_path) as pdf:
        return pdf.pages[0].extract_text() or ""


def procesar_prd(texto, nombre_archivo, reglas):
    m_num = re.search(r"(PRD)\s*[-:]?\s*(\d+)", texto, re.IGNORECASE)
    if m_num:
        num_doc = f"PRD{m_num.group(2)}"
    else:
        m_file = re.search(r"remision_\d+_\d+_(\d+)_", nombre_archivo)
        num_doc = f"PRD{m_file.group(1)}" if m_file else nombre_archivo

    m_fecha = re.search(r"FechaGeneracion:\s*(\d{2}/\d{2}/\d{4})", texto, re.IGNORECASE)
    fecha = fecha_a_iso(m_fecha.group(1)) if m_fecha else ""

    m_total = re.search(r"GRAN\s*TOTAL[\s\S]{0,120}?(\d{1,3}(?:\.\d{3})+)", texto, re.IGNORECASE)
    m_saldo = re.search(r"Saldo[\s\S]{0,120}?(\d{1,3}(?:\.\d{3})+)", texto, re.IGNORECASE)
    m_iva = re.search(r"\bIVA\s*:\s*([\d.]+)", texto, re.IGNORECASE)

    gran_total = parse_monto_cop(m_total.group(1)) if m_total else 0.0
    saldo = parse_monto_cop(m_saldo.group(1)) if m_saldo else gran_total
    iva = parse_monto_cop(m_iva.group(1)) if m_iva else 0.0

    lineas_extraidas = []
    bloque_items = texto.split("Unidades")[0]
    patron_item = re.compile(
        r"(\d{3,6})\s+(\d+)\s+([\d.]+)\s+(\d+)\s+([\d.]+)\s*\n([^\n]+)",
        re.MULTILINE,
    )
    linea_num = 1
    for m in patron_item.finditer(bloque_items):
        codigo, cant, v_unit, desc_pct, total_linea, raw_desc = m.groups()
        v_unit_num = parse_monto_cop(v_unit)
        total_num = parse_monto_cop(total_linea)
        desc_limpia = limpiar_descripcion(raw_desc)
        cat, subcat, tipo = clasificar_producto(desc_limpia, reglas)

        if tipo == "Servicio" and total_num == 0:
            continue

        lineas_extraidas.append({
            "numerofactura": num_doc,
            "linea_numero": linea_num,
            "codigo": codigo,
            "descripcion": desc_limpia,
            "cantidad": int(cant),
            "precio_unitario": v_unit_num,
            "descuento_porcentaje": float(desc_pct),
            "total_linea": total_num,
            "clasificacion_categoria": cat,
            "clasificacion_subcategoria": subcat,
        })
        linea_num += 1

    if gran_total == 0.0 and lineas_extraidas:
        gran_total = sum(item["total_linea"] for item in lineas_extraidas) + iva
        saldo = gran_total

    cabecera = {
        "numerofactura": num_doc,
        "formato": "PRD",
        "fechaemision": fecha,
        "subtotal": gran_total - iva,
        "iva": iva,
        "total": gran_total,
        "saldo": saldo,
        "cantidad_lineas": len(lineas_extraidas),
        "archivo_origen": nombre_archivo,
    }
    return cabecera, lineas_extraidas


def procesar_prlt(texto, nombre_archivo, reglas):
    m_num = re.search(r"(PRLT)\s*[-:]?\s*(\d+)", texto, re.IGNORECASE)
    if m_num:
        num_doc = f"PRLT{m_num.group(2)}"
    else:
        m_file = re.search(r"remision_\d+_\d+_(\d+)_", nombre_archivo)
        num_doc = f"PRLT{m_file.group(1)}" if m_file else nombre_archivo

    m_fecha = re.search(r"Sali[oó]\s+(\d{2}/\d{2}/\d{4})", texto, re.IGNORECASE)
    fecha = fecha_a_iso(m_fecha.group(1)) if m_fecha else ""

    m_total = re.search(r"TOTAL\s*\$?[\s\S]{0,60}?(\d{1,3}(?:\.\d{3})+)", texto, re.IGNORECASE)
    gran_total = parse_monto_cop(m_total.group(1)) if m_total else 0.0

    lineas_extraidas = []
    patron_ojo = re.compile(
        r"(LD|LI):\s*[^\n]+\n([^\n]+?)\s+([\d.]+)",
        re.IGNORECASE,
    )
    linea_num = 1
    for m in patron_ojo.finditer(texto):
        ojo, raw_desc, valor = m.groups()
        v_unit_num = parse_monto_cop(valor)
        desc_limpia = limpiar_descripcion(raw_desc)
        cat, subcat, tipo = clasificar_producto(desc_limpia, reglas)

        if tipo == "Servicio" and v_unit_num == 0:
            continue

        lineas_extraidas.append({
            "numerofactura": num_doc,
            "linea_numero": linea_num,
            "codigo": ojo.upper(),
            "descripcion": desc_limpia,
            "cantidad": 1,
            "precio_unitario": v_unit_num,
            "descuento_porcentaje": 0.0,
            "total_linea": v_unit_num,
            "clasificacion_categoria": cat,
            "clasificacion_subcategoria": subcat,
        })
        linea_num += 1

    if gran_total == 0.0 and lineas_extraidas:
        gran_total = sum(item["total_linea"] for item in lineas_extraidas)

    cabecera = {
        "numerofactura": num_doc,
        "formato": "PRLT",
        "fechaemision": fecha,
        "subtotal": gran_total,
        "iva": 0.0,
        "total": gran_total,
        "saldo": gran_total,
        "cantidad_lineas": len(lineas_extraidas),
        "archivo_origen": nombre_archivo,
    }
    return cabecera, lineas_extraidas


def guardar_en_bd(cabecera, lineas):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute("""
        INSERT OR IGNORE INTO facturas (
            numerofactura, formato, fechaemision, subtotal, iva, total, saldo,
            cantidad_lineas, archivo_origen
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        cabecera["numerofactura"],
        cabecera["formato"],
        cabecera["fechaemision"],
        cabecera["subtotal"],
        cabecera["iva"],
        cabecera["total"],
        cabecera["saldo"],
        cabecera["cantidad_lineas"],
        cabecera["archivo_origen"],
    ))

    for lin in lineas:
        cur.execute("""
            INSERT OR IGNORE INTO lineas_factura (
                numerofactura, linea_numero, codigo, descripcion, cantidad,
                precio_unitario, descuento_porcentaje, total_linea,
                clasificacion_categoria, clasificacion_subcategoria
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            lin["numerofactura"],
            lin["linea_numero"],
            lin["codigo"],
            lin["descripcion"],
            lin["cantidad"],
            lin["precio_unitario"],
            lin["descuento_porcentaje"],
            lin["total_linea"],
            lin["clasificacion_categoria"],
            lin["clasificacion_subcategoria"],
        ))

    conn.commit()
    conn.close()


def exportar_jsonl():
    conn = sqlite3.connect(DB_PATH)
    for tabla in ("facturas", "lineas_factura"):
        df = pd.read_sql_query(f"SELECT * FROM {tabla}", conn)
        out_path = os.path.join(OUTPUTS_DIR, f"{tabla}.jsonl")
        with open(out_path, "w", encoding="utf-8") as f:
            for record in df.to_dict(orient="records"):
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
    conn.close()


def iterar_partes(payload):
    """Recorre recursivamente las partes MIME del correo para encontrar adjuntos PDF."""
    if "parts" in payload:
        for p in payload["parts"]:
            yield from iterar_partes(p)
    else:
        yield payload


def main():
    init_db()
    reglas = cargar_libreria(ARCHIVO_LIBRERIA)
    processed = cargar_processed_messages()
    service = get_gmail_service()

    print(f"Buscando correos en Gmail con: {GMAIL_QUERY}")
    mensajes = []
    page_token = None
    while True:
        resp = service.users().messages().list(
            userId="me", q=GMAIL_QUERY, pageToken=page_token
        ).execute()
        mensajes.extend(resp.get("messages", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    nuevos = [m for m in mensajes if m["id"] not in processed]
    print(f"Total correos encontrados: {len(mensajes)} | Nuevos por procesar: {len(nuevos)}\n")

    pdfs_procesados = 0
    for idx, msg_meta in enumerate(nuevos, start=1):
        msg_id = msg_meta["id"]
        msg = execute_con_reintento(
            service.users().messages().get(userId="me", id=msg_id)
        )

        for part in iterar_partes(msg.get("payload", {})):
            filename = part.get("filename", "")
            if not filename.lower().endswith(".pdf"):
                continue

            att_id = part.get("body", {}).get("attachmentId")
            if not att_id:
                continue

            att = execute_con_reintento(
                service.users().messages().attachments().get(
                    userId="me", messageId=msg_id, id=att_id
                )
            )
            data = base64.urlsafe_b64decode(att["data"].encode("UTF-8"))
            pdf_path = os.path.join(TEMP_PDFS_DIR, filename)
            with open(pdf_path, "wb") as f:
                f.write(data)

            try:
                texto = extraer_texto_pagina_1(pdf_path)
                if "PRLT" in texto.upper():
                    cab, items = procesar_prlt(texto, filename, reglas)
                else:
                    cab, items = procesar_prd(texto, filename, reglas)

                guardar_en_bd(cab, items)
                pdfs_procesados += 1
                print(f"[{idx}/{len(nuevos)}] [OK] {cab['numerofactura']} | {cab['fechaemision']} | Total: {cab['total']:,.0f} | Lineas: {len(items)}")
            finally:
                if os.path.exists(pdf_path):
                    os.remove(pdf_path)

        processed.add(msg_id)
        # Guardar progreso cada 10 correos para no perder avances
        if idx % 10 == 0:
            guardar_processed_messages(processed)

        # Pausa breve para respetar la cuota por minuto de Gmail
        time.sleep(0.35)

    guardar_processed_messages(processed)
    with open(LAST_PROCESSED_PATH, "w", encoding="utf-8") as f:
        f.write(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    exportar_jsonl()

    conn = sqlite3.connect(DB_PATH)
    tot_fact = pd.read_sql_query("SELECT COUNT(*) as n, COALESCE(SUM(total), 0) as total FROM facturas", conn)
    tot_lin = pd.read_sql_query("SELECT COUNT(*) as n, COALESCE(SUM(total_linea), 0) as total FROM lineas_factura", conn)
    conn.close()

    print(f"\n--- RESUMEN FINAL ({pdfs_procesados} PDFs nuevos) ---")
    print(f"Facturas en BD: {int(tot_fact['n'][0])} | Suma total: {tot_fact['total'][0]:,.0f}")
    print(f"Lineas en BD:   {int(tot_lin['n'][0])} | Suma total: {tot_lin['total'][0]:,.0f}")


if __name__ == "__main__":
    main()