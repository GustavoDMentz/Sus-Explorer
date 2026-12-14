"""Reusable visual primitives for the SUS Explorer Streamlit shell."""
from __future__ import annotations

import streamlit as st


def install_app_shell() -> None:
    """Install the visual system in one place so views stay about content."""
    st.markdown(
        """
        <style>
        :root { --ink:#10212b; --muted:#5d6b75; --line:#dce5e9; --paper:#f7fafb;
                --nav:#0d2028; --nav-muted:#a4bcc3; --nav-hover:#183640;
                --teal:#087e8b; --mint:#dff3ef; --sidebar-accent:#7ed4d4; }
        .stApp { background:var(--paper); color:var(--ink); }
        header[data-testid="stHeader"] { height:0; min-height:0; background:transparent; border:0; }
        header[data-testid="stHeader"] [data-testid="stToolbarActions"],
        header[data-testid="stHeader"] [data-testid="stAppDeployButton"],
        header[data-testid="stHeader"] [data-testid="stMainMenu"],
        header[data-testid="stHeader"] [data-testid="stDecoration"] { display:none; }
        header[data-testid="stHeader"]:has([data-testid="stExpandSidebarButton"]) {
          height:32px; min-height:32px; }
        [data-testid="stSidebar"] { background:var(--nav); border-right:1px solid #1f3b45; }
        [data-testid="stSidebarContent"] { padding-inline:20px; }
        [data-testid="stSidebarHeader"] { height:28px; min-height:28px; margin-bottom:0; }
        [data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {
          padding:0 0 1.25rem; }
        [data-testid="stSidebar"] [data-testid="stVerticalBlock"] { gap:.35rem; }
        [data-testid="stSidebar"] * { color:#eff8f8; }
        [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p { color:var(--nav-muted); }
        .sidebar-identity { display:flex; flex-direction:column; gap:7px; }
        .sidebar-brand { display:flex; align-items:center; gap:.55rem; color:#f2fafa;
          font-size:1.3rem; font-weight:800; letter-spacing:-.035em; line-height:1.25;
          white-space:nowrap; }
        .sidebar-brand span { color:inherit; }
        .sidebar-tagline { color:var(--nav-muted); font-size:.78rem; line-height:1.45; }
        .sidebar-section-label { color:var(--sidebar-accent); font-size:.72rem;
          font-weight:750; letter-spacing:.09em; margin:.8rem 0 .3rem;
          padding-bottom:10px; }
        [data-testid="stSidebar"] .stButton button { justify-content:flex-start;
          text-align:left; gap:.6rem;
          width:100%; min-height:38px; padding:.45rem .7rem; border:0;
          border-radius:9px; background:transparent; color:#d9e9eb; font-size:.86rem;
          font-weight:500; box-shadow:none; }
        [data-testid="stSidebar"] .stButton button > div { justify-content:flex-start; }
        [data-testid="stSidebar"] .stButton button:hover { background:var(--nav-hover); color:#fff; }
        [data-testid="stSidebar"] .stButton button[kind="primary"] {
          background:var(--nav-hover); color:var(--sidebar-accent); font-weight:650; }
        [data-testid="stSidebar"] .stButton button[kind="primary"]:hover {
          background:#20434d; }
        [data-testid="stSidebar"] .stButton button span[data-testid="stIconMaterial"] {
          width:1.15rem; min-width:1.15rem; }
        [data-testid="stSidebar"] [data-testid="stExpander"] {
          background:var(--nav-hover); border:1px solid #294953; border-radius:10px;
          box-shadow:none; }
        [data-testid="stSidebar"] [data-testid="stExpander"] details,
        [data-testid="stSidebar"] [data-testid="stExpander"] summary {
          background:transparent; color:#eff8f8; border-color:#294953; }
        [data-testid="stSidebar"] [data-testid="stExpander"] label { color:#eff8f8; }
        [data-testid="stMainBlockContainer"] { width:100%; max-width:1440px;
          padding:24px clamp(18px, 2.8vw, 40px) 4rem; margin-inline:auto; }
        [data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] { gap:.7rem; }
        [data-testid="stMainBlockContainer"] h1,
        [data-testid="stMainBlockContainer"] h2,
        [data-testid="stMainBlockContainer"] h3 {
          letter-spacing:-.035em; color:var(--ink); line-height:1.25;
          margin-top:0; margin-bottom:.35rem; }
        h1 { font-size:1.9rem; font-weight:720; }
        h2 { font-size:1.42rem; }
        .hero { padding:1rem 1.3rem; border:1px solid var(--line); border-radius:17px;
          background:linear-gradient(135deg,#ffffff 0%,#eef8f7 100%); margin-bottom:.45rem; }
        .hero h1 { margin:0; line-height:1.18; }
        .hero p { color:var(--muted); margin:.25rem 0 0; max-width:780px; font-size:.91rem; }
        .metric-card { background:#fff; border:1px solid var(--line); border-radius:13px;
          padding:.75rem .95rem; height:108px; display:flex; flex-direction:column;
          justify-content:center; box-shadow:0 2px 10px rgba(16,33,43,.025); }
        .metric-label { color:var(--muted); font-size:.72rem; font-weight:700; text-transform:uppercase; letter-spacing:.06em; }
        .metric-value { color:var(--ink); font-size:clamp(1.2rem, 1.7vw, 1.55rem); font-weight:760; margin-top:.2rem; line-height:1.12; }
        .metric-note { color:var(--muted); font-size:.73rem; margin-top:.1rem; }
        .section-label { color:var(--muted); font-size:.78rem; font-weight:720; letter-spacing:.08em; text-transform:uppercase; }
        .suggestions-label { margin-top:1rem; }
        [data-testid="stChatMessage"] { border:0; border-radius:12px; padding:.35rem .55rem; margin:.35rem 0; }
        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] p { line-height:1.55; }
        [data-testid="stChatMessageAvatarUser"] { background:#dce8ec; color:var(--ink); }
        [data-testid="stChatMessageAvatarAssistant"] { background:var(--mint); color:var(--teal); }
        .query-loading { display:flex; align-items:center; gap:.65rem; min-height:2.5rem;
          color:var(--muted); font-size:.91rem; line-height:1.55; }
        .query-loading-dots { display:inline-flex; align-items:center; gap:4px; flex:none; }
        .query-loading-dots span { width:6px; height:6px; border-radius:50%;
          background:var(--teal); animation:query-dot-pulse 1.3s ease-in-out infinite; }
        .query-loading-dots span:nth-child(2) { animation-delay:.18s; }
        .query-loading-dots span:nth-child(3) { animation-delay:.36s; }
        @keyframes query-dot-pulse {
          0%, 60%, 100% { opacity:.35; transform:scale(.8); }
          30% { opacity:1; transform:scale(1); }
        }
        @media (prefers-reduced-motion: reduce) {
          .query-loading-dots span { animation:none; opacity:.75; }
        }
        [data-testid="stChatInput"] { border-color:#b8d6d9; box-shadow:0 3px 12px rgba(8,126,139,.05); }
        div[data-testid="stExpander"] { border-color:var(--line); border-radius:13px; background:#fff; }
        .source-note { color:var(--muted); font-size:.78rem; }
        .status-dot { display:inline-block; width:8px; height:8px; border-radius:50%; background:#35b779; margin-right:7px; }
        @media (max-width: 800px) {
          [data-testid="stMainBlockContainer"] { padding:20px 18px 3rem; }
          h1 { font-size:1.65rem; }
          .hero { padding:.85rem 1rem; }
          .metric-card { height:auto; min-height:94px; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def metric_card(label: str, value: str, note: str = "") -> None:
    st.markdown(
        f'<div class="metric-card"><div class="metric-label">{label}</div>'
        f'<div class="metric-value">{value}</div><div class="metric-note">{note}</div></div>',
        unsafe_allow_html=True,
    )


def query_loading() -> None:
    """Render the reusable loading state inside an assistant chat message."""
    st.markdown(
        '<div class="query-loading" role="status" aria-live="polite" '
        'aria-label="Consultando os dados do SUS...">'
        '<span class="query-loading-dots" aria-hidden="true">'
        '<span></span><span></span><span></span></span>'
        '<span>Consultando os dados do SUS...</span></div>',
        unsafe_allow_html=True,
    )


def status_message(payload: dict) -> tuple[str, str]:
    """Map service contracts to user-facing states without hiding their cause."""
    if payload.get("failure"):
        code = payload["failure"].get("code") or "QUERY_FAILED"
        if code in {"DATABASE_UNAVAILABLE", "MODEL_UNAVAILABLE", "MODEL_TIMEOUT", "MODEL_FAILURE"}:
            return "service", "O serviço necessário está indisponível."
        if code == "DATA_UNAVAILABLE":
            return "data", "Não há dados reconciliados para este recorte."
        return "interpretation", "Não foi possível interpretar a pergunta com segurança."
    if payload.get("needs_clarification"):
        return "interpretation", "A pergunta precisa de mais contexto."
    return "complete", "Consulta concluída."
