"""Uma semana de coleta medida: volume, mudanças, duração, minutos de Actions e custo.

    python -m coletor.semana                          # os últimos 7 dias completos
    python -m coletor.semana --inicio 2026-12-01      # 7 dias a partir de uma data

Lê os logs de execucoes/ do R2 (o mesmo recorte de dia da cobertura, 00:23 a 00:23 UTC),
o relatorios/cobertura.csv e a API pública do GitHub, e grava relatorios/semana_<início>.md.

Cada número medido fica ao lado da estimativa do plano (praia-plano-assistente.pdf, seções
6.1 e 11.1, de 16/11/2026): o que muda entre os dois é o que vale contar.
"""

import argparse
import csv
import math
import os
import sys
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
from dotenv import load_dotenv

from coletor.armazenamento import r2_do_ambiente
from coletor.cobertura import RELATORIO, logs_do_dia, ultimo_dia_completo
from coletor.execucao import chave_execucao
from coletor.rede import baixar, criar_cliente

REPOSITORIO = "oarthurcarvalho/assistente-praia"
LOG = "log de execução"  # pseudo-fonte: os próprios logs também ocupam espaço
MB = 1_000_000
DIAS_MES = 30

# Linha da tabela 6.1 do plano -> (fontes da coleta, MB/mês estimado).
PLANO = {
    "Open-Meteo mar": (("openmeteo_mar", "openmeteo_multimodelo"), 7),
    "Open-Meteo tempo": (("openmeteo_tempo_mar", "openmeteo_tempo_terra"), 5),
    "Boletim da OMM": (("avisos_omm", "boletim_omm"), 0.5),
    "Página do CHM": (("avisos_chm",), 20),
    "Boia RJ-4": (("boia_rj4",), 1),
    "Marégrafo IOC": (("ioc_niteroi",), 1),
    "Log de execução": ((LOG,), 1),
}
MUDA_POR_HASH = ("avisos_omm", "boletim_omm", "avisos_chm")  # gravam só quando mudam
ACTIONS_MIN_MES_PLANO = 450
UMA_VEZ = ("historico", "diagnostico")  # cargas manuais: não entram na projeção do mês
COTA_R2_BYTES = 10 * 1000**3  # 10 GB grátis, divididos com o Brawl Stars
COTA_ESCRITAS_MES = 1_000_000
ESTADO_POR_EXECUCAO = 2  # hashes.json e ultimas_coletas.json, regravados a cada execução


def logs_da_semana(armazem, inicio: date, dias: int) -> list[dict]:
    return [log for i in range(dias) for log in logs_do_dia(armazem, inicio + timedelta(i))]


def por_fonte(logs: list[dict], tamanho_dos_logs: dict[str, int]) -> dict[str, dict]:
    """fonte -> contagem por status e bytes gravados. Os logs entram como uma fonte a mais."""
    fontes: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    for log in logs:
        for r in log["fontes"]:
            fontes[r["fonte"]][r["status"]] += 1
            fontes[r["fonte"]]["bytes"] += r.get("bytes") or 0
        chave = chave_execucao(datetime.fromisoformat(log["inicio"]))
        fontes[LOG]["ok"] += 1
        fontes[LOG]["bytes"] += tamanho_dos_logs.get(chave, 0)
    return fontes


def linhas_plano(fontes: dict[str, dict], dias: int) -> list[dict]:
    """Uma linha por linha do plano: MB na semana, projeção do mês e a estimativa."""
    linhas = []
    for nome, (membros, estimado) in PLANO.items():
        semana = sum(fontes.get(f, {}).get("bytes", 0) for f in membros) / MB
        linhas.append(
            {
                "linha": nome,
                "mb_semana": semana,
                "mb_mes": semana / dias * DIAS_MES,
                "mb_mes_plano": estimado,
            }
        )
    return linhas


def duracoes(logs: list[dict]) -> dict:
    segundos = [log["duracao_s"] for log in logs]
    return {
        "execucoes": len(segundos),
        "media_s": sum(segundos) / len(segundos) if segundos else 0,
        "maxima_s": max(segundos, default=0),
    }


