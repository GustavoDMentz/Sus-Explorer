"""Reusable visual primitives for the SUS Explorer Streamlit shell."""
from __future__ import annotations

import streamlit as st
import streamlit.components.v1 as components


def install_app_shell() -> None:
    """Install the visual system in one place so views stay about content."""
    st.markdown(
        """
        <style>
        :root { --ink:#10212b; --muted:#475569; --line:#dce5e9; --paper:#f7fafb;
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
        .sidebar-tagline { color:var(--nav-muted); font-size:13.5px; line-height:1.5; }
        .sidebar-section-label { color:var(--sidebar-accent); font-size:12.5px;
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
        .hero p { color:var(--muted); margin:2px 0 0; max-width:940px;
          font-size:16.5px; font-weight:450; line-height:1.6; }
        .metric-card { border:1px solid var(--metric-border); border-radius:14px;
          background:var(--metric-bg); padding:1rem 1.1rem; min-height:126px;
          display:flex; flex-direction:column; justify-content:space-between; gap:.35rem; }
        .metric-card.blue { --metric-bg:#edf5fc; --metric-border:#d5e5f2; --metric-accent:#356c9f; }
        .metric-card.green { --metric-bg:#edf7f1; --metric-border:#d5e9dc; --metric-accent:#2f7456; }
        .metric-card.violet { --metric-bg:#f3f0fa; --metric-border:#e1daf0; --metric-accent:#7656a0; }
        .metric-card.orange { --metric-bg:#fff5e9; --metric-border:#f1e1ca; --metric-accent:#945a1d; }
        .metric-head { display:flex; justify-content:space-between; align-items:center; gap:.6rem; }
        .metric-icon { color:var(--metric-accent); width:22px; height:22px; flex:none; }
        .metric-label { color:var(--metric-accent); font-size:13.5px; font-weight:600;
          line-height:1.35; letter-spacing:0; }
        .metric-value { color:var(--ink); font-size:27px; font-weight:700; line-height:1.15; }
        .metric-note { color:var(--muted); font-size:13.5px; font-weight:500; line-height:1.4; }
        .section-label { color:var(--muted); font-size:13px; font-weight:700; letter-spacing:.06em; text-transform:uppercase; }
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
        [data-testid="stChatInput"] { border-color:#a9c9ce; box-shadow:0 3px 12px rgba(8,126,139,.05); }
        [data-testid="stChatInput"] textarea { color:var(--ink); font-size:16px;
          font-weight:450; line-height:1.5; }
        [data-testid="stChatInput"] textarea::placeholder { color:var(--muted); opacity:1; }
        [data-testid="stChatInput"]:focus-within { border-color:var(--teal);
          box-shadow:0 0 0 2px rgba(8,126,139,.16); }
        [data-testid="stMainBlockContainer"] [data-testid="stCaptionContainer"] p {
          color:var(--muted); font-size:14px; line-height:1.55; }
        div[data-testid="stExpander"] { border-color:var(--line); border-radius:13px; background:#fff; }
        [data-testid="stMainBlockContainer"] [data-testid="stExpander"]
        [data-testid="stMarkdownContainer"] p { color:var(--muted); font-size:14px;
          font-weight:450; line-height:1.6; }
        [data-testid="stMainBlockContainer"] [data-testid="stExpander"] summary
        [data-testid="stMarkdownContainer"] p { color:var(--ink); font-size:15px;
          font-weight:600; line-height:1.4; }
        .source-note { color:var(--muted); font-size:14px; line-height:1.5; }
        .status-dot { display:inline-block; width:8px; height:8px; border-radius:50%; background:#35b779; margin-right:7px; }
        @media (max-width: 800px) {
          [data-testid="stMainBlockContainer"] { padding:20px 18px 3rem; }
          h1 { font-size:1.65rem; }
          .hero { padding:.85rem 1rem; }
          .hero p { font-size:16px; }
          .metric-card { height:auto; min-height:94px; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    # Screen readers pick pronunciation from <html lang>; Streamlit serves "en" (SW-33).
    # The component iframe has the app's origin, so it can set the parent's attribute.
    components.html("<script>window.parent.document.documentElement.lang = 'pt-BR';</script>",
                    height=0)


def metric_card(label: str, value: str, note: str = "", *, theme: str = "blue", icon: str = "calendar_month") -> None:
    from html import escape
    theme = theme if theme in {"blue", "green", "violet", "orange"} else "blue"
    icons = {
        "calendar_month": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 10h18M8 14h2m4 0h2m-8 4h2"/>',
        "event_available": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 10h18m-13 5 2.5 2.5L16 12"/>',
        "vaccines": '<path d="m5 19 9-9m-3-3 6 6m-8-3 5-5m1-2 6 6m-3-7 4 4M3 21l3-1-2-2-1 3Z"/>',
        "location_on": '<path d="M20 10c0 5-8 11-8 11S4 15 4 10a8 8 0 1 1 16 0Z"/><circle cx="12" cy="10" r="2.5"/>',
    }
    svg = ('<svg class="metric-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
           'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
           + icons.get(icon, icons["calendar_month"]) + '</svg>')
    st.markdown(
        f'<div class="metric-card {theme}"><div class="metric-head"><div class="metric-label">{escape(label)}</div>'
        f'{svg}</div>'
        f'<div class="metric-value">{escape(str(value))}</div><div class="metric-note">{escape(note)}</div></div>',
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


SERVICE_GUIDANCE = {
    "MODEL_UNAVAILABLE": ("O modelo de linguagem (Ollama) não respondeu. Use **Consultar por filtros "
                          "(funciona sem IA)**, acima do campo de pergunta. Para religar o modelo, "
                          "quem administra o sistema verifica o serviço `ollama` com `docker compose ps`."),
    "MODEL_TIMEOUT": ("O modelo de linguagem demorou demais para responder. Tente de novo em instantes ou use "
                      "**Consultar por filtros (funciona sem IA)**."),
    "MODEL_FAILURE": ("O modelo de linguagem falhou nesta pergunta. Use **Consultar por filtros "
                      "(funciona sem IA)** ou reformule a pergunta."),
    "DATABASE_UNAVAILABLE": ("O banco de dados não respondeu, então nenhuma consulta pode ser feita agora. "
                             "Quem administra o sistema pode rodar `python -m sus_explorer.diagnose`."),
}


def service_guidance(payload: dict) -> str:
    """What the user can do about an unavailable service, with the code for whoever administers it."""
    code = (payload.get("failure") or {}).get("code") or "QUERY_FAILED"
    text = SERVICE_GUIDANCE.get(code, "Um serviço necessário está indisponível.")
    return f"{text} Código: `{code}`."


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
