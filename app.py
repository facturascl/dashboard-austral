import os
import sqlite3
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

st.set_page_config(
    page_title="Dashboard Austral Lens",
    page_icon="👓",
    layout="wide",
)

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "facturas.db")


@st.cache_resource
def get_db_connection():
    return sqlite3.connect(DB_PATH, check_same_thread=False)


@st.cache_data(ttl=300)
def cargar_datos():
    conn = get_db_connection()
    df_fact = pd.read_sql_query("SELECT * FROM facturas", conn)
    df_lin = pd.read_sql_query("""
        SELECT l.*, f.fechaemision, f.formato
        FROM lineas_factura l
        JOIN facturas f ON l.numerofactura = f.numerofactura
    """, conn)

    if not df_fact.empty:
        df_fact["fechaemision"] = pd.to_datetime(df_fact["fechaemision"], errors="coerce")
        df_fact["ano"] = df_fact["fechaemision"].dt.year
        df_fact["mes"] = df_fact["fechaemision"].dt.strftime("%Y-%m")
    if not df_lin.empty:
        df_lin["fechaemision"] = pd.to_datetime(df_lin["fechaemision"], errors="coerce")
        df_lin["ano"] = df_lin["fechaemision"].dt.year
        df_lin["mes"] = df_lin["fechaemision"].dt.strftime("%Y-%m")
        df_lin["clasificacion_categoria"] = df_lin["clasificacion_categoria"].replace("", "Otros").fillna("Otros")
        df_lin["clasificacion_subcategoria"] = df_lin["clasificacion_subcategoria"].replace("", "Sin clasificacion").fillna("Sin clasificacion")
    return df_fact, df_lin


st.title("👓 Dashboard Austral Lens Colombia")
col_btn, col_info = st.columns([1, 5])
with col_btn:
    if st.button("🔄 Actualizar Datos"):
        st.cache_data.clear()
        st.cache_resource.clear()
        st.rerun()

df_fact, df_lin = cargar_datos()

if df_fact.empty:
    st.warning("No hay datos en data/facturas.db todavía.")
    st.stop()

with col_info:
    ultima_fecha = df_fact["fechaemision"].max()
    st.caption(f"Última remisión registrada: **{ultima_fecha.strftime('%d/%m/%Y') if pd.notna(ultima_fecha) else 'N/A'}** · Valores en COP")

# KPIs principales
k1, k2, k3, k4 = st.columns(4)
k1.metric("Remisiones", f"{len(df_fact):,}")
k2.metric("Unidades (Lentes)", f"{int(df_lin['cantidad'].sum()):,}")
k3.metric("Total Facturado (COP)", f"${df_fact['total'].sum():,.0f}")
k4.metric("Ticket Promedio", f"${df_fact['total'].mean():,.0f}")

tab1, tab2, tab3, tab4 = st.tabs([
    "📊 Resumen Diario / Mensual",
    "🏷️ Desglose Subcategorías",
    "📈 Evolución por Categoría",
    "📋 Detalle de Remisiones",
])

with tab1:
    st.subheader("Totales por Mes")
    mensual = df_fact.groupby("mes", as_index=False).agg(
        remisiones=("numerofactura", "count"),
        total=("total", "sum"),
        promedio=("total", "mean"),
    ).sort_values("mes")

    fig = go.Figure()
    fig.add_bar(x=mensual["mes"], y=mensual["total"], name="Total COP")
    fig.add_scatter(x=mensual["mes"], y=mensual["remisiones"], name="Remisiones", yaxis="y2", mode="lines+markers")
    fig.update_layout(
        yaxis=dict(title="Total (COP)"),
        yaxis2=dict(title="Cantidad Remisiones", overlaying="y", side="right"),
        legend=dict(orientation="h", y=1.1),
    )
    st.plotly_chart(fig, use_container_width=True)
    st.dataframe(mensual.style.format({"total": "${:,.0f}", "promedio": "${:,.0f}"}), use_container_width=True, hide_index=True)

with tab2:
    st.subheader("Desglose por Categoría y Subcategoría")
    meses = ["Todos"] + sorted(df_lin["mes"].dropna().unique().tolist(), reverse=True)
    mes_sel = st.selectbox("Filtrar por mes", meses)
    df_f = df_lin if mes_sel == "Todos" else df_lin[df_lin["mes"] == mes_sel]

    c1, c2 = st.columns(2)
    with c1:
        res_cat = df_f.groupby(["clasificacion_categoria", "clasificacion_subcategoria"], as_index=False).agg(
            unidades=("cantidad", "sum"),
            total=("total_linea", "sum"),
        )
        fig_sun = px.sunburst(
            res_cat,
            path=["clasificacion_categoria", "clasificacion_subcategoria"],
            values="total",
            title="Distribución en COP",
        )
        st.plotly_chart(fig_sun, use_container_width=True)
    with c2:
        st.dataframe(
            res_cat.sort_values("total", ascending=False).style.format({"unidades": "{:,.0f}", "total": "${:,.0f}"}),
            use_container_width=True,
            hide_index=True,
        )

with tab3:
    st.subheader("Evolución por Categoría (Fecha)")
    evol = df_lin.groupby(["fechaemision", "clasificacion_categoria"], as_index=False)["total_linea"].sum()
    fig_ev = px.line(evol, x="fechaemision", y="total_linea", color="clasificacion_categoria", markers=True)
    fig_ev.update_layout(yaxis_title="Total (COP)", xaxis_title="Fecha")
    st.plotly_chart(fig_ev, use_container_width=True)

with tab4:
    st.subheader("Últimas Remisiones Procesadas")
    formato_sel = st.multiselect("Formato", sorted(df_fact["formato"].unique().tolist()), default=sorted(df_fact["formato"].unique().tolist()))
    df_t = df_fact[df_fact["formato"].isin(formato_sel)].sort_values(["fechaemision", "numerofactura"], ascending=False)
    st.dataframe(
        df_t[["numerofactura", "formato", "fechaemision", "cantidad_lineas", "subtotal", "iva", "total"]]
        .style.format({"subtotal": "${:,.0f}", "iva": "${:,.0f}", "total": "${:,.0f}"}),
        use_container_width=True,
        hide_index=True,
    )