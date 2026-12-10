"""Quando uma falha vira alerta: a mesma fonte sem coleta boa por tempo demais.

Uma falha isolada (o SiMCosta com 502 por 6 h, um handshake do Open-Meteo que esgota) só
fica no log: a execução seguinte tenta de novo e quase sempre resolve. Se todo vermelho
virasse email, em uma semana ninguém lê mais email nenhum.

Quem avisa é o healthchecks.io, a partir do código de saída (ver .github/workflows/coleta.yml):
  saída 0 -> ping normal;  saída ≠ 0 -> ping /fail, email na hora.
  nenhum ping em 3 h + 3 h de tolerância -> email (o Pi sem rede de 29/11).
"""

from datetime import datetime, timedelta

from coletor.openmeteo import TIPOS

# Fonte -> quanto tempo sem coleta boa até virar alerta.
LIMITES = {
    # Vão em toda execução (a cada 3 h): 9 h = 3 execuções seguidas sem previsão.
    **{f"openmeteo_{tipo}": timedelta(hours=9) for tipo in TIPOS},
    # Diárias, ou 2x por dia no CHM: 36 h = o prazo do dia perdido e mais meio dia.
    # O boletim da OMM é consultado a cada 3 h; sem_mudanca conta como coleta boa. Parse
    # quebrado (qua 9) deixa a fonte em falha a cada execução: 12 h assim viram alerta.
    "boletim_omm": timedelta(hours=12),
    "avisos_chm": timedelta(hours=36),
    "boia_rj4": timedelta(hours=36),
    "ioc_niteroi": timedelta(hours=36),
}


def atrasadas(agora: datetime, ultimas: dict[str, str]) -> list[dict]:
    """Fontes cuja última coleta boa passou do limite, já no formato de linha do log.

    Fonte que nunca deu certo não entra: sem histórico não há atraso (a 1ª execução
    depois desta mudança grava o ponto de partida).
    """
    linhas = []
    for fonte, limite in LIMITES.items():
        if fonte not in ultimas:
            continue
        parada = agora - datetime.fromisoformat(ultimas[fonte])
        if parada > limite:
            horas = round(parada.total_seconds() / 3600)
            linhas.append(
                {"fonte": fonte, "status": "atrasada", "motivo": f"sem coleta boa há {horas} h"}
            )
    return linhas
