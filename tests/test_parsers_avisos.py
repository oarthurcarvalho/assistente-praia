"""Parser de avisos contra boletins reais (tests/fixtures/avisos/, copiados do R2).

Cada fixture cobre uma variação que apareceu de verdade entre 26/11 e 09/12/2026.
"""

import gzip
from datetime import UTC, datetime
from pathlib import Path

import pytest

from coletor import avisos as coleta
from coletor.parsers import ErroDeParse
from coletor.parsers.avisos import (
    Aviso,
    consertar_acentos,
    dia_hora,
    ler_avisos,
    tipo_do_titulo,
)

FIXTURES = Path(__file__).parent / "fixtures" / "avisos"


def fixture(nome: str) -> str:
    caminho = FIXTURES / nome
    if caminho.suffix == ".gz":
        return gzip.decompress(caminho.read_bytes()).decode("utf-8")
    return caminho.read_text(encoding="utf-8")


def por_numero(fonte: str, nome: str) -> dict[int, Aviso]:
    return {a.numero: a for a in ler_avisos(fonte, fixture(nome))}


def utc(*partes) -> datetime:
    return datetime(*partes, tzinfo=UTC)


# --- fixtures reais -----------------------------------------------------------------


# Brutos com defeito na origem: têm de virar ErroDeParse (testados abaixo).
COM_DEFEITO = ("avisos_chm_2026-12-05_092318", "boletim_omm_2026-12-11_212319")


@pytest.mark.parametrize(
    "nome",
    sorted(p.name for p in FIXTURES.iterdir() if not p.name.startswith(COM_DEFEITO)),
)
def test_todo_fixture_vira_aviso_sem_erro_e_em_utc(nome):
    fonte = nome.split("_2026")[0]
    avisos = ler_avisos(fonte, fixture(nome))
    assert avisos
    for a in avisos:
        assert a.emitido_em.utcoffset().total_seconds() == 0
        assert a.inicio < a.fim


def test_wwst02_antigo_ressaca_e_aviso_substituido():
    avisos = por_numero("avisos_omm", "avisos_omm_2026-11-26_011940.txt")
    assert set(avisos) == {811, 813, 814, 815, 817, 818}  # "REPLACES ... NR 812" não é aviso
    ressaca = avisos[814]
    assert ressaca.tipo == "ressaca"
    assert (ressaca.ondas_min_m, ressaca.ondas_max_m) == (2.5, 3.0)
    assert "GOYTACAZES/RJ" in ressaca.area
    assert ressaca.inicio == utc(2026, 11, 27, 21)
    assert avisos[818].substitui == "812/2026"
    assert (avisos[811].vento_forca_max, avisos[811].rajada_forca) == (8, 9)


def test_wwst02_novo_com_palavra_quebrada_no_meio():
    # "...36S030W S" / "TARTING AT 080600Z" e "STARTING A" / "T 081200Z"
    avisos = por_numero("avisos_omm", "avisos_omm_2026-12-08_122317.txt")
    assert set(avisos) == {846, 847, 848, 849}
    assert avisos[846].area.endswith("36S020W AND 36S030W")
    assert avisos[846].inicio == utc(2026, 12, 8, 6)
    assert (avisos[846].vento_forca_min, avisos[846].vento_forca_max) == (8, 9)
    assert avisos[847].inicio == utc(2026, 12, 8, 12)
    assert avisos[847].titulo == "VERY ROUGH SEA WARNING"  # sem o "MINUTA OF AVISO"


def test_wwst02_com_acento_corrompido_na_origem():
    avisos = por_numero("avisos_omm", "avisos_omm_2026-12-09_122318.txt")
    assert "CHUÍ/RS" in avisos[851].area
    assert avisos[851].inicio == utc(2026, 12, 9, 12)


def test_fqst02_emissao_com_tracos():
    avisos = por_numero("boletim_omm", "boletim_omm_2026-11-28_182313.txt")
    assert set(avisos) == {819, 821}  # só a PART ONE; a previsão por área fica de fora
    assert avisos[819].emitido_em == utc(2026, 11, 26, 14)  # "1400 - THU - 26/NOV/2026"


