"""A coleta se mede sozinha: quantas das 8 execuções do dia aconteceram, e com que atraso.

    python -m coletor.cobertura                          # todo dia completo ainda não medido
    python -m coletor.cobertura 2026-11-28 2026-11-29    # dias escolhidos (refaz a linha)

Lê os logs execucoes/dt=D/ do R2 e grava duas tabelas no repositório:
    relatorios/cobertura.csv          1 linha por dia
    relatorios/cobertura_fontes.csv   1 linha por dia x fonte (ok, sem_mudanca, falha...)

Um dia tem 8 blocos de 3 h, começando no horário marcado (00:23, 03:23 ... 21:23 UTC).
Bloco coberto = teve pelo menos uma execução que gravou log. A reserva dispensada não
grava log e não conta: quem cobriu o bloco foi a execução que ela viu.
"""

import argparse
import csv
import json
import os
import sys
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from statistics import mean

from dotenv import load_dotenv

from coletor.armazenamento import Local, r2_do_ambiente

MARCA = time(0, 23)  # o 1º horário do dia; os outros vêm a cada BLOCO
BLOCO = timedelta(hours=3)
ESPERADAS = 8
META = 0.9  # abaixo disso abre issue
# O bloco das 21:23 de D vai até 00:23 de D+1; a sobra cobre a execução que começou
# um pouco antes disso e ainda está gravando o log.
SOBRA = timedelta(minutes=30)
JANELA_DIAS = 7  # olha a última semana: dia que faltou (cron atrasado, job perdido) entra

RELATORIO = Path("relatorios/cobertura.csv")
RELATORIO_FONTES = Path("relatorios/cobertura_fontes.csv")
COLUNAS = [
    "data", "execucoes", "blocos_cobertos", "cobertura_pct",
    "maior_intervalo_h", "atraso_medio_min", "falhas",
]  # fmt: skip
STATUS = ["ok", "sem_mudanca", "falha", "atrasada"]
COLUNAS_FONTES = ["data", "fonte", *STATUS]


def blocos(dia: date) -> list[datetime]:
    """Os 8 horários marcados do dia, em UTC."""
    primeiro = datetime.combine(dia, MARCA, UTC)
    return [primeiro + i * BLOCO for i in range(ESPERADAS)]


def ultimo_dia_completo(agora: datetime) -> date:
    """O dia mais recente cujos 8 blocos já fecharam (às 00:23 + sobra do dia seguinte).

    Volta o relógio 00:23 + sobra: antes das 00:53, "hoje" ainda conta como ontem.
    """
    recuado = agora - SOBRA - timedelta(hours=MARCA.hour, minutes=MARCA.minute)
    return recuado.date() - timedelta(days=1)


def dias_pendentes(agora: datetime, medidos: set[str]) -> list[date]:
    """Dias completos da última semana que ainda não estão no relatório.

    Não depende de quando o cron roda: o schedule do GitHub atrasou 17 h e 22 h em
    01 e 02/12, e "medir ontem" mediu 30/11 duas vezes e pulou 01/12.
    """
    ultimo = ultimo_dia_completo(agora)
    semana = [ultimo - timedelta(days=i) for i in range(JANELA_DIAS - 1, -1, -1)]
    return [dia for dia in semana if dia.isoformat() not in medidos]


def dias_medidos(caminho: Path = RELATORIO) -> set[str]:
    if not caminho.exists():
        return set()
    with caminho.open(newline="", encoding="utf-8") as arquivo:
        return {linha["data"] for linha in csv.DictReader(arquivo)}


def logs_do_dia(armazem, dia: date) -> list[dict]:
    """Logs cujo início cai nos blocos do dia: de D 00:23 até D+1 00:23.

    A execução das 00:10 de D+1 ainda é do bloco das 21:23 de D, e está em dt=D+1.
    """
    inicio, fim = blocos(dia)[0], blocos(dia)[-1] + BLOCO
    logs = [
        json.loads(armazem.ler(chave))
        for d in (dia, dia + timedelta(days=1))
        for chave in armazem.listar(f"execucoes/dt={d:%Y-%m-%d}/")
    ]
    no_dia = [log for log in logs if inicio <= datetime.fromisoformat(log["inicio"]) < fim]
    return sorted(no_dia, key=lambda log: log["inicio"])


