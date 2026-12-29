"""Dependências da aplicação FastAPI."""
from ipaddress import ip_address
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.config import Settings
from app.models.database import Database


def settings(request: Request) -> Settings:
    """Retorna a configuração da instância que recebeu a requisição."""
    return request.app.state.settings


def database(request: Request) -> Database:
    """Retorna o gerenciador de sessões da aplicação."""
    return request.app.state.database


def is_loopback(address: str | None) -> bool:
    try:
        return bool(address and ip_address(address).is_loopback)
    except ValueError:
        return False


def check_browser_origin(request: Request, host: str) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origins = request.headers.getlist("origin")
    sites = request.headers.getlist("sec-fetch-site")
    denied = HTTPException(403, "Use a página da mesma origem local para alterar uma reposição.")
    if any(site not in {"same-origin", "none"} for site in sites):
        raise denied
    if not origins:
        return
    if len(origins) != 1 or any(character in origins[0] for character in " \t\r\n,\\?#@%"):
        raise denied
    try:
        original = urlsplit(origins[0])
        expected = urlsplit(f"{request.url.scheme}://{host}")
        default_port = 443 if expected.scheme == "https" else 80
        original_port = original.port if original.port is not None else default_port
        expected_port = expected.port if expected.port is not None else default_port
        incoming = (original.scheme, original.hostname, original_port)
        local = (expected.scheme, expected.hostname, expected_port)
        if incoming == local and not original.path:
            return
    except ValueError:
        pass
    raise denied


def local_replenishments(request: Request) -> None:
    """Limita o piloto ao endereço local, inclusive pelo cabeçalho Host."""
    hosts = request.headers.getlist("host")
    forwarded = any(
        header.startswith("x-forwarded-") or header in {
            "forwarded", "via", "x-real-ip", "x-original-host", "x-client-ip", "cf-connecting-ip", "true-client-ip",
        }
        for header in request.headers.keys()
    )
    if request.client and is_loopback(request.client.host) and len(hosts) == 1 and not forwarded:
        host = hosts[0]
        try:
            if not any(character in host for character in " \t\r\n,/\\?#@%"):
                address = urlsplit("//" + host)
                if address.hostname == "localhost" or is_loopback(address.hostname):
                    # Valida também a porta quando estiver presente.
                    _ = address.port
                    check_browser_origin(request, host)
                    return
        except ValueError:
            pass
    raise HTTPException(403, "Reposições está disponível apenas por conexão local direta.")

