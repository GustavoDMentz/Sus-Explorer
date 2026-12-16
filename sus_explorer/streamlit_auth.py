"""Streamlit gate: nothing below it runs, and no data is read, without access."""
from __future__ import annotations

import os
import threading
import time
from uuid import uuid4

import streamlit as st

from .auth import AccessError, LockedOut, access_mode, authenticate, load_users, session_valid

_ACTIVE: dict[str, float] = {}
_ACTIVE_LOCK = threading.Lock()


def _session_id() -> str:
    return st.session_state.setdefault("_session_id", str(uuid4()))


def _register(now: float) -> bool:
    limit = int(os.getenv("SUS_MAX_SESSIONS", "20"))
    with _ACTIVE_LOCK:
        for key, seen in list(_ACTIVE.items()):
            if now - seen > 30 * 60:
                del _ACTIVE[key]
        sid = _session_id()
        if sid not in _ACTIVE and len(_ACTIVE) >= limit:
            return False
        _ACTIVE[sid] = now
        return True


def require_access() -> dict:
    """The current user ({'user', 'role'}); stops the script otherwise."""
    try:
        mode = access_mode()
    except AccessError as exc:
        st.error(f"Configuração de acesso recusada: {exc}.")
        st.stop()
    if mode == "local":
        return {"user": "local", "role": "admin"}
    now = time.monotonic()
    session = st.session_state.get("auth")
    if session and session_valid(session, now) and _register(now):
        session["last_seen"] = now
        return session
    if session:
        st.session_state.clear()
        st.info("Sessão encerrada. Entre novamente.")
    try:
        users = load_users(os.getenv("SUS_AUTH_USERS_FILE"))
    except AccessError as exc:
        st.error(f"Configuração de acesso recusada: {exc}.")
        st.stop()
    st.subheader("Entrar no SUS Explorer")
    with st.form("login"):
        name = st.text_input("Usuário", key="login_user")
        password = st.text_input("Senha", type="password", key="login_password")
        submitted = st.form_submit_button("Entrar")
    if submitted:
        try:
            role = authenticate(name, password, users, now=now)
        except LockedOut as exc:
            st.error(str(exc))
            st.stop()
        if role is None:
            st.error("Usuário ou senha inválidos.")
        elif not _register(now):
            st.error("Limite de sessões simultâneas atingido. Tente mais tarde.")
        else:
            for key in list(st.session_state.keys()):  # fresh state after login
                if key != "_session_id":
                    del st.session_state[key]
            st.session_state["auth"] = {"user": name.strip().casefold(), "role": role,
                                        "started": now, "last_seen": now}
            st.rerun()
    st.stop()


def logout_button() -> None:
    if st.session_state.get("auth") and st.sidebar.button("Sair", key="logout"):
        with _ACTIVE_LOCK:
            _ACTIVE.pop(_session_id(), None)
        st.session_state.clear()
        st.rerun()
