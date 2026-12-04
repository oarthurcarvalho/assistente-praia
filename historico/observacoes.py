"""Histórico do que foi medido: boia RJ-4 (SiMCosta) e marégrafo de Niterói (IOC).

    python -m historico.observacoes                       # as duas
    python -m historico.observacoes --fontes boia_rj4     # só uma

Usa as mesmas funções da coleta diária (coletor.observacoes), só que com janelas
grandes no passado. Uma janela por arquivo, com pausa entre os pedidos:
    historico/<fonte>/<início da janela>.json.gz

Pode parar e rodar de novo: janela que já está no R2 não é pedida outra vez, menos a
última, que ainda está crescendo. Janela vazia também é gravada: o buraco é um dado
(a estação parada), e gravar evita perguntar de novo.

Medido em 03/12/2026:
  boia RJ-4: dados desde maio/2023, com meses vazios (jan/2024). Mês inteiro (~1.400
             leituras, uma a cada 30 min) responde em 0,5 s.
  IOC dhnn:  dados desde out/2025, parado de dez/2025 a abr/2026. Uma leitura por
             minuto: 7 dias = ~10 mil leituras em ~3,5 s.
"""

import argparse
import sys
import time as relogio
from datetime import UTC, date, datetime, time, timedelta

from dotenv import load_dotenv

from coletor.armazenamento import Local, json_gz, r2_do_ambiente
from coletor.observacoes import buscar_boia, buscar_ioc
from coletor.rede import criar_cliente

FONTES = {
    # fonte -> (função da coleta diária, 1º dia com dado, tamanho da janela)
    "boia_rj4": (buscar_boia, date(2023, 5, 1), timedelta(days=30)),
    "ioc_niteroi": (buscar_ioc, date(2025, 9, 1), timedelta(days=7)),
}
PAUSA_S = 1  # entre pedidos: API sem documentação nem limite publicado, então devagar


def janelas(inicio: date, fim: date, tamanho: timedelta) -> list[tuple[date, date]]:
    """Janelas [começo, fim) seguidas, de `inicio` até cobrir `fim`."""
    cortes = []
    comeco = inicio
    while comeco < fim:
        cortes.append((comeco, min(comeco + tamanho, fim)))
        comeco += tamanho
    return cortes


def chave_janela(fonte: str, comeco: date) -> str:
    return f"historico/{fonte}/{comeco.isoformat()}.json.gz"


def planejar(armazem, fonte: str, hoje: date) -> list[tuple[date, date]]:
    """Janelas que faltam no R2, mais a última (a de hoje, ainda incompleta)."""
    _, inicio, tamanho = FONTES[fonte]
    prontas = set(armazem.listar(f"historico/{fonte}/"))
    cortes = janelas(inicio, hoje, tamanho)
    return [j for j in cortes[:-1] if chave_janela(fonte, j[0]) not in prontas] + cortes[-1:]


def baixar_janelas(fonte, cortes, cliente, armazem, dormir=relogio.sleep) -> list[dict]:
    """Uma janela por pedido. Falha não para as outras: fica de fora e a próxima tenta."""
    buscar = FONTES[fonte][0]
    resultados = []
    for i, (comeco, fim) in enumerate(cortes, 1):
        desde = datetime.combine(comeco, time(), UTC)
        ate = datetime.combine(fim, time(), UTC)
        rotulo = f"[{i}/{len(cortes)}] {fonte} {comeco} a {fim}"
        try:
            envelope = buscar(cliente, ate, ate - desde)  # a coleta pede (agora, janela)
            armazem.salvar(chave_janela(fonte, comeco), json_gz(envelope))
            leituras = len(envelope["resposta"])
            resultados.append({"janela": comeco, "status": "ok", "leituras": leituras})
            print(f"{rotulo}: {leituras} leituras")
        except Exception as erro:  # mesmo motivo do coletor.rodar.tentar
            resultados.append({"janela": comeco, "status": "falha", "erro": repr(erro)[:300]})
            print(f"{rotulo}: FALHA {erro!r}"[:300])
        dormir(PAUSA_S)
    return resultados


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m historico.observacoes")
    parser.add_argument("--fontes", nargs="+", choices=list(FONTES), default=list(FONTES))
    parser.add_argument("--local", action="store_true", help="grava em dados/ e não no R2")
    args = parser.parse_args(argv)

    load_dotenv()
    armazem = Local() if args.local else r2_do_ambiente()
    hoje = datetime.now(UTC).date()
    falhas = 0
    with criar_cliente() as cliente:
        for fonte in args.fontes:
            cortes = planejar(armazem, fonte, hoje)
            print(f"{fonte}: {len(cortes)} janelas")
            resultados = baixar_janelas(fonte, cortes, cliente, armazem)
            ok = [r for r in resultados if r["status"] == "ok"]
            vazias = sum(1 for r in ok if r["leituras"] == 0)
            falhas += len(resultados) - len(ok)
            total = sum(r["leituras"] for r in ok)
            print(f"{fonte}: {len(ok)} ok ({vazias} vazias), {total} leituras")
    print(f"{falhas} falhas")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
