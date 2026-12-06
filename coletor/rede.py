"""Acesso HTTP do coletor: um cliente educado e downloads com novas tentativas."""

import time
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

USER_AGENT = "assistente-praia/0.1 (+https://github.com/oarthurcarvalho/assistente-praia)"
TIMEOUT_S = 20
TENTATIVAS = 3
ESPERAS_S = (1, 4)  # pausa antes da 2ª e da 3ª tentativa (5xx e erro de rede)
# 429 costuma ser limite por minuto: esperar 1 s e 4 s gasta as 3 tentativas no mesmo minuto.
# No runner do GitHub o IP é compartilhado, e outro usuário pode ter estourado o limite.
ESPERA_429_S = 60
ESPERA_MAXIMA_S = 120  # teto para o Retry-After de um pedido

# Fim do tempo da execução inteira (em time.monotonic). Sem ele, as esperas se somam: em
# 06/12, 429 no api.open-meteo.com fez 2 fontes × 3 tentativas × 2 min (e a segunda chance)
# passarem dos 10 min do job, que foi cancelado sem gravar log nem estado.
_fim: ContextVar[float | None] = ContextVar("fim", default=None)


class SemTempo(Exception):
    """Não cabe mais um pedido: a fonte falha e a próxima execução tenta de novo."""


@contextmanager
def tempo_maximo(segundos: float):
    """Dentro do bloco, baixar() não começa pedido nem espera além de `segundos`."""
    marca = _fim.set(time.monotonic() + segundos)
    try:
        yield
    finally:
        _fim.reset(marca)


def _estoura(espera: float = 0) -> bool:
    fim = _fim.get()
    return fim is not None and time.monotonic() + espera > fim


def criar_cliente() -> httpx.Client:
    """Um cliente só para a execução inteira: reaproveita conexões e leva o User-Agent."""
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT_S,
        follow_redirects=True,  # o httpx, ao contrário do requests, não segue sozinho
    )


def _passageiro(status: int) -> bool:
    """429 (pediu para esperar) e 5xx (servidor com problema) costumam passar."""
    return status == 429 or status >= 500


def _espera(resposta: httpx.Response | None, tentativa: int) -> float:
    """Quanto esperar antes da próxima tentativa; no 429 respeita o Retry-After."""
    if resposta is None or resposta.status_code != 429:
        return ESPERAS_S[tentativa - 1]
    pedido = resposta.headers.get("Retry-After", "")
    segundos = float(pedido) if pedido.isdigit() else ESPERA_429_S
    return min(segundos, ESPERA_MAXIMA_S)


def baixar(url: str, cliente: httpx.Client, params: dict | None = None) -> httpx.Response:
    """GET com até 3 tentativas em 429, 5xx e erro de rede; outro 4xx falha na hora.

    Na última tentativa a exceção sobe: quem chama decide o que fazer com a falha. Dentro
    de tempo_maximo(), desiste antes (com o último erro) se a espera passaria do fim.
    """
    for tentativa in range(1, TENTATIVAS + 1):
        if _estoura():
            raise SemTempo(f"tempo da execução acabou antes de pedir {url}")
        ultima = tentativa == TENTATIVAS
        resposta = None
        try:
            resposta = cliente.get(url, params=params)
        except httpx.TransportError:  # timeout, DNS, conexão recusada ou cortada
            if ultima or _estoura(_espera(None, tentativa)):
                raise
        else:
            if (
                ultima
                or not _passageiro(resposta.status_code)
                or _estoura(_espera(resposta, tentativa))  # esperar passaria do fim
            ):
                resposta.raise_for_status()  # 4xx/5xx viram HTTPStatusError
                return resposta
        time.sleep(_espera(resposta, tentativa))
    raise AssertionError("inalcançável: a última tentativa sempre devolve ou levanta")
