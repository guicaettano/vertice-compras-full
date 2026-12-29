"""Renovação OAuth da conexão TagPlus usada pela consulta de vendas."""
import re
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock
from uuid import UUID

import httpx

from app.catalog.monthly_erp import tagplus_client, tagplus_connection, valid_tagplus_access
from app.catalog.stock_erp import ERPUnavailable, source_env_values, source_timestamp

OAUTH_VARIABLES = re.compile(r"^\s*(?:export\s+)?(TAGPLUS_CLIENT_ID|TAGPLUS_CLIENT_SECRET)\s*=(.*)$")
_refresh_lock = Lock()


def _refresh(path: Path, refresh_token: str, now: datetime) -> dict:
    keys = source_env_values(path, OAUTH_VARIABLES)
    if not all(keys.get(name) for name in ("TAGPLUS_CLIENT_ID", "TAGPLUS_CLIENT_SECRET")):
        raise ERPUnavailable("Configure as credenciais OAuth TagPlus no arquivo de conexão do servidor.")

    try:
        with tagplus_client() as oauth:
            response = oauth.post("/oauth2/token", data={
                "grant_type": "refresh_token", "refresh_token": refresh_token,
                "client_id": keys["TAGPLUS_CLIENT_ID"], "client_secret": keys["TAGPLUS_CLIENT_SECRET"],
            }, headers={"Accept": "application/json"})
            response.raise_for_status()
            token = response.json()
    except (httpx.HTTPError, ValueError):
        raise ERPUnavailable("O TagPlus não conseguiu renovar a conexão de vendas. Se a autorização expirou, reconecte a loja.") from None

    if not isinstance(token, dict):
        raise ERPUnavailable("O TagPlus devolveu uma credencial inválida na renovação.")
    lifetime = token.get("expires_in")
    if type(lifetime) is not int or not 0 < lifetime <= 366 * 86_400:
        raise ERPUnavailable("O TagPlus devolveu uma validade inválida na renovação.")
    access, refresh, scheme = (token.get(field) for field in ("access_token", "refresh_token", "token_type"))
    if (not isinstance(access, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", access)
            or not isinstance(refresh, str) or not re.fullmatch(r"[!-~]{1,8192}", refresh)
            or not isinstance(scheme, str) or scheme.lower() != "bearer"):
        raise ERPUnavailable("O TagPlus devolveu uma credencial inválida na renovação.")
    return {
        "access_token": access, "refresh_token": refresh, "token_type": "bearer",
        "expires_at": (now + timedelta(seconds=lifetime)).isoformat(),
    }


def _save(client: httpx.Client, store_id: str, connection_id: str, updated_at: str, token: dict) -> None:
    # Compare only non-secret identifiers in the URL. Retry the same conditional write on transport errors.
    params = {"store_id": f"eq.{store_id}", "id": f"eq.{connection_id}",
              "updated_at": f"eq.{updated_at}", "select": "id,store_id"}
    for _ in range(2):
        try:
            response = client.patch("tagplus_connections", params=params, json=token,
                                    headers={"Prefer": "return=representation"})
            if response.status_code >= 500:
                continue
            response.raise_for_status()
            if response.json() == [{"id": connection_id, "store_id": store_id}]:
                return
            break
        except httpx.TransportError:
            continue
        except (httpx.HTTPError, ValueError):
            break
    raise ERPUnavailable("Não foi possível salvar a credencial renovada do TagPlus.")


def renewable_tagplus_access(client: httpx.Client, store_id: str, path: Path, now: datetime,
                             *, rejected_token: str | None = None) -> str:
    connection = tagplus_connection(client, store_id)
    if (access := valid_tagplus_access(connection, now)) and access != rejected_token:
        return access

    with _refresh_lock:
        connection = tagplus_connection(client, store_id, renewal=True)
        if (access := valid_tagplus_access(connection, now)) and access != rejected_token:
            return access
        try:
            connection_id = str(UUID(connection["id"]))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise ERPUnavailable("O identificador da conexão TagPlus é inválido.") from None
        updated_at = source_timestamp(connection.get("updated_at"))
        refresh = connection.get("refresh_token")
        if updated_at is None or not isinstance(refresh, str) or not re.fullmatch(r"[!-~]{1,8192}", refresh):
            raise ERPUnavailable("A conexão TagPlus da loja não possui uma credencial de renovação válida.")
        try:
            token = _refresh(path, refresh, now)
            _save(client, store_id, connection_id, updated_at.isoformat(), token)
        except ERPUnavailable:
            # Another process may have consumed the same refresh token or already saved this rotation.
            latest = valid_tagplus_access(tagplus_connection(client, store_id), now)
            if latest and latest not in (access, rejected_token):
                return latest
            raise
        return token["access_token"]
