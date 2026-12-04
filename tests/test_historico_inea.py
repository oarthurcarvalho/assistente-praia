import io
from datetime import date, datetime

import openpyxl
import pytest

from historico import inea


def planilha_falsa() -> bytes:
    """A aba da Zona Sul como o INEA publica: título, cabeçalho e a sujeira medida."""
    livro = openpyxl.Workbook()
    aba = livro.active
    aba.title = "Barra e Z.Sul (Enterococos) "  # o nome real termina com espaço
    aba.append(["Enterococos (NMP/100 ml) "])
    aba.append(["Data", "CP05", None, "AR00", "CP100"])
    aba.append([datetime(2011, 1, 3), 884, None, 41, None])
    aba.append(["15/10/296", 10, None, 10, None])  # data digitada errado: fica de fora
    aba.append([datetime(2026, 10, 21), " ", None, 20, 52])  # célula com espaço
    aba.append([datetime(2015, 4, 6), 63, None, None, None])  # fora de ordem
    aba.append([None, None, None, None, None])
    arquivo = io.BytesIO()
    livro.save(arquivo)
    return arquivo.getvalue()


@pytest.mark.parametrize(
    ("seirhi", "arcgis", "planilha"),
    [("02RJ01CP0005", "CP005", "CP05"), ("02RJ01AR0000", "AR000", "AR00"),
     ("02RJ01CP0100", "CP100", "CP100")],  # 100 não cabe em 2 dígitos
)  # fmt: skip
def test_o_mesmo_ponto_em_cada_fonte(seirhi, arcgis, planilha):
    assert inea.codigos(seirhi) == {"seirhi": seirhi, "arcgis": arcgis, "planilha": planilha}


def test_acha_o_link_da_planilha_que_muda_de_nome():
    url = "https://www.inea.rj.gov.br/wp-content/uploads/2026/10/Dados-brutos_Praias_Portal-atualiz.-22-10-26.xlsx"
    html = f'<a href="{url}">Dados brutos</a> <a href="{url}">de novo</a> <a href="/x.pdf">PDF</a>'
    assert inea.achar_planilha(html) == url
    with pytest.raises(ValueError):
        inea.achar_planilha("<p>sem link</p>")


def test_le_so_data_e_numero():
    pontos = inea.medicoes_por_ponto(planilha_falsa())
    assert pontos["CP05"] == [(datetime(2011, 1, 3), 884.0), (datetime(2015, 4, 6), 63.0)]
    assert [d.year for d, _ in pontos["AR00"]] == [2011, 2026]
    assert pontos["CP100"] == [(datetime(2026, 10, 21), 52.0)]


def test_tabela_cruza_as_tres_fontes_e_reclama_do_que_falta():
    praias = [{"chave": "copacabana", "nome": "Copacabana", "inea": "02RJ01CP0005"}]
    pontos = [
        {
            "cod_pt_col": "02RJ01CP0005",
            "praia": "Copacabana",
            "latitude": -22.97,
            "longitude": -43.18,
        }
    ]
    (linha,) = inea.tabela_codigos(praias, pontos, inea.medicoes_por_ponto(planilha_falsa()))
    assert (linha["arcgis"], linha["planilha"], linha["medicoes"]) == ("CP005", "CP05", 2)
    assert (linha["primeira"], linha["ultima"]) == ("2011-01-03", "2015-04-06")

    with pytest.raises(ValueError, match="copacabana"):
        inea.tabela_codigos(praias, [], inea.medicoes_por_ponto(planilha_falsa()))


def test_tabela_do_repositorio_cobre_as_8_praias():
    """O "pronto quando" da quarta: 8 praias, de 2011 (Leblon: 2013) a 2026."""
    import csv

    from coletor.praias import carregar_praias

    with inea.TABELA.open(encoding="utf-8") as arquivo:
        linhas = list(csv.DictReader(arquivo))
    assert [ln["chave"] for ln in linhas] == [p["chave"] for p in carregar_praias()]
    for ln in linhas:
        assert date.fromisoformat(ln["primeira"]).year <= 2013
        assert date.fromisoformat(ln["ultima"]).year == 2026
