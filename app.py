# ============================================================================
# DASHBOARD AUSTRAL LENS - LANDING PAGE (SPA VERSION)
# Misma visual y estructura que dashboard-rodenstock/app.py
# ============================================================================

import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
import sqlite3
from datetime import datetime
import os
import io

st.set_page_config(page_title="Dashboard Austral Lens", page_icon="📊", layout="wide")

# ============================================================================
# CONFIGURACIÓN DE BASE DE DATOS
# ============================================================================

DB_PATH = "data/facturas.db"

if not os.path.exists(DB_PATH):
    st.error(f"❌ Base de datos no encontrada en: {DB_PATH}")
    st.info("📁 Archivos en directorio actual: " + ", ".join(os.listdir(".")))
    st.stop()
else:
    file_size = os.path.getsize(DB_PATH)


@st.cache_resource
def get_db_connection():
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row

        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as total FROM facturas")
        total_facturas = cursor.fetchone()[0]

        if total_facturas == 0:
            st.error("⚠️ La base de datos está vacía")

        return conn
    except Exception as e:
        st.error(f"❌ Error BD: {e}")
        return None


conn = get_db_connection()
if conn is None:
    st.stop()


def tabla_existe(nombre_tabla):
    cur = conn.cursor()
    cur.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (nombre_tabla,),
    )
    return cur.fetchone() is not None


# ============================================================
# SIDEBAR - FILTROS PRINCIPALES
# ============================================================
st.sidebar.title("🔧 Filtros")

try:
    anos_query = """
        SELECT DISTINCT CAST(STRFTIME('%Y', fechaemision) AS INTEGER) as ano
        FROM facturas
        WHERE fechaemision IS NOT NULL AND TRIM(fechaemision) != ''
        ORDER BY ano DESC
    """
    anos_df = pd.read_sql_query(anos_query, conn)
    # Eliminar cualquier NaN que SQLite devuelva si una fecha no tiene formato YYYY-MM-DD
    anos_disponibles = sorted(
        anos_df['ano'].dropna().astype(int).unique().tolist(),
        reverse=True
    ) if not anos_df.empty else [2026]

    if not anos_disponibles:
        anos_disponibles = [2026]

    ano_actual = st.sidebar.selectbox("📅 Año Actual", anos_disponibles, index=0, key="ano_actual")

except Exception as e:
    st.error(f"Error al cargar años: {e}")
    st.stop()

st.sidebar.divider()
st.sidebar.subheader("🧭 Navegación Rápida")
st.sidebar.markdown("""
Salta a cualquier sección:
- [📊 Comparativa](#comparacion-anual)
- [🏷️ Desglose](#desglose-subcategorias)
- [📈 Evolución](#evolucion-mensual)
- [📋 Notas de Crédito](#notas-de-credito)
- [📥 Exportar Datos](#exportacion-datos)
""")

st.sidebar.divider()
st.sidebar.subheader("⚙️ Mantenimiento")
if st.sidebar.button("🔄 Actualizar Datos", key="btn_refresh", help="Fuerza recarga de la BD", use_container_width=True):
    st.cache_resource.clear()
    st.cache_data.clear()
    st.rerun()

# ============================================================
# FUNCIONES DE CONSULTA - FACTURAS / REMISIONES
# ============================================================

@st.cache_data(ttl=300)
def get_comparativa_12_meses(ano):
    """Comparativa de 12 meses: cantidad de remisiones + línea de dinero."""
    query = f"""
    SELECT
        CAST(STRFTIME('%m', fechaemision) AS INTEGER) as mes,
        COUNT(DISTINCT numerofactura) as cantidad_facturas,
        CAST(SUM(COALESCE(subtotal, 0) + COALESCE(iva, 0)) AS INTEGER) as total_dinero
    FROM facturas
    WHERE CAST(STRFTIME('%Y', fechaemision) AS INTEGER) = {int(ano)}
    AND fechaemision IS NOT NULL
    GROUP BY mes
    ORDER BY mes
    """
    return pd.read_sql_query(query, conn)


@st.cache_data(ttl=300)
def get_subcategorias_completo_mes(ano, mes):
    """Desglose por subcategoría - una remisión = una sola vez por categoría."""
    query = f"""
    WITH facturas_clasif AS (
      SELECT
        f.numerofactura,
        CAST(STRFTIME('%Y', f.fechaemision) AS INTEGER) AS ano,
        CAST(STRFTIME('%m', f.fechaemision) AS INTEGER) AS mes,
        CASE
          WHEN lf.clasificacion_categoria IS NULL
               OR lf.clasificacion_categoria = 'Sin clasificacion'
               OR TRIM(lf.clasificacion_categoria) = ''
            THEN 'Otros'
          ELSE lf.clasificacion_categoria
        END AS categoria,
        COALESCE(lf.clasificacion_subcategoria, '') AS subcategoria,
        COALESCE(f.subtotal, 0) + COALESCE(f.iva, 0) AS total_factura
      FROM lineas_factura lf
      INNER JOIN facturas f ON lf.numerofactura = f.numerofactura
      WHERE f.fechaemision IS NOT NULL
    ),
    facturas_unicas AS (
      SELECT
        numerofactura,
        ano,
        mes,
        categoria,
        MIN(subcategoria) AS subcategoria,
        MAX(total_factura) AS total_factura
      FROM facturas_clasif
      GROUP BY numerofactura, ano, mes, categoria
    ),
    resumen_categorias AS (
      SELECT
        ano,
        mes,
        categoria,
        subcategoria,
        COUNT(*) AS cantidad_trabajos,
        SUM(total_factura) AS total_dinero,
        AVG(total_factura) AS promedio_trabajo
      FROM facturas_unicas
      WHERE ano = {int(ano)} AND mes = {int(mes)}
      GROUP BY categoria, subcategoria
    ),
    totales_mes AS (
      SELECT
        SUM(total_dinero) AS total_mes,
        SUM(cantidad_trabajos) AS total_trabajos
      FROM resumen_categorias
    )
    SELECT
      rc.categoria,
      rc.subcategoria,
      rc.cantidad_trabajos AS cantidad,
      CAST(rc.total_dinero AS INTEGER) AS costo,
      CAST(rc.promedio_trabajo AS INTEGER) AS promedio,
      ROUND((rc.total_dinero / NULLIF(tm.total_mes, 0)) * 100, 2) AS pct
    FROM resumen_categorias rc
    CROSS JOIN totales_mes tm
    ORDER BY rc.total_dinero DESC
    """
    return pd.read_sql_query(query, conn)