def cobertura_dia(armazem, dia: date) -> dict:
    """Resumo de um dia; as contagens por fonte vão em "fontes"."""
    marcas = blocos(dia)
    logs = logs_do_dia(armazem, dia)
    inicios = [datetime.fromisoformat(log["inicio"]) for log in logs]

    # Atraso de cada bloco = a 1ª execução dentro dele menos o horário marcado.
    atrasos = []
    for marca in marcas:
        dentro = [i for i in inicios if marca <= i < marca + BLOCO]
        if dentro:
            atrasos.append(min(dentro) - marca)

    # Maior tempo sem coleta dentro do dia, contando das bordas: dia normal dá 3 h.
    pontos = [marcas[0], *inicios, marcas[-1] + BLOCO]
    maior = max(b - a for a, b in zip(pontos, pontos[1:], strict=False))

    contagem = Counter((r["fonte"], r["status"]) for log in logs for r in log["fontes"])
    fontes = {}
    for (fonte, status), n in contagem.items():
        fontes.setdefault(fonte, dict.fromkeys(STATUS, 0))[status] = n

    return {
        "data": dia.isoformat(),
        "execucoes": len(inicios),
        "blocos_cobertos": len(atrasos),
        "cobertura_pct": round(100 * len(atrasos) / ESPERADAS, 1),
        "maior_intervalo_h": round(maior.total_seconds() / 3600, 1),
        "atraso_medio_min": (
            round(mean(a.total_seconds() for a in atrasos) / 60, 1) if atrasos else ""
        ),
        "falhas": sum(n for (_, status), n in contagem.items() if status == "falha"),
        "fontes": fontes,
    }


def linhas_fontes(resumo: dict) -> list[dict]:
    return [
        {"data": resumo["data"], "fonte": fonte, **contagens}
        for fonte, contagens in sorted(resumo["fontes"].items())
    ]


def gravar_csv(caminho: Path, colunas: list[str], novas: list[dict]) -> None:
    """Acrescenta as linhas e troca as dos dias já presentes: rodar 2x dá o mesmo arquivo."""
    dias = {linha["data"] for linha in novas}
    antigas = []
    if caminho.exists():
        with caminho.open(newline="", encoding="utf-8") as arquivo:
            antigas = [linha for linha in csv.DictReader(arquivo) if linha["data"] not in dias]
    linhas = sorted(antigas + novas, key=lambda linha: (linha["data"], linha.get("fonte", "")))
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with caminho.open("w", newline="", encoding="utf-8") as arquivo:
        escritor = csv.DictWriter(arquivo, fieldnames=colunas, extrasaction="ignore")
        escritor.writeheader()
        escritor.writerows(linhas)


def tabela_markdown(resumos: list[dict]) -> str:
    """Para o Step Summary: o dia e, embaixo, as fontes que falharam em algum momento."""
    linhas = [
        "| dia | execuções | blocos | cobertura | maior intervalo | atraso médio | falhas |",
        "|---|--:|--:|--:|--:|--:|--:|",
    ]
    for r in resumos:
        atraso = f"{r['atraso_medio_min']} min" if r["atraso_medio_min"] != "" else "—"
        linhas.append(
            f"| {r['data']} | {r['execucoes']} | {r['blocos_cobertos']}/{ESPERADAS} "
            f"| {r['cobertura_pct']}% | {r['maior_intervalo_h']} h | {atraso} | {r['falhas']} |"
        )
    falhas = [
        (r["data"], f, c) for r in resumos for f, c in sorted(r["fontes"].items()) if c["falha"]
    ]
    if falhas:
        linhas += ["", "| dia | fonte | ok | sem_mudanca | falha |", "|---|---|--:|--:|--:|"]
        for dia, fonte, c in falhas:
            linhas.append(f"| {dia} | {fonte} | {c['ok']} | {c['sem_mudanca']} | {c['falha']} |")
    return "\n".join(linhas) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m coletor.cobertura")
    parser.add_argument(
        "dias", nargs="*", type=date.fromisoformat, help="AAAA-MM-DD; padrão: os pendentes"
    )
    parser.add_argument("--local", action="store_true", help="lê de dados/ e não do R2")
    args = parser.parse_args(argv)

    load_dotenv()
    armazem = Local() if args.local else r2_do_ambiente()
    dias = args.dias or dias_pendentes(datetime.now(UTC), dias_medidos())
    resumos = [cobertura_dia(armazem, dia) for dia in dias]

    gravar_csv(RELATORIO, COLUNAS, resumos)
    gravar_csv(RELATORIO_FONTES, COLUNAS_FONTES, [ln for r in resumos for ln in linhas_fontes(r)])
    tabela = tabela_markdown(resumos) if resumos else "nenhum dia pendente\n"
    print(tabela)

    resumo = os.environ.get("GITHUB_STEP_SUMMARY")
    if resumo:
        with open(resumo, "a", encoding="utf-8") as arquivo:
            arquivo.write(tabela)
    # Dias abaixo da meta: o workflow abre uma issue com eles. Não é falha do job.
    abaixo = [r["data"] for r in resumos if r["cobertura_pct"] < META * 100]
    saida = os.environ.get("GITHUB_OUTPUT")
    if saida:
        with open(saida, "a", encoding="utf-8") as arquivo:
            arquivo.write(f"dias={' '.join(r['data'] for r in resumos)}\n")
            arquivo.write(f"abaixo_da_meta={' '.join(abaixo)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
