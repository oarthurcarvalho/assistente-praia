"""Histórico horário do Open-Meteo por célula da grade: um arquivo por ano no R2.

    python -m historico.openmeteo --plano              # células, peso e tempo; não baixa
    python -m historico.openmeteo                      # baixa o que falta (todos os modelos)
    python -m historico.openmeteo --modelos mfwam      # só um
    python -m historico.openmeteo --conferir           # horas por célula e anos faltando

Chave: historico/openmeteo/<modelo>/<celula>/<ano>.json.gz
Pode parar e rodar de novo: ano passado que já está no R2 não é baixado outra vez.
O ano corrente é sempre baixado de novo (ainda está crescendo).

Medido em 01/12/2026 (do PC):
  MF-WAM: começa em 2021-10-01 03:00 UTC; swell secundário, período de pico e temperatura
          da água vêm 100% nulos no histórico. 8 praias = 5 células (0,083°).
  ERA5-ocean: altura, período e direção desde 1979 (1940 vazio). 8 praias = 2 células (0,5°).
  ERA5 (tempo): 5 dias de atraso. Em terra 3 células (0,25°), no mar 2. Chuva vem da
          célula de terra, vento da de mar: a de terra de Copacabana fica no interior.

Dados: Open-Meteo.com (MF-WAM: Météo-France; ERA5: Copernicus/ECMWF), CC-BY 4.0.
"""

import argparse
import gzip
import json
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import httpx
from dotenv import load_dotenv

from coletor.armazenamento import Local, json_gz, r2_do_ambiente
from coletor.praias import carregar_praias
from coletor.rede import baixar, criar_cliente

MARINE = "https://marine-api.open-meteo.com/v1/marine"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"

MODELOS = {
    # O mesmo modelo que o app mostra: treinar nele evita diferença entre treino e produção.
    "mfwam": {
        "url": MARINE,
        "inicio": date(2021, 10, 1),
        "params": {"models": "meteofrance_wave"},
        "hourly": [
            "wave_height", "wave_direction", "wave_period",
            "wind_wave_height", "wind_wave_direction", "wind_wave_period",
            "swell_wave_height", "swell_wave_direction", "swell_wave_period",
        ],
    },
    # 45 anos para o percentil 95 da ressaca. Grade grossa, só onda total.
    "era5_ocean": {
        "url": MARINE,
        "inicio": date(1980, 1, 1),
        "params": {"models": "era5_ocean"},
        "hourly": ["wave_height", "wave_period", "wave_direction"],
    },
    # Chuva das últimas 72 h é o que explica a balneabilidade (rótulos do INEA desde 2011).
    "era5_terra": {
        "url": ARCHIVE,
        "inicio": date(2016, 1, 1),
        "params": {"models": "era5", "cell_selection": "land"},
        "hourly": [
            "precipitation", "rain", "temperature_2m", "relative_humidity_2m", "cloud_cover",
        ],
    },
    "era5_mar": {
        "url": ARCHIVE,
        "inicio": date(2016, 1, 1),
        "params": {"models": "era5", "cell_selection": "sea"},
        "hourly": ["wind_speed_10m", "wind_direction_10m", "wind_gusts_10m"],
    },
}  # fmt: skip

# Limites do plano gratuito: 600/min, 5.000/h, 10.000/dia, contando o peso (ver peso()).
# 250/min deixa folga para o coletor, que roda no mesmo IP se for o mesmo runner.
PESO_POR_MINUTO = 250


@dataclass(frozen=True)
class Celula:
    """Uma célula da grade: o ponto que a API usou e as praias que caem nela."""

    lat: float
    lon: float
    praias: tuple[str, ...]
    pedido: tuple[float, float]  # coordenada de uma praia da célula: é ela que vai no pedido

    @property
    def nome(self) -> str:
        return f"lat{self.lat:.3f}_lon{self.lon:.3f}"