@st.cache_data(ttl=300)
def get_evolucion_categorias_ano(ano):
    """Evolución mensual de categorías de Austral a lo largo del año."""
    query = f"""
    WITH facturas_clasif AS (
      SELECT
        f.numerofactura,
        CAST(STRFTIME('%Y', f.fechaemision) AS INTEGER) AS ano,
        CAST(STRFTIME('%m', f.fechaemision) AS INTEGER) AS mes,
        CASE
          WHEN lf.clasificacion_categoria IS NULL
               OR lf.clasificacion_categoria = 'Sin clasificacion'
               OR TRIM(lf.clasificacion_categoria) = ''
            THEN 'Otros'
          ELSE lf.clasificacion_categoria
        END AS categoria,
        COALESCE(f.subtotal, 0) + COALESCE(f.iva, 0) AS total_factura
      FROM lineas_factura lf
      INNER JOIN facturas f ON lf.numerofactura = f.numerofactura
      WHERE f.fechaemision IS NOT NULL
    ),
    facturas_unicas AS (
      SELECT
        numerofactura,
        ano,
        mes,
        categoria,
        MAX(total_factura) AS total_factura
      FROM facturas_clasif
      GROUP BY numerofactura, ano, mes, categoria
    )
    SELECT
      mes,
      categoria,
      COUNT(DISTINCT numerofactura) as cantidad,
      CAST(SUM(total_factura) AS INTEGER) as total_mes,
      CAST(AVG(total_factura) AS INTEGER) as promedio_mes
    FROM facturas_unicas
    WHERE ano = {int(ano)}
    GROUP BY mes, categoria
    ORDER BY mes, categoria
    """
    return pd.read_sql_query(query, conn)


@st.cache_data(ttl=300)
def get_evolucion_subcategorias_ano(ano):
    """Evolución mensual de subcategorías a lo largo del año."""
    query = f"""
    WITH facturas_clasif AS (
      SELECT
        f.numerofactura,
        CAST(STRFTIME('%Y', f.fechaemision) AS INTEGER) AS ano,
        CAST(STRFTIME('%m', f.fechaemision) AS INTEGER) AS mes,
        CASE
          WHEN lf.clasificacion_categoria IS NULL
               OR lf.clasificacion_categoria = 'Sin clasificacion'
               OR TRIM(lf.clasificacion_categoria) = ''
            THEN 'Otros'
          ELSE lf.clasificacion_categoria
        END AS categoria,
        COALESCE(lf.clasificacion_subcategoria, '') AS subcategoria,
        COALESCE(f.subtotal, 0) + COALESCE(f.iva, 0) AS total_factura
      FROM lineas_factura lf
      INNER JOIN facturas f ON lf.numerofactura = f.numerofactura
      WHERE f.fechaemision IS NOT NULL
    ),
    facturas_unicas AS (
      SELECT
        numerofactura,
        ano,
        mes,
        categoria,
        MIN(subcategoria) AS subcategoria,
        MAX(total_factura) AS total_factura
      FROM facturas_clasif
      GROUP BY numerofactura, ano, mes, categoria
    )
    SELECT
      mes,
      categoria || ' - ' || subcategoria as label,
      COUNT(DISTINCT numerofactura) as cantidad,
      CAST(SUM(total_factura) AS INTEGER) as total_mes,
      CAST(AVG(total_factura) AS INTEGER) as promedio_mes
    FROM facturas_unicas
    WHERE ano = {int(ano)}
    GROUP BY mes, label
    ORDER BY mes, label
    """
    return pd.read_sql_query(query, conn)


# ============================================================
# FUNCIONES DE CONSULTA - NOTAS DE CRÉDITO (SI EXISTEN)
# ============================================================

@st.cache_data(ttl=300)
def get_notas_credito_12_meses(ano):
    if not tabla_existe("notascredito"):
        return pd.DataFrame()
    query = f"""
    SELECT
        CAST(STRFTIME('%m', fechaemision) AS INTEGER) as mes,
        COUNT(DISTINCT numeronota) as cantidad_notas,
        CAST(SUM(total + iva) AS INTEGER) as total_dinero
    FROM notascredito
    WHERE CAST(STRFTIME('%Y', fechaemision) AS INTEGER) = {int(ano)}
    AND fechaemision IS NOT NULL
    GROUP BY mes
    ORDER BY mes
    """
    return pd.read_sql_query(query, conn)


@st.cache_data(ttl=300)
def get_notas_credito_categorias_mes(ano, mes):
    if not (tabla_existe("notascredito") and tabla_existe("lineas_notas")):
        return pd.DataFrame()
    query = f"""
    WITH notas_clasif AS (
      SELECT
        nc.numeronota,
        CAST(STRFTIME('%Y', nc.fechaemision) AS INTEGER) AS ano,
        CAST(STRFTIME('%m', nc.fechaemision) AS INTEGER) AS mes,
        CASE
          WHEN ln.clasificacion_categoria IS NULL
               OR ln.clasificacion_categoria = 'Sin clasificacion'
               OR TRIM(ln.clasificacion_categoria) = ''
            THEN 'Otros'
          ELSE ln.clasificacion_categoria
        END AS categoria,
        COALESCE(ln.clasificacion_subcategoria, '') AS subcategoria,
        COALESCE(nc.total, 0) + COALESCE(nc.iva, 0) AS total_nota
      FROM lineas_notas ln
      INNER JOIN notascredito nc ON ln.numeronota = nc.numeronota
      WHERE nc.fechaemision IS NOT NULL
    ),
    notas_unicas AS (
      SELECT
        numeronota,
        ano,
        mes,
        categoria,
        MIN(subcategoria) AS subcategoria,
        MAX(total_nota) AS total_nota
      FROM notas_clasif
      GROUP BY numeronota, ano, mes, categoria
    ),
    resumen_categorias AS (
      SELECT
        ano,
        mes,
        categoria,
        subcategoria,
        COUNT(*) AS cantidad_notas,
        GROUP_CONCAT(numeronota, ', ') AS numeros_nota,
        SUM(total_nota) AS total_dinero,
        AVG(total_nota) AS promedio_nota
      FROM notas_unicas
      WHERE ano = {int(ano)} AND mes = {int(mes)}
      GROUP BY categoria, subcategoria
    ),
    totales_mes AS (
      SELECT
        SUM(total_dinero) AS total_mes,
        SUM(cantidad_notas) AS total_notas
      FROM resumen_categorias
    )
    SELECT
      rc.categoria,
      rc.subcategoria,
      rc.cantidad_notas AS cantidad,
      rc.numeros_nota,
      CAST(rc.total_dinero AS INTEGER) AS costo,
      CAST(rc.promedio_nota AS INTEGER) AS promedio,
      ROUND((rc.total_dinero / NULLIF(tm.total_mes, 0)) * 100, 2) AS pct
    FROM resumen_categorias rc
    CROSS JOIN totales_mes tm
    ORDER BY rc.total_dinero DESC
    """
    return pd.read_sql_query(query, conn)