def test_fqst02_aviso_sem_inicio_vale_desde_a_emissao():
    aviso = por_numero("boletim_omm", "boletim_omm_2026-12-03_122321.txt")[834]
    assert aviso.emitido_em == utc(2026, 12, 2, 15)  # "021500 DEC 2026", sem o UTC
    assert aviso.inicio == aviso.emitido_em
    assert aviso.area == "OCEANIC AREA BETWEEN 36S047W, 30S042W, 30S030W AND 36S030W"
    assert aviso.fim == utc(2026, 12, 5, 12)


def test_fqst02_data_sem_barras():
    avisos = por_numero("boletim_omm", "boletim_omm_2026-12-12_122318.txt")
    assert avisos[854].emitido_em == utc(2026, 12, 11, 17)  # "1700 FRI 11DEC2026"
    assert avisos[854].vento_forca_max == 8


def test_wwst02_hora_com_z_e_tracos():
    avisos = por_numero("avisos_omm", "avisos_omm_2026-12-14_002318.txt")
    assert set(avisos) == {856, 857, 858}
    assert avisos[856].emitido_em == utc(2026, 12, 12, 12)  # "1200Z - SAT - 12/DEC/2026"
    assert avisos[856].inicio == utc(2026, 12, 13, 12)


def test_boletim_com_partes_em_portugues_e_aviso_sem_numero():
    # 11/12: "PARTE UM AVISOS DE MAU TEMPO" no boletim em inglês, e o 854 sem "WARNING NR".
    # O título em português é aceito; o aviso grudado no 853 é alarme, não perda calada.
    with pytest.raises(ErroDeParse, match="falta um WARNING NR"):
        ler_avisos("boletim_omm", fixture("boletim_omm_2026-12-11_212319.txt"))


def test_chm_em_portugues_com_as_areas_da_metarea():
    avisos = por_numero("avisos_chm", "avisos_chm_2026-12-08_212319.html.gz")
    assert set(avisos) == {846, 847, 848, 849, 850, 851}  # repetidos por área: um de cada
    vento = avisos[851]
    assert vento.titulo == "AVISO DE VENTO FORTE"
    assert vento.areas_metarea == ("ALFA", "CHARLIE")  # CHARLIE = litoral do RJ
    assert (vento.vento_forca_max, vento.rajada_forca) == (7, 8)  # não o "00" de "1300Z"
    assert vento.emitido_em == utc(2026, 12, 8, 13)


def test_chm_data_no_formato_ingles_e_sem_a_partir_de():
    aviso = por_numero("avisos_chm", "avisos_chm_2026-12-02_212327.html.gz")[835]
    assert aviso.emitido_em == utc(2026, 12, 2, 15)  # "EMITIDO ÀS 021500 UTC DEZ 2026"
    assert aviso.inicio == aviso.emitido_em
    assert aviso.substitui == "825/2026"


def test_chm_mapa_com_avisos_e_texto_vazio_e_alarme():
    # 05/12 09:23: o mapa desenhava 7 avisos e a lista em texto não tinha nenhum.
    with pytest.raises(ErroDeParse, match="no mapa e fora do texto"):
        ler_avisos("avisos_chm", fixture("avisos_chm_2026-12-05_092318.html.gz"))


def test_mesmo_aviso_igual_nas_tres_fontes():
    chm = por_numero("avisos_chm", "avisos_chm_2026-12-08_212319.html.gz")[847]
    omm = por_numero("avisos_omm", "avisos_omm_2026-12-08_122317.txt")[847]
    campos = ["tipo", "emitido_em", "inicio", "fim", "ondas_min_m", "ondas_max_m"]
    assert [getattr(chm, c) for c in campos] == [getattr(omm, c) for c in campos]


# --- regras -------------------------------------------------------------------------


def test_hora_z_na_virada_do_mes():
    assert dia_hora("011800", utc(2026, 11, 30, 14)) == utc(2026, 12, 1, 18)
    assert dia_hora("301200", utc(2026, 12, 1, 10)) == utc(2026, 11, 30, 12)
    assert dia_hora("102400", utc(2026, 12, 9)) == utc(2026, 12, 11, 0)