def peso(locais: int, variaveis: int, inicio: date, fim: date) -> float:
    """Quantas chamadas o Open-Meteo conta: cada local à parte, e cada um vale
    max(1, variáveis/10) x max(1, dias/14). Um ano de 1 célula com até 10 variáveis ≈ 26.
    """
    dias = (fim - inicio).days + 1
    return locais * max(1.0, variaveis / 10) * max(1.0, dias / 14)


def descobrir_celulas(modelo: str, praias: list[dict], cliente: httpx.Client) -> list[Celula]:
    """Pede 1 dia para as 8 praias e agrupa pela coordenada que a API devolveu."""
    config = MODELOS[modelo]
    dia = config["inicio"] + timedelta(days=30)  # um dia que com certeza tem dado
    params = {
        **config["params"],
        "latitude": ",".join(str(p["lat"]) for p in praias),
        "longitude": ",".join(str(p["lon"]) for p in praias),
        "hourly": config["hourly"][0],
        "start_date": dia.isoformat(),
        "end_date": dia.isoformat(),
    }
    resposta = baixar(config["url"], cliente, params=params).json()
    grupos = defaultdict(list)
    for praia, ponto in zip(praias, resposta, strict=True):
        grupos[(round(ponto["latitude"], 3), round(ponto["longitude"], 3))].append(praia)
    return [
        Celula(lat, lon, tuple(p["chave"] for p in membros), (membros[0]["lat"], membros[0]["lon"]))
        for (lat, lon), membros in sorted(grupos.items())
    ]


def anos(inicio: date, fim: date) -> list[tuple[int, date, date]]:
    """Cortes de 1 ano civil: o primeiro e o último podem ser parciais."""
    return [
        (ano, max(inicio, date(ano, 1, 1)), min(fim, date(ano, 12, 31)))
        for ano in range(inicio.year, fim.year + 1)
    ]


def chave_historico(modelo: str, celula: Celula, ano: int) -> str:
    return f"historico/openmeteo/{modelo}/{celula.nome}/{ano}.json.gz"


def baixar_historico(
    modelo: str, celula: Celula, inicio: date, fim: date, cliente: httpx.Client
) -> dict:
    """Envelope com a resposta inteira de um período numa célula (fim incluído)."""
    config = MODELOS[modelo]
    params = {
        **config["params"],
        "latitude": celula.pedido[0],
        "longitude": celula.pedido[1],
        "hourly": ",".join(config["hourly"]),
        "start_date": inicio.isoformat(),
        "end_date": fim.isoformat(),
    }
    resposta = baixar(config["url"], cliente, params=params)
    return {
        "fonte": f"historico_{modelo}",
        "coletado_em": datetime.now(UTC).isoformat(),
        "url": str(resposta.url),
        "celula": {"lat": celula.lat, "lon": celula.lon, "praias": list(celula.praias)},
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "resposta": resposta.json(),
    }


def planejar(armazem, modelo: str, celulas: list[Celula], fim: date) -> list[dict]:
    """O que falta baixar: todo ano ausente do R2, mais o ano de `fim` (ainda crescendo)."""
    config = MODELOS[modelo]
    tarefas = []
    for celula in celulas:
        prontas = set(armazem.listar(f"historico/openmeteo/{modelo}/{celula.nome}/"))
        for ano, ini, fim_ano in anos(config["inicio"], fim):
            chave = chave_historico(modelo, celula, ano)
            if chave in prontas and ano < fim.year:
                continue
            tarefas.append(
                {
                    "modelo": modelo, "celula": celula, "ano": ano, "inicio": ini, "fim": fim_ano,
                    "chave": chave, "peso": peso(1, len(config["hourly"]), ini, fim_ano),
                }
            )  # fmt: skip
    return tarefas