@st.cache_data(ttl=300)
def get_export_data_facturas():
    """Obtiene todos los datos de remisiones/facturas de Austral y sus líneas."""
    query = """
    SELECT
        f.numerofactura AS [Número Factura],
        f.formato AS [Formato],
        f.fechaemision AS [Fecha Emisión],
        CAST(f.subtotal AS INTEGER) AS [Factura Subtotal],
        CAST(f.iva AS INTEGER) AS [Factura IVA],
        CAST(f.total AS INTEGER) AS [Factura Total],
        CAST(f.saldo AS INTEGER) AS [Saldo],
        lf.linea_numero AS [Línea Nº],
        lf.codigo AS [Código],
        lf.descripcion AS [Descripción],
        CAST(lf.cantidad AS INTEGER) AS [Cantidad],
        CAST(lf.precio_unitario AS INTEGER) AS [Precio Unitario],
        lf.descuento_porcentaje AS [Línea Descuento (%)],
        CAST(lf.total_linea AS INTEGER) AS [Total Línea],
        CASE
          WHEN lf.clasificacion_categoria IS NULL
               OR lf.clasificacion_categoria = 'Sin clasificacion'
               OR TRIM(lf.clasificacion_categoria) = ''
            THEN 'Otros'
          ELSE lf.clasificacion_categoria
        END AS [Categoría],
        COALESCE(lf.clasificacion_subcategoria, '') AS [Subcategoría]
    FROM lineas_factura lf
    INNER JOIN facturas f ON lf.numerofactura = f.numerofactura
    ORDER BY f.fechaemision DESC, f.numerofactura DESC, lf.linea_numero ASC
    """
    return pd.read_sql_query(query, conn)


@st.cache_data(ttl=300)
def get_export_data_notas():
    if not (tabla_existe("notascredito") and tabla_existe("lineas_notas")):
        return pd.DataFrame()
    query = """
    SELECT
        nc.numeronota AS [Número Nota],
        nc.fechaemision AS [Fecha Emisión],
        CAST(nc.subtotal AS INTEGER) AS [Nota Subtotal],
        CAST(nc.descuento_pesos AS INTEGER) AS [Nota Descuento ($)],
        CAST(nc.valorneto AS INTEGER) AS [Nota Valor Neto],
        CAST(nc.iva AS INTEGER) AS [Nota IVA],
        CAST(nc.total AS INTEGER) AS [Nota Total],
        ln.linea_numero AS [Línea Nº],
        ln.descripcion AS [Descripción],
        CAST(ln.cantidad AS INTEGER) AS [Cantidad],
        CAST(ln.precio_unitario AS INTEGER) AS [Precio Unitario],
        ln.descuento_pesos_porcentaje AS [Línea Descuento (%)],
        CAST(ln.total_linea AS INTEGER) AS [Total Línea],
        CASE
          WHEN ln.clasificacion_categoria IS NULL
               OR ln.clasificacion_categoria = 'Sin clasificacion'
               OR TRIM(ln.clasificacion_categoria) = ''
            THEN 'Otros'
          ELSE ln.clasificacion_categoria
        END AS [Categoría],
        COALESCE(ln.clasificacion_subcategoria, '') AS [Subcategoría]
    FROM lineas_notas ln
    INNER JOIN notascredito nc ON ln.numeronota = nc.numeronota
    ORDER BY nc.fechaemision DESC, nc.numeronota DESC, ln.linea_numero ASC
    """
    return pd.read_sql_query(query, conn)


# ============================================================
# CONSTANTES
# ============================================================
meses_nombres = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun',
                 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']

# ============================================================
# SECCIÓN 1: COMPARATIVA ANUAL (12 MESES)
# ============================================================
st.header("📊 Comparativa de Años", anchor="comparacion-anual")

st.subheader(f"📅 Año {ano_actual} - Vista Actual")

df_comp_actual = get_comparativa_12_meses(ano_actual)
df_comp_actual_full = pd.DataFrame({'mes': range(1, 13)})
df_comp_actual_full = df_comp_actual_full.merge(df_comp_actual, on='mes', how='left').fillna(0)
df_comp_actual_full['cantidad_facturas'] = df_comp_actual_full['cantidad_facturas'].astype(int)
df_comp_actual_full['total_dinero'] = df_comp_actual_full['total_dinero'].astype(int)
df_comp_actual_full['promedio'] = (
    df_comp_actual_full['total_dinero'] /
    df_comp_actual_full['cantidad_facturas'].replace(0, 1)
).fillna(0).astype(int)

fig_actual = go.Figure()
fig_actual.add_trace(go.Bar(
    x=[meses_nombres[i-1] for i in df_comp_actual_full['mes']],
    y=df_comp_actual_full['cantidad_facturas'],
    name='Cantidad de Facturas',
    yaxis='y1',
    marker=dict(color='rgba(0, 118, 168, 0.7)'),
    hovertemplate='<b>%{x}</b><br>Facturas: %{y:,.0f}<extra></extra>'
))
fig_actual.add_trace(go.Scatter(
    x=[meses_nombres[i-1] for i in df_comp_actual_full['mes']],
    y=df_comp_actual_full['total_dinero'],
    name='Total en Dinero ($)',
    yaxis='y2',
    mode='lines+markers',
    line=dict(color='#FF6B6B', width=3),
    marker=dict(size=10),
    hovertemplate='<b>%{x}</b><br>Total: $%{y:,.0f}<extra></extra>'
))
fig_actual.add_trace(go.Scatter(
    x=[meses_nombres[i-1] for i in df_comp_actual_full['mes']],
    y=df_comp_actual_full['promedio'],
    name='Promedio Mensual por Factura ($)',
    yaxis='y2',
    mode='lines',
    line=dict(color='rgba(0,0,0,0.6)', width=2, dash='dash'),
    hovertemplate='<b>%{x}</b><br>Promedio: $%{y:,.0f}<extra></extra>'
))
fig_actual.update_layout(
    xaxis_title="Mes",
    yaxis=dict(title="Cantidad de Facturas", side='left'),
    yaxis2=dict(title="Total / Promedio ($ COP)", overlaying='y', side='right'),
    hovermode='x unified',
    height=400,
    showlegend=True
)
st.plotly_chart(fig_actual, use_container_width=True)

