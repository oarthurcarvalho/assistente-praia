"""R2 -> Volume do Databricks: lista os dois lados e sobe só a diferença. Sem manifesto.

    python -m coletor.sincronizar             # sobe o que falta
    python -m coletor.sincronizar --simular   # só mostra o que subiria

Diferença = chave que não está no Volume, ou está com outro tamanho (o ano corrente do
histórico cresce; o bruto de raw/ nunca muda depois de gravado). estado/ não vai: é
interno do coletor e muda a cada execução.

Por que sem manifesto (o contrário da Bay Wheels): o manifesto é um terceiro lugar que
pode discordar dos outros dois. Aqui a verdade é o que está em cada lado agora. Envio que
falha não precisa de tratamento: continua diferente e vai na próxima. E o horário do cron
deixa de importar, como na cobertura.

O job também vigia o token do Databricks (90 dias): aviso a 14 dias, falha a 7.
"""

import argparse
import os
import sys
from collections import Counter
from datetime import UTC, datetime

import httpx
from dotenv import load_dotenv

from coletor.armazenamento import r2_do_ambiente, volume_do_ambiente
from coletor.rede import baixar

PREFIXOS = ("raw/", "execucoes/", "historico/")
COMENTARIO_TOKEN = "assistente-praia"  # o comentário dado ao criar o token
AVISO_DIAS, FALHA_DIAS = 14, 7


def diferenca(origem: dict[str, int], destino: dict[str, int]) -> list[str]:
    """Chaves a subir: ausentes no destino ou com tamanho diferente."""
    return sorted(chave for chave, tamanho in origem.items() if destino.get(chave) != tamanho)


def pasta(chave: str) -> str:
    """O nível em que se compara a contagem: raw/<fonte>, historico/<carga>, execucoes."""
    partes = chave.split("/")
    return partes[0] if partes[0] == "execucoes" else "/".join(partes[:2])


def sincronizar(origem, destino, simular: bool = False) -> dict:
    """Sobe a diferença, prefixo por prefixo. Falha de um arquivo não para os outros."""
    enviados, falhas, contagem = [], [], {}
    for prefixo in PREFIXOS:
        lado_r2, lado_volume = origem.tamanhos(prefixo), destino.tamanhos(prefixo)
        faltam = diferenca(lado_r2, lado_volume)
        for chave in [] if simular else faltam:
            try:
                destino.salvar(chave, origem.ler(chave))
                lado_volume[chave] = lado_r2[chave]
                enviados.append(chave)
            except Exception as erro:  # vai na próxima execução, sem estado nenhum
                falhas.append({"chave": chave, "erro": repr(erro)[:300]})
        no_r2, no_volume = Counter(map(pasta, lado_r2)), Counter(map(pasta, lado_volume))
        for nome in sorted(no_r2 | no_volume):
            contagem[nome] = (no_r2[nome], no_volume[nome])
        if simular:
            enviados += faltam
    return {"enviados": enviados, "falhas": falhas, "contagem": contagem}


def dias_para_vencer(cliente: httpx.Client, host: str, agora: datetime) -> float | None:
    """Dias até o token do projeto vencer (achado pelo comentário). None = não achou."""
    corpo = baixar(f"{host.rstrip('/')}/api/2.0/token/list", cliente).json()
    vencimentos = [
        t["expiry_time"]
        for t in corpo.get("token_infos", [])
        if COMENTARIO_TOKEN in (t.get("comment") or "")
    ]
    if not vencimentos:
        return None
    if -1 in vencimentos:  # token sem vencimento
        return float("inf")
    vence = datetime.fromtimestamp(max(vencimentos) / 1000, UTC)
    return (vence - agora).total_seconds() / 86400


def vigiar_token(cliente: httpx.Client, host: str, agora: datetime) -> tuple[float | None, str]:
    """(dias, frase). Nunca derruba o job: a sincronização já terminou quando isto roda."""
    try:
        dias = dias_para_vencer(cliente, host, agora)
    except httpx.HTTPStatusError as erro:  # 403: o escopo do token não cobre token/list
        return None, f"token: não deu para ler o vencimento (HTTP {erro.response.status_code})"
    if dias is None:
        return None, f"token: nenhum com o comentário '{COMENTARIO_TOKEN}'; não dá para vigiar"
    return dias, f"token: vence em {dias:.0f} dias"


def tabela_markdown(resumo: dict, simular: bool) -> str:
    verbo = "a subir" if simular else "enviados"
    linhas = [
        f"{len(resumo['enviados'])} {verbo}, {len(resumo['falhas'])} falhas",
        "",
        "| pasta | R2 | Volume | |",
        "|---|--:|--:|---|",
    ]
    for nome, (no_r2, no_volume) in resumo["contagem"].items():
        marca = "ok" if no_r2 == no_volume else "diferente"
        linhas.append(f"| {nome} | {no_r2} | {no_volume} | {marca} |")
    return "\n".join(linhas) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m coletor.sincronizar")
    parser.add_argument("--simular", action="store_true", help="só mostra o que subiria")
    args = parser.parse_args(argv)

    load_dotenv()
    volume = volume_do_ambiente()
    resumo = sincronizar(r2_do_ambiente(), volume, simular=args.simular)
    tabela = tabela_markdown(resumo, args.simular)
    for falha in resumo["falhas"]:
        print(f"FALHA {falha['chave']}: {falha['erro']}")

    dias, aviso = vigiar_token(volume.cliente, volume.host, datetime.now(UTC))
    tabela += f"\n{aviso}\n"
    print(tabela)

    resumo_actions = os.environ.get("GITHUB_STEP_SUMMARY")
    if resumo_actions:
        with open(resumo_actions, "a", encoding="utf-8") as arquivo:
            arquivo.write(tabela)
    if (dias is None or dias < AVISO_DIAS) and os.environ.get("GITHUB_ACTIONS"):
        print(f"::warning title=token do Databricks::{aviso}")
    perto_de_vencer = dias is not None and dias < FALHA_DIAS
    return 1 if resumo["falhas"] or perto_de_vencer else 0


if __name__ == "__main__":
    sys.exit(main())