def cobertura_da_semana(inicio: date, dias: int, caminho: Path = RELATORIO) -> dict:
    """Média da cobertura e do atraso nos dias da semana que o relatório já mediu."""
    datas = {(inicio + timedelta(i)).isoformat() for i in range(dias)}
    with caminho.open(newline="", encoding="utf-8") as arquivo:
        linhas = [ln for ln in csv.DictReader(arquivo) if ln["data"] in datas]
    if not linhas:
        return {"dias_medidos": 0, "cobertura_pct": None, "atraso_min": None}
    atrasos = [float(ln["atraso_medio_min"]) for ln in linhas if ln["atraso_medio_min"]]
    return {
        "dias_medidos": len(linhas),
        "cobertura_pct": sum(float(ln["cobertura_pct"]) for ln in linhas) / len(linhas),
        "atraso_min": sum(atrasos) / len(atrasos) if atrasos else None,
        "maior_intervalo_h": max(float(ln["maior_intervalo_h"]) for ln in linhas),
    }


def buscar_runs(cliente: httpx.Client, inicio: date, fim: date) -> list[dict]:
    """Execuções de todos os workflows criadas entre `inicio` e `fim` (UTC, inclusive)."""
    url = f"https://api.github.com/repos/{REPOSITORIO}/actions/runs"
    runs, pagina = [], 1
    while True:
        params = {"created": f"{inicio}..{fim}", "per_page": 100, "page": pagina}
        corpo = baixar(url, cliente, params=params).json()
        runs += corpo["workflow_runs"]
        if len(runs) >= corpo["total_count"] or not corpo["workflow_runs"]:
            return runs
        pagina += 1


def minutos_actions(runs: list[dict]) -> dict[str, dict]:
    """workflow -> execuções e minutos. O GitHub cobra cada job arredondado para cima;
    todos os nossos workflows têm um job só, então o arredondamento é por execução."""
    total: dict[str, dict] = defaultdict(lambda: {"execucoes": 0, "minutos": 0})
    for run in runs:
        if run.get("status") != "completed" or not run.get("run_started_at"):
            continue
        inicio = datetime.fromisoformat(run["run_started_at"])
        fim = datetime.fromisoformat(run["updated_at"])
        total[run["name"]]["execucoes"] += 1
        total[run["name"]]["minutos"] += max(1, math.ceil((fim - inicio).total_seconds() / 60))
    return dict(total)


def escritas_por_mes(fontes: dict[str, dict], execucoes: int, dias: int) -> float:
    """Escritas no R2: cada arquivo bruto (status ok), cada log e o estado de cada execução."""
    arquivos = sum(c.get("ok", 0) for c in fontes.values())  # inclui os logs
    return (arquivos + ESTADO_POR_EXECUCAO * execucoes) / dias * DIAS_MES