tabla_actual = df_comp_actual_full.copy()
tabla_actual['mes_nombre'] = [meses_nombres[i-1] for i in tabla_actual['mes']]
tabla_actual['cantidad_facturas_fmt'] = tabla_actual['cantidad_facturas'].apply(lambda x: f"{int(x):,}")
tabla_actual['total_dinero_fmt'] = tabla_actual['total_dinero'].apply(lambda x: f"${int(x):,}")
tabla_actual['promedio_fmt'] = tabla_actual['promedio'].apply(lambda x: f"${int(x):,}")
st.dataframe(
    tabla_actual[['mes_nombre', 'cantidad_facturas_fmt', 'total_dinero_fmt', 'promedio_fmt']],
    use_container_width=True,
    hide_index=True,
    column_config={
        "mes_nombre": st.column_config.TextColumn("Mes", width=80),
        "cantidad_facturas_fmt": st.column_config.TextColumn("Facturas", width=100),
        "total_dinero_fmt": st.column_config.TextColumn("Total ($)", width=130),
        "promedio_fmt": st.column_config.TextColumn("Promedio/Factura ($)", width=150),
    }
)

# COMPARATIVA ENTRE AÑOS
st.divider()
st.subheader("🔄 Comparativa entre Años (Lado a Lado)")

col_ano1, col_ano2 = st.columns(2)
with col_ano1:
    ano_comp1 = st.selectbox("📅 Año 1", anos_disponibles, index=0, key="ano_comp1")
with col_ano2:
    ano_comp2 = st.selectbox("📅 Año 2", anos_disponibles,
                             index=min(1, len(anos_disponibles)-1), key="ano_comp2")

df_comp1 = get_comparativa_12_meses(ano_comp1)
df_comp1_full = pd.DataFrame({'mes': range(1, 13)})
df_comp1_full = df_comp1_full.merge(df_comp1, on='mes', how='left').fillna(0)
df_comp1_full['cantidad_facturas'] = df_comp1_full['cantidad_facturas'].astype(int)
df_comp1_full['total_dinero'] = df_comp1_full['total_dinero'].astype(int)
df_comp1_full['promedio'] = (
    df_comp1_full['total_dinero'] /
    df_comp1_full['cantidad_facturas'].replace(0, 1)
).fillna(0).astype(int)

df_comp2 = get_comparativa_12_meses(ano_comp2) if ano_comp1 != ano_comp2 else pd.DataFrame()
if not df_comp2.empty:
    df_comp2_full = pd.DataFrame({'mes': range(1, 13)})
    df_comp2_full = df_comp2_full.merge(df_comp2, on='mes', how='left').fillna(0)
    df_comp2_full['cantidad_facturas'] = df_comp2_full['cantidad_facturas'].astype(int)
    df_comp2_full['total_dinero'] = df_comp2_full['total_dinero'].astype(int)
    df_comp2_full['promedio'] = (
        df_comp2_full['total_dinero'] /
        df_comp2_full['cantidad_facturas'].replace(0, 1)
    ).fillna(0).astype(int)

col_graf1, col_graf2 = st.columns(2)

with col_graf1:
    st.subheader(f"Año {ano_comp1}")
    fig1 = go.Figure()
    fig1.add_trace(go.Bar(
        x=[meses_nombres[i-1] for i in df_comp1_full['mes']],
        y=df_comp1_full['cantidad_facturas'],
        name='Cantidad',
        yaxis='y1',
        marker=dict(color='rgba(0, 118, 168, 0.7)'),
        hovertemplate='<b>%{x}</b><br>Facturas: %{y:,.0f}<extra></extra>'
    ))
    fig1.add_trace(go.Scatter(
        x=[meses_nombres[i-1] for i in df_comp1_full['mes']],
        y=df_comp1_full['total_dinero'],
        name='Total ($)',
        yaxis='y2',
        mode='lines+markers',
        line=dict(color='#FF6B6B', width=3),
        marker=dict(size=10),
        hovertemplate='<b>%{x}</b><br>Total: $%{y:,.0f}<extra></extra>'
    ))
    fig1.add_trace(go.Scatter(
        x=[meses_nombres[i-1] for i in df_comp1_full['mes']],
        y=df_comp1_full['promedio'],
        name='Promedio',
        yaxis='y2',
        mode='lines',
        line=dict(color='rgba(0,0,0,0.6)', width=2, dash='dash'),
        hovertemplate='<b>%{x}</b><br>Promedio: $%{y:,.0f}<extra></extra>'
    ))
    fig1.update_layout(
        xaxis_title="Mes",
        yaxis=dict(title="Facturas", side='left'),
        yaxis2=dict(title="Total / Promedio ($)", overlaying='y', side='right'),
        hovermode='x unified',
        height=400,
        showlegend=True
    )
    st.plotly_chart(fig1, use_container_width=True)

if ano_comp1 != ano_comp2 and not df_comp2.empty:
    with col_graf2:
        st.subheader(f"Año {ano_comp2}")
        fig2 = go.Figure()
        fig2.add_trace(go.Bar(
            x=[meses_nombres[i-1] for i in df_comp2_full['mes']],
            y=df_comp2_full['cantidad_facturas'],
            name='Cantidad',
            yaxis='y1',
            marker=dict(color='rgba(76, 175, 80, 0.7)'),
            hovertemplate='<b>%{x}</b><br>Facturas: %{y:,.0f}<extra></extra>'
        ))
        fig2.add_trace(go.Scatter(
            x=[meses_nombres[i-1] for i in df_comp2_full['mes']],
            y=df_comp2_full['total_dinero'],
            name='Total ($)',
            yaxis='y2',
            mode='lines+markers',
            line=dict(color='#FFC107', width=3),
            marker=dict(size=10),
            hovertemplate='<b>%{x}</b><br>Total: $%{y:,.0f}<extra></extra>'
        ))
        fig2.add_trace(go.Scatter(
            x=[meses_nombres[i-1] for i in df_comp2_full['mes']],
            y=df_comp2_full['promedio'],
            name='Promedio',
            yaxis='y2',
            mode='lines',
            line=dict(color='rgba(0,0,0,0.6)', width=2, dash='dash'),
            hovertemplate='<b>%{x}</b><br>Promedio: $%{y:,.0f}<extra></extra>'
        ))
        fig2.update_layout(
            xaxis_title="Mes",
            yaxis=dict(title="Facturas", side='left'),
            yaxis2=dict(title="Total / Promedio ($)", overlaying='y', side='right'),
            hovermode='x unified',
            height=400,
            showlegend=True
        )
        st.plotly_chart(fig2, use_container_width=True)

st.subheader("Tablas Comparativas")
col_tab1, col_tab2 = st.columns(2)

