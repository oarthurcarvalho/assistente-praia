"""Balneabilidade do INEA: 15 anos de enterococos por ponto, e a tabela de códigos.

    python -m historico.inea              # planilha + pontos do ArcGIS no R2; grava a tabela
    python -m historico.inea --local      # em dados/

Roda do PC: o INEA bloqueia o IP dos EUA do runner (medido em 23/11).

O que vai para o R2 (bruto, como veio):
    historico/inea/planilha/<nome original>.xlsx   a planilha de dados brutos do portal
    historico/inea/pontos_arcgis.json.gz           os pontos do Rio com coordenada

E para o repositório:
    historico/inea_codigos.csv                     uma linha por praia: os 3 códigos,
                                                   a coordenada do ponto e o período medido

Medido em 03/12/2026: a planilha é a mesma de 22/10 (Dados-brutos_..._22-10-26.xlsx, 1,6 MB,
41 abas). A aba "Barra e Z.Sul (Enterococos)" tem 1 linha por campanha (1.242, de 03/01/2011
a 21/10/2026) e 1 coluna por ponto. Sujeira: uma data em texto ("15/10/296"), uma célula
com espaço, 6 datas fora de ordem. O ArcGIS do Rio vai de 02/01/2024 a 12/06/2026.
"""

import argparse
import csv
import io
import re
import sys
from datetime import datetime
from pathlib import Path

import httpx
import openpyxl
from dotenv import load_dotenv

from coletor.armazenamento import Local, json_gz, r2_do_ambiente
from coletor.praias import carregar_praias
from coletor.rede import baixar, criar_cliente

PAGINA = "https://www.inea.rj.gov.br/ar-agua-e-solo/balneabilidade-das-praias/"
# O nome do arquivo muda a cada atualização ("...atualiz.-22-10-26.xlsx"): achar na página.
LINK_PLANILHA = re.compile(r'href="(https?://[^"]*Dados-brutos[^"]*\.xlsx)"', re.IGNORECASE)
ABA = "Barra e Z.Sul"  # começo do nome da aba (o nome real termina com espaço)

ARCGIS = (
    "https://geoportal.inea.rj.gov.br/server/rest/services/Hosted/"
    "balneabilidade_monitoramento_pts_historico/FeatureServer/0/query"
)
CAMPOS_ARCGIS = "cod_pt_col,pt_coleta,praia,loc,latitude,longitude"

TABELA = Path(__file__).with_name("inea_codigos.csv")
COLUNAS = [
    "chave", "nome", "seirhi", "arcgis", "planilha", "praia_inea",
    "lat", "lon", "medicoes", "primeira", "ultima",
]  # fmt: skip


def codigos(seirhi: str) -> dict[str, str]:
    """O mesmo ponto em cada fonte, a partir do código do SEIRHI (o do praias.toml).

    02RJ01CP0005 -> ArcGIS CP005, planilha CP05
    02RJ01CP0100 -> ArcGIS CP100, planilha CP100   (o número não cabe em 2 dígitos)
    """
    letras, numero = seirhi[6:8], int(seirhi[8:])
    return {
        "seirhi": seirhi,
        "arcgis": f"{letras}{numero:03d}",
        "planilha": f"{letras}{numero:02d}",
    }


def achar_planilha(html: str) -> str:
    links = set(LINK_PLANILHA.findall(html))
    if len(links) != 1:
        raise ValueError(f"esperava 1 link de dados brutos na página, achei {len(links)}")
    return links.pop()


def medicoes_por_ponto(xlsx: bytes) -> dict[str, list[tuple[datetime, float]]]:
    """Lê a aba da Zona Sul: ponto -> [(data, enterococos)], só o que é data e número.

    Isto não é o parse definitivo (esse vai para o silver, com expectations): serve para
    conferir a carga e montar a tabela. Data em texto e célula vazia ou com espaço ficam
    de fora; a conferência mostra quantas foram.
    """
    livro = openpyxl.load_workbook(io.BytesIO(xlsx), read_only=True, data_only=True)
    (nome,) = [n for n in livro.sheetnames if n.startswith(ABA)]
    linhas = livro[nome].iter_rows(values_only=True)
    cabecalho = next(linha for linha in linhas if linha and linha[0] == "Data")
    colunas = {i: str(c).strip() for i, c in enumerate(cabecalho) if i > 0 and c}

    pontos: dict[str, list] = {codigo: [] for codigo in colunas.values()}
    for linha in linhas:
        data = linha[0]
        if not isinstance(data, datetime):
            continue  # vazia ou digitada errado ("15/10/296")
        for i, codigo in colunas.items():
            valor = linha[i] if i < len(linha) else None
            if isinstance(valor, int | float):
                pontos[codigo].append((data, float(valor)))
    return pontos