def baixar_tudo(tarefas: list[dict], cliente, armazem, dormir=time.sleep) -> list[dict]:
    """Baixa em ritmo: depois de cada pedido, espera o tempo que o peso dele "custa".

    Uma tarefa que falha (depois das 3 tentativas do baixar) não para as outras:
    fica de fora do R2 e a próxima execução tenta de novo.
    """
    resultados = []
    for i, t in enumerate(tarefas, 1):
        rotulo = f"[{i}/{len(tarefas)}] {t['modelo']} {t['celula'].nome} {t['ano']}"
        try:
            envelope = baixar_historico(t["modelo"], t["celula"], t["inicio"], t["fim"], cliente)
            conteudo = json_gz(envelope)
            armazem.salvar(t["chave"], conteudo)
            horas = len(envelope["resposta"]["hourly"]["time"])
            resultados.append({**t, "status": "ok", "horas": horas, "bytes": len(conteudo)})
            print(f"{rotulo}: {horas} h, {len(conteudo) / 1024:.0f} KB")
        except Exception as erro:  # mesmo motivo do coletor.rodar.tentar
            resultados.append({**t, "status": "falha", "erro": repr(erro)[:300]})
            print(f"{rotulo}: FALHA {erro!r}"[:300])
        dormir(t["peso"] / PESO_POR_MINUTO * 60)
    return resultados


def horas_com_dado(envelope: dict) -> int:
    """Horas em que a 1ª variável veio preenchida (nulo = o modelo não tinha a hora)."""
    hourly = envelope["resposta"]["hourly"]
    primeira = next(k for k in hourly if k != "time")
    return sum(valor is not None for valor in hourly[primeira])


def conferir(armazem, modelo: str, celulas: list[Celula], fim: date) -> list[dict]:
    """Por célula: anos faltando e total de horas com dado (o "pronto quando" da terça)."""
    linhas = []
    for celula in celulas:
        faltando, horas = [], 0
        for ano, _, _ in anos(MODELOS[modelo]["inicio"], fim):
            conteudo = armazem.ler(chave_historico(modelo, celula, ano))
            if conteudo is None:
                faltando.append(ano)
            else:
                horas += horas_com_dado(json.loads(gzip.decompress(conteudo)))
        linhas.append(
            {"modelo": modelo, "celula": celula.nome, "praias": ",".join(celula.praias),
             "horas": horas, "anos_faltando": faltando}
        )  # fmt: skip
    return linhas


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m historico.openmeteo")
    parser.add_argument("--modelos", nargs="+", choices=list(MODELOS), default=list(MODELOS))
    parser.add_argument("--fim", type=date.fromisoformat, help="último dia (padrão: ontem)")
    parser.add_argument("--plano", action="store_true", help="só mostra células, peso e tempo")
    parser.add_argument("--conferir", action="store_true", help="horas e anos faltando no R2")
    parser.add_argument("--local", action="store_true", help="grava em dados/ e não no R2")
    args = parser.parse_args(argv)

    load_dotenv()
    armazem = Local() if args.local else r2_do_ambiente()
    fim = args.fim or datetime.now(UTC).date() - timedelta(days=1)
    praias = carregar_praias()

    with criar_cliente() as cliente:
        celulas = {m: descobrir_celulas(m, praias, cliente) for m in args.modelos}
        for modelo, lista in celulas.items():
            for c in lista:
                print(f"{modelo:11} {c.nome}  {', '.join(c.praias)}")

        if args.conferir:
            for modelo, lista in celulas.items():
                for linha in conferir(armazem, modelo, lista, fim):
                    print(f"{linha['modelo']:11} {linha['celula']} {linha['horas']:>7} h  "
                          f"faltando: {linha['anos_faltando'] or 'nada'}")  # fmt: skip
            return 0

        tarefas = [t for m, lista in celulas.items() for t in planejar(armazem, m, lista, fim)]
        total = sum(t["peso"] for t in tarefas)
        for modelo in args.modelos:
            das = [t for t in tarefas if t["modelo"] == modelo]
            print(f"{modelo:11} {len(das):4} pedidos  peso {sum(t['peso'] for t in das):7.0f}")
        print(
            f"total: {len(tarefas)} pedidos, peso {total:.0f}, ~{total / PESO_POR_MINUTO:.0f} min"
        )
        if args.plano:
            return 0

        resultados = baixar_tudo(tarefas, cliente, armazem)
    falhas = [r for r in resultados if r["status"] == "falha"]
    print(f"{len(resultados) - len(falhas)} ok, {len(falhas)} falhas")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