with col_tab1:
    st.caption(f"Año {ano_comp1}")
    tabla1 = df_comp1_full.copy()
    tabla1['mes_nombre'] = [meses_nombres[i-1] for i in tabla1['mes']]
    tabla1['cantidad_facturas_fmt'] = tabla1['cantidad_facturas'].apply(lambda x: f"{int(x):,}")
    tabla1['total_dinero_fmt'] = tabla1['total_dinero'].apply(lambda x: f"${int(x):,}")
    tabla1['promedio_fmt'] = tabla1['promedio'].apply(lambda x: f"${int(x):,}")
    st.dataframe(
        tabla1[['mes_nombre', 'cantidad_facturas_fmt', 'total_dinero_fmt', 'promedio_fmt']],
        use_container_width=True,
        hide_index=True,
        column_config={
            "mes_nombre": st.column_config.TextColumn("Mes", width=60),
            "cantidad_facturas_fmt": st.column_config.TextColumn("Facturas", width=80),
            "total_dinero_fmt": st.column_config.TextColumn("Total", width=100),
            "promedio_fmt": st.column_config.TextColumn("Promedio", width=100),
        }
    )

if ano_comp1 != ano_comp2 and not df_comp2.empty:
    with col_tab2:
        st.caption(f"Año {ano_comp2}")
        tabla2 = df_comp2_full.copy()
        tabla2['mes_nombre'] = [meses_nombres[i-1] for i in tabla2['mes']]
        tabla2['cantidad_facturas_fmt'] = tabla2['cantidad_facturas'].apply(lambda x: f"{int(x):,}")
        tabla2['total_dinero_fmt'] = tabla2['total_dinero'].apply(lambda x: f"${int(x):,}")
        tabla2['promedio_fmt'] = tabla2['promedio'].apply(lambda x: f"${int(x):,}")
        st.dataframe(
            tabla2[['mes_nombre', 'cantidad_facturas_fmt', 'total_dinero_fmt', 'promedio_fmt']],
            use_container_width=True,
            hide_index=True,
            column_config={
                "mes_nombre": st.column_config.TextColumn("Mes", width=60),
                "cantidad_facturas_fmt": st.column_config.TextColumn("Facturas", width=80),
                "total_dinero_fmt": st.column_config.TextColumn("Total", width=100),
                "promedio_fmt": st.column_config.TextColumn("Promedio", width=100),
            }
        )

st.divider()

# ============================================================
# SECCIÓN 2: DESGLOSE SUBCATEGORÍAS
# ============================================================
st.header(f"🏷️ Desglose Subcategorías - Año {ano_actual}", anchor="desglose-subcategorias")

col_mes, col_space = st.columns([2, 10])
with col_mes:
    mes_default = int(df_comp_actual['mes'].max()) - 1 if not df_comp_actual.empty else 11
    mes_tab2 = st.selectbox(
        "📅 Mes",
        range(1, 13),
        index=mes_default,
        format_func=lambda x: meses_nombres[x-1],
        key="tab2_mes"
    )

df_subcat = get_subcategorias_completo_mes(ano_actual, mes_tab2)

if not df_subcat.empty:
    col1, col2, col3, col4 = st.columns(4)
    with col1:
        st.metric("Total Subcategorías", f"{len(df_subcat):,}")
    with col2:
        st.metric("Ingresos Totales", f"${df_subcat['costo'].sum():,.0f}")
    with col3:
        st.metric("Cantidad Total", f"{df_subcat['cantidad'].sum():,}")
    with col4:
        promedio_gral = int(df_subcat['costo'].sum() / df_subcat['cantidad'].sum())
        st.metric("Promedio General", f"${promedio_gral:,}")

    st.divider()

    st.subheader("Detalle Completo")
    df_subcat_fmt = df_subcat.copy()
    df_subcat_fmt['cantidad_fmt'] = df_subcat_fmt['cantidad'].apply(lambda x: f"{int(x):,}")
    df_subcat_fmt['costo_fmt'] = df_subcat_fmt['costo'].apply(lambda x: f"${int(x):,}")
    df_subcat_fmt['promedio_fmt'] = df_subcat_fmt['promedio'].apply(lambda x: f"${int(x):,}")
    df_subcat_fmt['pct_fmt'] = df_subcat_fmt['pct'].apply(lambda x: f"{x:.2f}%")
    st.dataframe(
        df_subcat_fmt[['categoria', 'subcategoria', 'cantidad_fmt', 'costo_fmt', 'promedio_fmt', 'pct_fmt']],
        use_container_width=True,
        hide_index=True,
        column_config={
            "categoria": st.column_config.TextColumn("Categoría", width=150),
            "subcategoria": st.column_config.TextColumn("Subcategoría", width=200),
            "cantidad_fmt": st.column_config.TextColumn("Cantidad", width=100),
            "costo_fmt": st.column_config.TextColumn("Total ($)", width=130),
            "promedio_fmt": st.column_config.TextColumn("Promedio ($)", width=130),
            "pct_fmt": st.column_config.TextColumn("% Total", width=100),
        }
    )

    st.subheader("Distribución por Categoría y Subcategoría")

    df_subcat_vis = df_subcat.copy()
    df_subcat_vis['label_completo'] = df_subcat_vis['categoria'] + ' - ' + df_subcat_vis['subcategoria']

    colores_sub = px.colors.qualitative.Set2 + px.colors.qualitative.Pastel1
    todas_subcategorias_unicas = sorted(df_subcat_vis['subcategoria'].unique().tolist())
    color_map = {sub: colores_sub[i % len(colores_sub)] for i, sub in enumerate(todas_subcategorias_unicas)}

    todas_opciones = sorted(df_subcat_vis['label_completo'].unique().tolist())
    subcats_seleccionadas = st.multiselect(
        "Filtrar subcategorías (vacío = todas)",
        options=todas_opciones,
        default=[],
        key="filtro_subcats_desglose"
    )

    if subcats_seleccionadas:
        df_subcat_filtrado = df_subcat_vis[df_subcat_vis['label_completo'].isin(subcats_seleccionadas)]
    else:
        df_subcat_filtrado = df_subcat_vis

    fig_barras = go.Figure()

    subcats_a_mostrar = df_subcat_filtrado['subcategoria'].unique()
    for sub in subcats_a_mostrar:
        df_sub = df_subcat_filtrado[df_subcat_filtrado['subcategoria'] == sub]
        fig_barras.add_trace(go.Bar(
            x=df_sub['categoria'],
            y=df_sub['cantidad'],
            name=sub,
            marker_color=color_map[sub],
            text=df_sub['cantidad'].apply(lambda x: f"{int(x):,}"),
            textposition='inside',
            customdata=df_sub['costo'].values,
            hovertemplate='<b>%{x}</b><br>Subcategoría: ' + sub + '<br>Cantidad: %{y:,.0f}<br>Total: $%{customdata:,.0f}<extra></extra>'
        ))

    total_mes = df_subcat_filtrado['costo'].sum()
    total_cantidad = int(df_subcat_filtrado['cantidad'].sum())
    fig_barras.update_layout(
        barmode='stack',
        title=dict(text=f"{meses_nombres[mes_tab2-1]} {ano_actual} — {total_cantidad:,} trabajos · ${total_mes:,.0f}", x=0.5, xanchor='center'),
        xaxis_title="Categoría",
        yaxis=dict(title="Cantidad de Trabajos"),
        height=500,
        showlegend=False,
        margin=dict(b=50)
    )

    st.plotly_chart(fig_barras, use_container_width=True)