@pytest.mark.parametrize(
    ("titulo", "tipo"),
    [
        ("HIGH SURF WARNING", "ressaca"),
        ("AVISO DE RESSACA", "ressaca"),
        ("VERY ROUGH/HIGH SEA WARNING", "mar_grosso"),
        ("AVISO DE MAR MUITO GROSSO/ALTO", "mar_grosso"),
        ("NEAR GALE/GALE WARNING", "vento"),
        ("AVISO DE VENTO MUITO FORTE/DURO", "vento"),
        ("RESTRICTED VISIBILITY WARNING", "outro"),
    ],
)
def test_tipo_do_titulo_nas_duas_linguas(titulo, tipo):
    assert tipo_do_titulo(titulo) == tipo


def test_consertar_acentos():
    assert consertar_acentos("CHUÃ\x8d/RS") == "CHUÍ/RS"
    assert consertar_acentos("CHUÍ/RS") == "CHUÍ/RS"


BASE = {
    "fonte": "avisos_omm",
    "numero": 900,
    "ano": 2026,
    "titulo": "GALE WARNING",
    "area": "OCEANIC AREA",
    "emitido_em": utc(2026, 12, 1, 12),
    "inicio": utc(2026, 12, 1, 18),
    "fim": utc(2026, 12, 2, 18),
}


@pytest.mark.parametrize(
    ("mudanca", "motivo"),
    [
        ({"tipo": "vento", "vento_forca_max": 0}, "força 0"),
        ({"tipo": "mar_grosso"}, "sem altura de onda"),
        ({"tipo": "vento", "vento_forca_max": 8, "fim": utc(2026, 12, 1, 6)}, "fim"),
        ({"tipo": "vento", "vento_forca_max": 8, "inicio": datetime(2026, 12, 1, 18)}, "tz"),
    ],
)
def test_contrato_recusa_aviso_incoerente(mudanca, motivo):
    with pytest.raises(ValueError):
        Aviso(**(BASE | mudanca))


def test_boletim_sem_part_one_e_layout_novo():
    with pytest.raises(ErroDeParse, match="PART ONE"):
        ler_avisos("boletim_omm", "WEATHER AND SEA BULLETIN\nWARNING NR 1/2026\n")


def test_sem_aviso_so_vale_com_nil_declarado():
    assert ler_avisos("avisos_omm", "WWST02 SBBR 010000\nSECURITE\nNIL\nNNNN") == []
    with pytest.raises(ErroDeParse, match="nenhum WARNING NR"):
        ler_avisos("avisos_omm", "<html>página de erro</html>")


# --- qua 9: o parser roda depois de gravar o bruto ----------------------------------


def test_parse_quebrado_vira_falha_e_o_bruto_fica_gravado():
    gravados, hashes = {}, {"avisos_chm": "hash-antigo"}
    pagina = fixture("avisos_chm_2026-12-05_092318.html.gz")
    resultado = coleta.guardar_se_mudou(
        "avisos_chm",
        pagina.encode(),
        "texto que mudou",
        "html.gz",
        hashes,
        utc(2026, 12, 5, 9, 23, 18),
        gravados.__setitem__,
        ler=lambda: ler_avisos("avisos_chm", pagina),
    )
    assert resultado["status"] == "falha"
    assert resultado["erro"].startswith("parse: avisos no mapa e fora do texto")
    assert resultado["chave"] in gravados  # o bruto existe
    assert hashes["avisos_chm"] == "hash-antigo"  # a próxima execução tenta de novo


def test_parse_bom_conta_os_avisos_e_atualiza_o_hash():
    gravados, hashes = {}, {}
    texto = fixture("avisos_omm_2026-12-08_122317.txt")
    resultado = coleta.guardar_se_mudou(
        "avisos_omm",
        texto.encode(),
        texto,
        "txt.gz",
        hashes,
        utc(2026, 12, 8, 12, 23),
        gravados.__setitem__,
        ler=lambda: ler_avisos("avisos_omm", texto),
    )
    assert resultado["status"] == "ok"
    assert resultado["registros"] == 4
    assert "avisos_omm" in hashes