def tabela_markdown(medidas: dict) -> str:
    inicio, dias = medidas["inicio"], medidas["dias"]
    fim = inicio + timedelta(days=dias - 1)
    cob, dur = medidas["cobertura"], medidas["duracoes"]
    linhas = [
        f"## Semana medida: {inicio:%d/%m} a {fim:%d/%m/%Y} ({dias} dias)",
        "",
        "### Coleta",
        "",
        "| | medido |",
        "|---|--:|",
        f"| execuções | {dur['execucoes']} ({dur['execucoes'] / dias:.1f} por dia, meta 8) |",
    ]
    if cob["dias_medidos"]:
        linhas += [
            f"| cobertura média | {cob['cobertura_pct']:.1f}% |",
            f"| maior intervalo sem coleta | {cob['maior_intervalo_h']:.1f} h |",
            f"| atraso médio do disparo | {cob['atraso_min']:.1f} min |",
        ]
    linhas += [
        f"| duração da coleta (média / máxima) | {dur['media_s']:.1f} s / "
        f"{dur['maxima_s']:.1f} s |",
        "",
        "### Volume no R2 (bruto comprimido)",
        "",
        "| linha do plano | MB na semana | MB/mês medido | MB/mês no plano |",
        "|---|--:|--:|--:|",
    ]
    for ln in medidas["plano"]:
        linhas.append(
            f"| {ln['linha']} | {ln['mb_semana']:.2f} | {ln['mb_mes']:.1f} | {ln['mb_mes_plano']} |"
        )
    total_mes = sum(ln["mb_mes"] for ln in medidas["plano"])
    total_plano = sum(ln["mb_mes_plano"] for ln in medidas["plano"])
    linhas += [
        f"| **total** | | **{total_mes:.1f}** | **{total_plano:.1f}** |",
        "",
        "INEA (~2 MB/mês no plano) ainda não tem coleta diária: o portal bloqueia o IP do runner.",
        "",
        "### Quantas vezes por dia cada página mudou",
        "",
        "| fonte | consultas | mudou (gravou) | sem mudança | falhas | mudanças por dia |",
        "|---|--:|--:|--:|--:|--:|",
    ]
    fontes = medidas["fontes"]
    for nome in MUDA_POR_HASH:
        c = fontes.get(nome, {})
        consultas = c.get("ok", 0) + c.get("sem_mudanca", 0) + c.get("falha", 0)
        linhas.append(
            f"| {nome} | {consultas} | {c.get('ok', 0)} | {c.get('sem_mudanca', 0)} | "
            f"{c.get('falha', 0)} | {c.get('ok', 0) / dias:.1f} |"
        )
    falhas = sorted((f, c["falha"]) for f, c in fontes.items() if c.get("falha"))
    if falhas:
        linhas += ["", "Falhas na semana: " + ", ".join(f"{f} {n}" for f, n in falhas) + "."]

    actions = medidas["actions"]
    minutos = sum(w["minutos"] for nome, w in actions.items() if nome not in UMA_VEZ)
    linhas += [
        "",
        "### Custo",
        "",
        "| item | semana | mês (projeção) | plano | cota grátis |",
        "|---|--:|--:|--:|--:|",
    ]
    for nome, w in sorted(actions.items()):
        mes = "uma vez" if nome in UMA_VEZ else f"{w['minutos'] / dias * DIAS_MES:.0f} min"
        linhas.append(
            f"| Actions: {nome} | {w['execucoes']} execuções, {w['minutos']} min | {mes} | | |"
        )
    linhas += [
        f"| **Actions (sem as cargas de uma vez)** | **{minutos} min** | "
        f"**{minutos / dias * DIAS_MES:.0f} min** | "
        f"{ACTIONS_MIN_MES_PLANO} min | ilimitado (repo público); 2.000 se privado |",
        f"| R2: escritas | | {medidas['escritas_mes']:,.0f} | ~3.000 | "
        f"{COTA_ESCRITAS_MES:,} |".replace(",", "."),
        f"| R2: espaço ocupado hoje | | {medidas['r2_bytes'] / MB:.0f} MB | | 10 GB |",
        f"| R2: espaço em 1 ano (projeção) | | {medidas['r2_ano_bytes'] / 1000**3:.2f} GB | "
        f"0.4 GB | 10 GB |",
        "",
        "Custo em dinheiro: R$ 0 (tudo dentro das cotas grátis).",
        "",
    ]
    coleta = actions.get("coleta", {}).get("execucoes", 0)
    if coleta > dur["execucoes"]:
        linhas[-2:-2] = [
            f"O workflow coleta rodou {coleta} vezes para {dur['execucoes']} coletas: as outras "
            f"{coleta - dur['execucoes']} são a reserva do schedule do GitHub, dispensada porque "
            "o disparo do Pi já tinha coletado (ou canceladas no tempo máximo).",
            "",
        ]
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m coletor.semana")
    parser.add_argument("--inicio", type=date.fromisoformat, help="AAAA-MM-DD")
    parser.add_argument("--dias", type=int, default=7)
    args = parser.parse_args(argv)

    load_dotenv()
    dias = args.dias
    inicio = args.inicio or ultimo_dia_completo(datetime.now(UTC)) - timedelta(days=dias - 1)
    armazem = r2_do_ambiente()

    logs = logs_da_semana(armazem, inicio, dias)
    fontes = por_fonte(logs, armazem.tamanhos("execucoes/"))
    no_r2 = armazem.tamanhos("")
    bruto_por_dia = sum(c["bytes"] for c in fontes.values()) / dias
    with criar_cliente() as cliente:
        runs = buscar_runs(cliente, inicio, inicio + timedelta(days=dias - 1))
    medidas = {
        "inicio": inicio,
        "dias": dias,
        "duracoes": duracoes(logs),
        "cobertura": cobertura_da_semana(inicio, dias),
        "plano": linhas_plano(fontes, dias),
        "fontes": fontes,
        "actions": minutos_actions(runs),
        "escritas_mes": escritas_por_mes(fontes, len(logs), dias),
        "r2_bytes": sum(no_r2.values()),
        # o que já está lá (histórico incluído) + 1 ano de coleta no ritmo da semana
        "r2_ano_bytes": sum(no_r2.values()) + bruto_por_dia * 365,
    }
    tabela = tabela_markdown(medidas)
    destino = Path(f"relatorios/semana_{inicio}.md")
    destino.write_text(tabela, encoding="utf-8")
    print(tabela)
    print(f"gravado em {destino}")
    resumo = os.environ.get("GITHUB_STEP_SUMMARY")
    if resumo:
        with open(resumo, "a", encoding="utf-8") as arquivo:
            arquivo.write(tabela)
    return 0


if __name__ == "__main__":
    sys.exit(main())