else:
    st.info("ℹ️ Sin datos de subcategorías para este mes")

st.divider()

# ============================================================
# SECCIÓN 3: EVOLUCIÓN MENSUAL
# ============================================================
st.header(f"📈 Evolución Mensual - Año {ano_actual}", anchor="evolucion-mensual")

st.subheader("📊 Evolución de Categorías")

df_evo_cat = get_evolucion_categorias_ano(ano_actual)

if not df_evo_cat.empty:
    df_cat_pivot_cant = df_evo_cat.pivot_table(
        index='mes', columns='categoria', values='cantidad',
        aggfunc='sum', fill_value=0
    )
    df_cat_pivot_total = df_evo_cat.pivot_table(
        index='mes', columns='categoria', values='total_mes',
        aggfunc='sum', fill_value=0
    )
    df_cat_pivot_promedio = df_evo_cat.pivot_table(
        index='mes', columns='categoria', values='promedio_mes',
        aggfunc='mean', fill_value=0
    )

    for mes in range(1, 13):
        if mes not in df_cat_pivot_cant.index:
            df_cat_pivot_cant.loc[mes] = 0
        if mes not in df_cat_pivot_total.index:
            df_cat_pivot_total.loc[mes] = 0
        if mes not in df_cat_pivot_promedio.index:
            df_cat_pivot_promedio.loc[mes] = 0

    df_cat_pivot_cant = df_cat_pivot_cant.sort_index()
    df_cat_pivot_total = df_cat_pivot_total.sort_index()
    df_cat_pivot_promedio = df_cat_pivot_promedio.sort_index()

    fig_cat = go.Figure()

    for col in df_cat_pivot_cant.columns:
        customdata = list(zip(df_cat_pivot_total[col], df_cat_pivot_promedio[col]))
        fig_cat.add_trace(go.Scatter(
            x=[meses_nombres[m-1] for m in df_cat_pivot_cant.index],
            y=df_cat_pivot_cant[col],
            name=col,
            mode='lines+markers',
            line=dict(width=3),
            marker=dict(size=8),
            customdata=customdata,
            hovertemplate='<b>%{x}</b><br><b>' + col + '</b><br>Cantidad: %{y:,.0f} | Total: $%{customdata[0]:,.0f} | Promedio: $%{customdata[1]:,.0f}<extra></extra>'
        ))

    fig_cat.update_layout(
        xaxis_title="Mes",
        yaxis=dict(title="Cantidad de Trabajos"),
        hovermode='x unified',
        height=500,
        showlegend=True,
        legend=dict(orientation="v", yanchor="top", y=1, xanchor="left", x=1.02)
    )

    st.plotly_chart(fig_cat, use_container_width=True)

    st.markdown("#### Resumen Anual por Categoría")
    resumen_cat = df_evo_cat.groupby('categoria').agg({
        'cantidad': 'sum',
        'total_mes': 'sum',
        'promedio_mes': 'mean'
    }).reset_index()
    resumen_cat['cantidad_fmt'] = resumen_cat['cantidad'].apply(lambda x: f"{int(x):,}")
    resumen_cat['total_fmt'] = resumen_cat['total_mes'].apply(lambda x: f"${int(x):,}")
    resumen_cat['promedio_fmt'] = resumen_cat['promedio_mes'].apply(lambda x: f"${int(x):,}")

    st.dataframe(
        resumen_cat[['categoria', 'cantidad_fmt', 'total_fmt', 'promedio_fmt']],
        use_container_width=True,
        hide_index=True,
        column_config={
            "categoria": st.column_config.TextColumn("Categoría", width=200),
            "cantidad_fmt": st.column_config.TextColumn("Total Cantidad", width=150),
            "total_fmt": st.column_config.TextColumn("Total Ingresos", width=150),
            "promedio_fmt": st.column_config.TextColumn("Promedio", width=150),
        }
    )
else:
    st.info("ℹ️ Sin datos de categorías para este año")

st.divider()

st.subheader("🏷️ Resumen Completo de Subcategorías del Año")

df_evo_subcat = get_evolucion_subcategorias_ano(ano_actual)

if not df_evo_subcat.empty:
    resumen_subcat = df_evo_subcat.groupby('label').agg({
        'cantidad': 'sum',
        'total_mes': 'sum',
        'promedio_mes': 'mean'
    }).reset_index().sort_values('total_mes', ascending=False)

    resumen_subcat['cantidad_fmt'] = resumen_subcat['cantidad'].apply(lambda x: f"{int(x):,}")
    resumen_subcat['total_fmt'] = resumen_subcat['total_mes'].apply(lambda x: f"${int(x):,}")
    resumen_subcat['promedio_fmt'] = resumen_subcat['promedio_mes'].apply(lambda x: f"${int(x):,}")

    st.dataframe(
        resumen_subcat[['label', 'cantidad_fmt', 'total_fmt', 'promedio_fmt']],
        use_container_width=True,
        hide_index=True,
        column_config={
            "label": st.column_config.TextColumn("Categoría - Subcategoría", width=250),
            "cantidad_fmt": st.column_config.TextColumn("Total Cantidad", width=150),
            "total_fmt": st.column_config.TextColumn("Total Ingresos", width=150),
            "promedio_fmt": st.column_config.TextColumn("Promedio", width=150),
        }
    )
else:
    st.info("ℹ️ Sin datos de subcategorías para este año")

st.divider()

st.subheader("🔄 Comparativa Detallada por Subcategoría")

col_ano1, col_ano2 = st.columns(2)
with col_ano1:
    ano_evo1 = st.selectbox("📅 Año 1", anos_disponibles, index=0, key="ano_evo1_sel")
with col_ano2:
    ano_evo2 = st.selectbox("📅 Año 2", anos_disponibles, index=min(1, len(anos_disponibles)-1), key="ano_evo2_sel")

df_evo1 = get_evolucion_subcategorias_ano(ano_evo1)
df_evo2 = get_evolucion_subcategorias_ano(ano_evo2)

labels1 = df_evo1['label'].unique().tolist() if not df_evo1.empty else []
labels2 = df_evo2['label'].unique().tolist() if not df_evo2.empty else []
todas_las_etiquetas = sorted(list(set(labels1 + labels2)))