def tabela_codigos(praias: list[dict], pontos_arcgis: list[dict], planilha: dict) -> list[dict]:
    """Uma linha por praia do praias.toml, cruzando as 3 fontes. Falta em alguma -> erro."""
    por_codigo = {p["cod_pt_col"]: p for p in pontos_arcgis}
    linhas = []
    for praia in praias:
        cod = codigos(praia["inea"])
        ponto = por_codigo.get(cod["seirhi"])
        medidas = planilha.get(cod["planilha"])
        if ponto is None or not medidas:
            raise ValueError(f"{praia['chave']}: {cod} sem ponto no ArcGIS ou sem medição")
        datas = [data for data, _ in medidas]
        linhas.append(
            {
                "chave": praia["chave"], "nome": praia["nome"], **cod,
                "praia_inea": ponto["praia"], "lat": ponto["latitude"], "lon": ponto["longitude"],
                "medicoes": len(medidas),
                "primeira": min(datas).date().isoformat(), "ultima": max(datas).date().isoformat(),
            }
        )  # fmt: skip
    return linhas


def baixar_pontos(cliente: httpx.Client) -> list[dict]:
    """Os pontos distintos do município do Rio, com coordenada (52 em 03/12)."""
    params = {
        "where": "municipio LIKE '%Rio de Janeiro%'",
        "outFields": CAMPOS_ARCGIS,
        "returnDistinctValues": "true",
        "returnGeometry": "false",
        "f": "json",
    }
    resposta = baixar(ARCGIS, cliente, params=params).json()
    if "error" in resposta:  # o ArcGIS responde 200 com o erro no corpo
        raise RuntimeError(f"ArcGIS: {resposta['error']}")
    return [f["attributes"] for f in resposta["features"]]


def gravar_tabela(linhas: list[dict], caminho: Path = TABELA) -> None:
    with caminho.open("w", newline="", encoding="utf-8") as arquivo:
        escritor = csv.DictWriter(arquivo, fieldnames=COLUNAS)
        escritor.writeheader()
        escritor.writerows(linhas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m historico.inea")
    parser.add_argument("--local", action="store_true", help="grava em dados/ e não no R2")
    args = parser.parse_args(argv)

    load_dotenv()
    armazem = Local() if args.local else r2_do_ambiente()
    with criar_cliente() as cliente:
        url = achar_planilha(baixar(PAGINA, cliente).text)
        chave = f"historico/inea/planilha/{url.rsplit('/', 1)[-1]}"
        xlsx = armazem.ler(chave)  # o nome traz a data: se já está no R2, é o mesmo arquivo
        if xlsx is None:
            xlsx = baixar(url, cliente).content
            armazem.salvar(chave, xlsx)
            print(f"planilha nova: {chave} ({len(xlsx) / 1024:.0f} KB)")
        else:
            print(f"planilha já no R2: {chave}")

        pontos = baixar_pontos(cliente)
        envelope = {"fonte": "inea_arcgis_pontos", "url": ARCGIS, "resposta": pontos}
        armazem.salvar("historico/inea/pontos_arcgis.json.gz", json_gz(envelope))
        print(f"{len(pontos)} pontos do ArcGIS no Rio")

    linhas = tabela_codigos(carregar_praias(), pontos, medicoes_por_ponto(xlsx))
    gravar_tabela(linhas)
    for ln in linhas:
        print(f"{ln['chave']:13} {ln['seirhi']} {ln['arcgis']} {ln['planilha']:5} "
              f"{ln['medicoes']:5} medições  {ln['primeira']} a {ln['ultima']}")  # fmt: skip
    print(f"tabela: {TABELA}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