if todas_las_etiquetas:
    subcat_elegida = st.selectbox("🎯 Selecciona Categoría y Subcategoría", todas_las_etiquetas, key="subcat_comp_sel")

    df_mensual = pd.DataFrame({'mes': range(1, 13)})

    if not df_evo1.empty:
        df_sub1 = df_evo1[df_evo1['label'] == subcat_elegida]
        tabla1 = df_mensual.merge(df_sub1, on='mes', how='left').fillna(0)
    else:
        tabla1 = df_mensual.copy()
        for col in ['cantidad', 'total_mes', 'promedio_mes']:
            tabla1[col] = 0

    tabla1['mes_nombre'] = [meses_nombres[i-1] for i in tabla1['mes']]
    tabla1['cantidad_fmt'] = tabla1['cantidad'].apply(lambda x: f"{int(x):,}")
    tabla1['total_fmt'] = tabla1['total_mes'].apply(lambda x: f"${int(x):,}")
    tabla1['promedio_fmt'] = tabla1['promedio_mes'].apply(lambda x: f"${int(x):,}")

    if not df_evo2.empty:
        df_sub2 = df_evo2[df_evo2['label'] == subcat_elegida]
        tabla2 = df_mensual.merge(df_sub2, on='mes', how='left').fillna(0)
    else:
        tabla2 = df_mensual.copy()
        for col in ['cantidad', 'total_mes', 'promedio_mes']:
            tabla2[col] = 0

    tabla2['mes_nombre'] = [meses_nombres[i-1] for i in tabla2['mes']]
    tabla2['cantidad_fmt'] = tabla2['cantidad'].apply(lambda x: f"{int(x):,}")
    tabla2['total_fmt'] = tabla2['total_mes'].apply(lambda x: f"${int(x):,}")
    tabla2['promedio_fmt'] = tabla2['promedio_mes'].apply(lambda x: f"${int(x):,}")

    st.markdown("#### Tablas Comparativas Mensuales")
    col_tab1, col_tab2 = st.columns(2)

    with col_tab1:
        st.caption(f"Año {ano_evo1}")
        st.dataframe(
            tabla1[['mes_nombre', 'cantidad_fmt', 'total_fmt', 'promedio_fmt']],
            use_container_width=True,
            hide_index=True,
            column_config={
                "mes_nombre": st.column_config.TextColumn("Mes", width=60),
                "cantidad_fmt": st.column_config.TextColumn("Cantidad", width=80),
                "total_fmt": st.column_config.TextColumn("Total", width=100),
                "promedio_fmt": st.column_config.TextColumn("Promedio", width=100),
            }
        )

    with col_tab2:
        st.caption(f"Año {ano_evo2}")
        st.dataframe(
            tabla2[['mes_nombre', 'cantidad_fmt', 'total_fmt', 'promedio_fmt']],
            use_container_width=True,
            hide_index=True,
            column_config={
                "mes_nombre": st.column_config.TextColumn("Mes", width=60),
                "cantidad_fmt": st.column_config.TextColumn("Cantidad", width=80),
                "total_fmt": st.column_config.TextColumn("Total", width=100),
                "promedio_fmt": st.column_config.TextColumn("Promedio", width=100),
            }
        )

    st.markdown("#### Gráfico Comparativo")
    fig_comp_subcat = go.Figure()

    fig_comp_subcat.add_trace(go.Bar(
        x=tabla1['mes_nombre'],
        y=tabla1['total_mes'],
        customdata=tabla1['promedio_mes'],
        name=f'Total Año {ano_evo1}',
        yaxis='y1',
        marker=dict(color='rgba(0, 118, 168, 0.7)'),
        hovertemplate='<b>%{x}</b><br>Total: $%{y:,.0f}<br>Promedio: $%{customdata:,.0f}<extra></extra>'
    ))

    if ano_evo1 != ano_evo2:
        fig_comp_subcat.add_trace(go.Bar(
            x=tabla2['mes_nombre'],
            y=tabla2['total_mes'],
            customdata=tabla2['promedio_mes'],
            name=f'Total Año {ano_evo2}',
            yaxis='y1',
            marker=dict(color='rgba(76, 175, 80, 0.7)'),
            hovertemplate='<b>%{x}</b><br>Total: $%{y:,.0f}<br>Promedio: $%{customdata:,.0f}<extra></extra>'
        ))

    fig_comp_subcat.add_trace(go.Scatter(
        x=tabla1['mes_nombre'],
        y=tabla1['cantidad'],
        name=f'Cantidad Año {ano_evo1}',
        yaxis='y2',
        mode='lines+markers',
        line=dict(color='#FF6B6B', width=2),
        marker=dict(size=8),
        hovertemplate='<b>%{x}</b><br>Cant: %{y:,.0f}<extra></extra>'
    ))

    if ano_evo1 != ano_evo2:
        fig_comp_subcat.add_trace(go.Scatter(
            x=tabla2['mes_nombre'],
            y=tabla2['cantidad'],
            name=f'Cantidad Año {ano_evo2}',
            yaxis='y2',
            mode='lines+markers',
            line=dict(color='#FFC107', width=2),
            marker=dict(size=8),
            hovertemplate='<b>%{x}</b><br>Cant: %{y:,.0f}<extra></extra>'
        ))

    fig_comp_subcat.update_layout(
        xaxis_title="Mes",
        yaxis=dict(title="Total Ingresos ($)", side='left'),
        yaxis2=dict(title="Cantidad de Trabajos", overlaying='y', side='right'),
        hovermode='x unified',
        height=450,
        barmode='group',
        showlegend=True,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1)
    )

    st.plotly_chart(fig_comp_subcat, use_container_width=True)
else:
    st.info("No hay datos suficientes para comparar subcategorías.")

st.divider()

# ============================================================
# SECCIÓN 4: NOTAS DE CRÉDITO
# ============================================================
st.header("📋 Notas de Crédito", anchor="notas-de-credito")

df_notas = get_notas_credito_12_meses(ano_actual)

if not df_notas.empty:
    st.subheader(f"📅 Año {ano_actual} - Evolución Mensual")
    df_notas_full = pd.DataFrame({'mes': range(1, 13)})
    df_notas_full = df_notas_full.merge(df_notas, on='mes', how='left').fillna(0)
    df_notas_full['cantidad_notas'] = df_notas_full['cantidad_notas'].astype(int)
    df_notas_full['total_dinero'] = df_notas_full['total_dinero'].astype(int)
    df_notas_full['promedio'] = (
        df_notas_full['total_dinero'] /
        df_notas_full['cantidad_notas'].replace(0, 1)
    ).fillna(0).astype(int)

    fig_notas = go.Figure()
    fig_notas.add_trace(go.Bar(
        x=[meses_nombres[i-1] for i in df_notas_full['mes']],
        y=df_notas_full['cantidad_notas'],
        name='Cantidad de Notas',
        yaxis='y1',
        marker=dict(color='rgba(255, 107, 107, 0.7)'),
        hovertemplate='<b>%{x}</b><br>Notas: %{y:,.0f}<extra></extra>'
    ))
    fig_notas.add_trace(go.Scatter(
        x=[meses_nombres[i-1] for i in df_notas_full['mes']],
        y=df_notas_full['total_dinero'],
        name='Total en Dinero ($)',
        yaxis='y2',
        mode='lines+markers',
        line=dict(color='#FF6B6B', width=3),
        marker=dict(size=10),
        hovertemplate='<b>%{x}</b><br>Total: $%{y:,.0f}<extra></extra>'
    ))
    fig_notas.add_trace(go.Scatter(
        x=[meses_nombres[i-1] for i in df_notas_full['mes']],
        y=df_notas_full['promedio'],
        name='Promedio por Nota ($)',
        yaxis='y2',
        mode='lines',
        line=dict(color='rgba(0,0,0,0.6)', width=2, dash='dash'),
        hovertemplate='<b>%{x}</b><br>Promedio: $%{y:,.0f}<extra></extra>'
    ))
    fig_notas.update_layout(
        xaxis_title="Mes",
        yaxis=dict(title="Cantidad de Notas", side='left'),
        yaxis2=dict(title="Total / Promedio ($)", overlaying='y', side='right'),
        hovermode='x unified',
        height=400,
        showlegend=True
    )
    st.plotly_chart(fig_notas, use_container_width=True)
else:
    st.info(f"ℹ️ Sin notas de crédito registradas para el año {ano_actual}")

st.divider()

# ============================================================
# SECCIÓN 5: EXPORTACIÓN DE DATOS
# ============================================================
st.header("📥 Exportación de Datos", anchor="exportacion-datos")
st.markdown("Filtra y exporta el detalle completo de facturas o notas de crédito a un archivo Excel (`.xlsx`).")

data_type = st.radio(
    "1. Selecciona el tipo de documento a exportar:",
    options=["Facturas (Detalle de Líneas)", "Notas de Crédito (Detalle de Líneas)"],
    horizontal=True,
    key="export_data_type"
)

if "Facturas" in data_type:
    df_raw = get_export_data_facturas().copy()
else:
    df_raw = get_export_data_notas().copy()

if not df_raw.empty:
    df_raw['_date_obj'] = pd.to_datetime(df_raw['Fecha Emisión']).dt.date
    min_date = df_raw['_date_obj'].min()
    max_date = df_raw['_date_obj'].max()

    if pd.isnull(min_date):
        min_date = datetime.now().date()
    if pd.isnull(max_date):
        max_date = datetime.now().date()

    st.markdown("### 🔍 2. Filtros de Búsqueda")
    col_date, col_cat, col_subcat = st.columns(3)

    with col_date:
        date_range = st.date_input(
            "Rango de Fechas",
            value=(min_date, max_date),
            min_value=min_date,
            max_value=max_date,
            key="export_date_range"
        )

    with col_cat:
        all_categories = sorted(df_raw['Categoría'].dropna().unique().tolist())
        selected_categories = st.multiselect(
            "Categorías",
            options=all_categories,
            default=[],
            placeholder="Todas",
            key="export_categories"
        )

    with col_subcat:
        if selected_categories:
            subcat_source = df_raw[df_raw['Categoría'].isin(selected_categories)]
        else:
            subcat_source = df_raw

        all_subcategories = sorted(subcat_source['Subcategoría'].dropna().unique().tolist())
        all_subcategories = [s for s in all_subcategories if s.strip() != ""]

        selected_subcategories = st.multiselect(
            "Subcategorías",
            options=all_subcategories,
            default=[],
            placeholder="Todas",
            key="export_subcategories"
        )

    keyword = st.text_input(
        "Buscar por palabra clave (Descripción o Número de Documento)",
        placeholder="Escribe término de búsqueda...",
        key="export_keyword"
    )

    df_filtered = df_raw.copy()

    if isinstance(date_range, tuple) and len(date_range) == 2:
        start_date, end_date = date_range
        df_filtered = df_filtered[(df_filtered['_date_obj'] >= start_date) & (df_filtered['_date_obj'] <= end_date)]
    elif isinstance(date_range, tuple) and len(date_range) == 1:
        start_date = date_range[0]
        df_filtered = df_filtered[df_filtered['_date_obj'] >= start_date]
    elif date_range:
        df_filtered = df_filtered[df_filtered['_date_obj'] == date_range]

    if selected_categories:
        df_filtered = df_filtered[df_filtered['Categoría'].isin(selected_categories)]

    if selected_subcategories:
        df_filtered = df_filtered[df_filtered['Subcategoría'].isin(selected_subcategories)]

    if keyword:
        keyword_lower = keyword.lower()
        search_mask = (
            df_filtered['Descripción'].str.lower().str.contains(keyword_lower, na=False) |
            df_filtered[df_filtered.columns[0]].astype(str).str.lower().str.contains(keyword_lower, na=False)
        )
        df_filtered = df_filtered[search_mask]

    df_filtered = df_filtered.drop(columns=['_date_obj'])

    st.markdown("### 📋 3. Selección de Columnas")
    all_columns = df_filtered.columns.tolist()

    selected_columns = st.multiselect(
        "Selecciona las columnas que deseas incluir (todas seleccionadas por defecto):",
        options=all_columns,
        default=all_columns,
        key="export_selected_columns"
    )

    if not selected_columns:
        st.warning("⚠️ Debes seleccionar al menos una columna para poder exportar.")
    else:
        df_final = df_filtered[selected_columns]

        st.markdown("### 📊 4. Vista Previa y Descarga")

        col_metric, col_download = st.columns([4, 8])

        with col_metric:
            st.metric("Registros Encontrados", f"{len(df_final):,}")

        with col_download:
            if not df_final.empty:
                buffer = io.BytesIO()
                with pd.ExcelWriter(buffer, engine='openpyxl') as writer:
                    df_final.to_excel(writer, index=False, sheet_name='Datos')

                file_name_prefix = "remisiones_austral" if "Facturas" in data_type else "notas_credito_austral"
                file_name = f"exportacion_{file_name_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"

                st.download_button(
                    label="📥 Descargar Excel (.xlsx)",
                    data=buffer.getvalue(),
                    file_name=file_name,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                    key="export_download_btn"
                )
            else:
                st.info("No hay datos que coincidan con los filtros seleccionados.")

        if not df_final.empty:
            st.markdown("**Previsualización (primeras 15 filas):**")
            st.dataframe(df_final.head(15), use_container_width=True, hide_index=True)
else:
    st.info("ℹ️ No hay datos disponibles para exportar.")

st.divider()

# ============================================================
# PIE DE PÁGINA
# ============================================================
st.caption(
    f"✅ Dashboard Ben&Frank | Austral Lens | Cristián Ibañez | "
    f"{datetime.now().strftime('%d/%m/%Y %H:%M')} | Año {ano_actual}"
)