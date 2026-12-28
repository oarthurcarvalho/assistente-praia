import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from botocore.exceptions import ClientError

from coletor import alertas, rodar
from coletor.armazenamento import R2, Local, ler_estado
from coletor.execucao import CHAVE_HASHES
from coletor.observacoes import JANELA, buscar_boia, buscar_ioc

AGORA = datetime(2026, 11, 27, 9, 23, 5, tzinfo=UTC)
PAGINA_OMM = '<a href="https://wwmiws.wmo.int/x/bulletin_download/WWST02_SBBR/222">WW</a>'
# Avisos de verdade: desde a qua 9 o parser roda depois de gravar, e texto inventado falha.
BOLETIM = (Path(__file__).parent / "fixtures/avisos/avisos_omm_2026-12-08_122317.txt").read_text()
PAGINA_CHM = (
    "<p>METAREA V - AVISOS DE MAU TEMPO</p><h3>ÁREA CHARLIE</h3><p>AVISO NR 851/2026</p>"
    "<p>AVISO DE VENTO FORTE</p><p>EMITIDO ÀS 1300Z - TER - 08/DEZ/2026</p>"
    "<p>ÁREA COSTEIRA ENTRE CHUÍ/RS E IMBITUBA/SC ATÉ 300MN DA COSTA A PARTIR DE 091200Z. "
    "VENTO NE/N FORÇA 7 COM RAJADAS FORÇA 8.</p><p>VÁLIDO ATÉ 110000Z.</p><p>Compartilhe:</p>"
)


def fontes_falsas(falhar: str | None = None, travar: int = 0):
    """Um servidor de mentira para todas as fontes; `falhar` responde 404 naquele host.

    `travar`: os primeiros N pedidos ao api.open-meteo.com esgotam o handshake (30/11).
    """
    travadas = iter(range(travar))

    def tratador(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "api.open-meteo.com" and next(travadas, None) is not None:
            raise httpx.ConnectTimeout("_ssl.c:994: The handshake operation timed out")
        if host == falhar:
            return httpx.Response(404)
        if "open-meteo" in host:
            return httpx.Response(200, json=[{"latitude": -23.0, "longitude": -43.2}] * 8)
        if host == "wwmiws.wmo.int":
            texto = BOLETIM if "download" in request.url.path else PAGINA_OMM
            return httpx.Response(200, text=texto)
        if host == "www.marinha.mil.br":
            return httpx.Response(200, text=PAGINA_CHM)
        if host == "simcosta.furg.br":
            return httpx.Response(200, json=[{"timestamp": "2026-11-27T09:21:40.000Z", "Hsig": 1}])
        if host == "www.ioc-sealevelmonitoring.org":
            return httpx.Response(200, json=[{"slevel": 1.2, "stime": "2026-11-27 09:20:00"}])
        raise AssertionError(f"fonte inesperada: {request.url}")

    return httpx.Client(transport=httpx.MockTransport(tratador))


def relogio_fixo(inicio=AGORA):
    """Cada chamada avança 1 s: arquivos de fontes diferentes não colidem de nome."""
    passos = iter(range(10_000))
    return lambda: inicio + timedelta(seconds=next(passos))


def em(texto: str) -> datetime:
    return datetime.fromisoformat(f"2026-11-{texto}:00+00:00")


@pytest.mark.parametrize(
    ("agora", "prazo"),
    [("27T09:00", "27T09:00"), ("27T11:40", "27T09:00"), ("27T08:59", "26T21:00"),
     ("27T23:59", "27T21:00"), ("27T00:23", "26T21:00")],
)  # fmt: skip
def test_ultimo_prazo_que_ja_passou(agora, prazo):
    assert rodar.ultimo_prazo(em(agora), (9, 21)) == em(prazo)


def test_diarias_vencem_uma_vez_por_dia_seja_qual_for_a_execucao():
    ontem = {f: em("26T09:30").isoformat() for f in rodar.PRAZOS}
    ontem["avisos_chm"] = em("26T21:30").isoformat()  # o CHM também rodou às 21h
    # a das 06:23 que atrasou até 08:48: nada vence ainda (o caso de 27/11)
    assert rodar.vencidas(em("27T08:48"), ontem) == set()
    # a das 09:23 foi descartada pelo GitHub: a das 12:23 pega o dia mesmo assim
    assert rodar.vencidas(em("27T12:23"), ontem) == {"avisos_chm", "boia_rj4", "ioc_niteroi"}
    hoje = {f: em("27T12:23").isoformat() for f in rodar.PRAZOS}
    assert rodar.vencidas(em("27T15:23"), hoje) == set()  # já coletado hoje
    assert rodar.vencidas(em("27T21:23"), hoje) == {"avisos_chm"}  # o CHM vence de novo


def test_sem_historico_tudo_vence_e_todas_forca():
    assert rodar.vencidas(em("27T03:23"), {}) == set(rodar.PRAZOS)
    agora = {f: em("27T03:00").isoformat() for f in rodar.PRAZOS}
    assert rodar.vencidas(em("27T03:23"), agora, todas=True) == set(rodar.PRAZOS)


def test_janela_cobre_desde_a_ultima_coleta_boa():
    assert rodar.janela(em("27T09:23"), None) == timedelta(hours=26)
    assert rodar.janela(em("27T09:23"), em("26T09:23").isoformat()) == timedelta(hours=26)
    tres_dias = rodar.janela(em("27T09:23"), em("24T09:23").isoformat())
    assert tres_dias == timedelta(days=3, hours=2)  # a boia falhou 3 dias: busca os 3
    assert rodar.janela(em("27T09:23"), em("01T09:23").isoformat()) == timedelta(days=7)


def test_execucao_completa_grava_bruto_estado_e_log(tmp_path):
    armazem = Local(tmp_path)
    resultados, chave_log = rodar.rodar(fontes_falsas(), armazem, relogio=relogio_fixo())

    fontes = {r["fonte"]: r["status"] for r in resultados}
    assert fontes == {
        "openmeteo_mar": "ok", "openmeteo_multimodelo": "ok",
        "openmeteo_tempo_mar": "ok", "openmeteo_tempo_terra": "ok",
        "avisos_omm": "ok", "avisos_chm": "ok", "boia_rj4": "ok", "ioc_niteroi": "ok",
    }  # fmt: skip
    assert rodar.codigo_de_saida(resultados) == 0
    assert set(ler_estado(armazem, CHAVE_HASHES)) == {"avisos_omm", "avisos_chm"}

    assert chave_log == "execucoes/dt=2026-11-27/092305.json"
    log = json.loads(armazem.ler(chave_log))
    assert log["contagem"] == {"ok": 8}
    assert log["disparo"] == "local"  # o conftest tira GITHUB_EVENT_NAME


def test_fonte_que_falha_nao_derruba_as_outras(tmp_path):
    armazem = Local(tmp_path)
    cliente = fontes_falsas(falhar="simcosta.furg.br")  # 404: falha na hora, sem novas tentativas
    resultados, chave_log = rodar.rodar(cliente, armazem, relogio=relogio_fixo())

    por_fonte = {r["fonte"]: r for r in resultados}
    assert por_fonte["boia_rj4"]["status"] == "falha"
    assert por_fonte["boia_rj4"]["erro"].startswith("HTTP 404 simcosta.furg.br/api/intrans_data")
    assert por_fonte["ioc_niteroi"]["status"] == "ok"  # veio depois e gravou
    assert rodar.codigo_de_saida(resultados) == 0  # falha isolada não é alerta
    assert json.loads(armazem.ler(chave_log))["contagem"] == {"ok": 7, "falha": 1}


def test_open_meteo_que_falhou_ganha_segunda_chance_no_fim(tmp_path, monkeypatch):
    monkeypatch.setattr("coletor.rede.time.sleep", lambda s: None)
    cliente = fontes_falsas(travar=3)  # as 3 tentativas do tempo_mar travam; depois passa
    resultados, _ = rodar.rodar(cliente, Local(tmp_path), relogio=relogio_fixo())

    por_fonte = {r["fonte"]: r for r in resultados}
    assert por_fonte["openmeteo_tempo_mar"]["status"] == "ok"
    assert "handshake" in por_fonte["openmeteo_tempo_mar"]["primeira_falha"]
    assert "primeira_falha" not in por_fonte["openmeteo_tempo_terra"]
    assert len(resultados) == 8 and rodar.codigo_de_saida(resultados) == 0


def test_o_que_ja_foi_coletado_hoje_nao_repete(tmp_path):
    armazem = Local(tmp_path)
    rodar.rodar(fontes_falsas(), armazem, relogio=relogio_fixo())  # 09:23: tudo
    resultados, _ = rodar.rodar(
        fontes_falsas(), armazem, relogio=relogio_fixo(AGORA.replace(hour=15))
    )
    fontes = {r["fonte"] for r in resultados}
    assert "boia_rj4" not in fontes and "avisos_chm" not in fontes
    assert "avisos_omm" in fontes


def test_fonte_que_falhou_tenta_de_novo_na_proxima(tmp_path):
    armazem = Local(tmp_path)
    rodar.rodar(fontes_falsas(falhar="simcosta.furg.br"), armazem, relogio=relogio_fixo())
    ultimas = ler_estado(armazem, rodar.CHAVE_ULTIMAS)
    assert "boia_rj4" not in ultimas and "ioc_niteroi" in ultimas

    resultados, _ = rodar.rodar(
        fontes_falsas(), armazem, relogio=relogio_fixo(AGORA.replace(hour=12))
    )
    fontes = {r["fonte"]: r["status"] for r in resultados}
    assert fontes["boia_rj4"] == "ok" and "ioc_niteroi" not in fontes


def test_segunda_execucao_le_o_estado_da_primeira(tmp_path):
    armazem = Local(tmp_path)
    rodar.rodar(fontes_falsas(), armazem, relogio=relogio_fixo())
    resultados, _ = rodar.rodar(
        fontes_falsas(), armazem, relogio=relogio_fixo(AGORA + timedelta(hours=3))
    )
    assert {r["fonte"]: r["status"] for r in resultados}["avisos_omm"] == "sem_mudanca"


class S3Falso:
    """Só o que o R2 usa do boto3; o erro imita o ClientError de verdade."""

    def __init__(self, codigo_erro: str | None = None):
        self.objetos, self.codigo_erro = {}, codigo_erro

    def put_object(self, Bucket, Key, Body):  # noqa: N803 (nomes da API do boto3)
        self.objetos[(Bucket, Key)] = Body

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):  # noqa: N803
        """Páginas de 2 chaves (a de verdade tem 1.000): força o código a seguir o token."""
        chaves = sorted(k for b, k in self.objetos if b == Bucket and k.startswith(Prefix))
        comeco = int(ContinuationToken or 0)
        pagina = {
            "Contents": [
                {"Key": k, "Size": len(self.objetos[(Bucket, k)])}
                for k in chaves[comeco : comeco + 2]
            ]
        }
        if comeco + 2 < len(chaves):
            pagina |= {"IsTruncated": True, "NextContinuationToken": str(comeco + 2)}
        return pagina

    def get_object(self, Bucket, Key):  # noqa: N803
        if self.codigo_erro or (Bucket, Key) not in self.objetos:
            erro = {"Error": {"Code": self.codigo_erro or "NoSuchKey"}}
            raise ClientError(erro, "GetObject")

        class Corpo:
            read = staticmethod(lambda: self.objetos[(Bucket, Key)])

        return {"Body": Corpo()}


def test_r2_grava_e_le_no_bucket_certo():
    s3 = S3Falso()
    r2 = R2(s3, "praia-raw")
    r2.salvar("estado/hashes.json", b"{}")
    assert ("praia-raw", "estado/hashes.json") in s3.objetos
    assert r2.ler("estado/hashes.json") == b"{}"


def test_r2_sem_estado_e_vazio_mas_sem_permissao_e_erro():
    assert R2(S3Falso(), "praia-raw").ler("estado/hashes.json") is None
    with pytest.raises(ClientError):
        R2(S3Falso("AccessDenied"), "praia-raw").ler("estado/hashes.json")


def test_observacoes_pedem_janela_de_26_horas():
    pedidos = []

    def tratador(request):
        pedidos.append(request.url)
        return httpx.Response(200, json=[])

    cliente = httpx.Client(transport=httpx.MockTransport(tratador))
    boia, ioc = buscar_boia(cliente, AGORA), buscar_ioc(cliente, AGORA)
    buscar_boia(cliente, AGORA, timedelta(days=3))

    p = pedidos[0].params
    assert int(p["time2"]) - int(p["time1"]) == 26 * 3600
    assert "Hsig" in p["params"].split(",")
    assert pedidos[1].params["timestart"] == f"{AGORA - JANELA:%Y-%m-%dT%H:%M}"
    assert boia["fonte"] == "boia_rj4" and ioc["fonte"] == "ioc_niteroi"
    assert boia["resposta"] == []  # resposta inteira, mesmo vazia: o parse da semana 3 decide
    assert int(pedidos[2].params["time2"]) - int(pedidos[2].params["time1"]) == 3 * 86400


def test_tabela_do_step_summary_mostra_a_falha():
    resultados = [
        {"fonte": "openmeteo_mar", "status": "ok", "bytes": 2048, "ms": 900, "chave": "raw/x"},
        {"fonte": "boia_rj4", "status": "falha", "erro": "HTTPStatusError('404')", "ms": 80},
    ]
    tabela = rodar.tabela_markdown(resultados, "execucoes/dt=2026-11-28/092305.json")
    assert "| openmeteo_mar | ok | 2.0 | 900 | `raw/x` |" in tabela
    assert "| boia_rj4 | falha | 0.0 | 80 | `HTTPStatusError('404')` |" in tabela
    assert tabela.rstrip().endswith("`execucoes/dt=2026-11-28/092305.json`")


def test_falha_isolada_fica_no_log_e_fonte_parada_vira_alerta():
    agora = em("30T12:23")
    ultimas = {
        "openmeteo_tempo_mar": em("30T09:23").isoformat(),  # 3 h: normal
        "openmeteo_mar": em("29T21:23").isoformat(),  # 15 h: 5 execuções sem previsão
        "boia_rj4": em("28T12:01").isoformat(),  # 48 h: o SiMCosta fora desde 28/11
        "ioc_niteroi": em("29T09:23").isoformat(),  # 27 h: dentro das 36 h
    }
    linhas = alertas.atrasadas(agora, ultimas)
    assert {r["fonte"]: r["motivo"] for r in linhas} == {
        "openmeteo_mar": "sem coleta boa há 15 h",
        "boia_rj4": "sem coleta boa há 48 h",
    }
    assert alertas.atrasadas(agora, {}) == []  # sem histórico não há atraso

    falha = {"fonte": "boia_rj4", "status": "falha", "erro": "HTTP 502"}
    assert rodar.codigo_de_saida([falha]) == 0
    assert rodar.codigo_de_saida([falha, *linhas]) == 1
    assert rodar.codigo_de_saida([{"fonte": "estado", "status": "falha", "erro": "x"}]) == 1


def test_execucao_grava_a_hora_de_toda_fonte_e_avisa_a_parada(tmp_path):
    armazem = Local(tmp_path)
    rodar.rodar(fontes_falsas(), armazem, relogio=relogio_fixo())
    ultimas = ler_estado(armazem, rodar.CHAVE_ULTIMAS)
    assert {"openmeteo_mar", "boia_rj4", rodar.EXECUCAO} <= set(ultimas)

    # 2 dias depois, com a boia caída o tempo todo: a falha de agora vira alerta
    resultados, chave_log = rodar.rodar(
        fontes_falsas(falhar="simcosta.furg.br"),
        armazem,
        todas=True,
        relogio=relogio_fixo(AGORA + timedelta(days=2)),
    )
    status = [(r["fonte"], r["status"]) for r in resultados]
    assert ("boia_rj4", "falha") in status and ("boia_rj4", "atrasada") in status
    assert rodar.codigo_de_saida(resultados) == 1
    assert json.loads(armazem.ler(chave_log))["contagem"]["atrasada"] == 1


def test_reserva_so_coleta_se_ninguem_coletou_nas_ultimas_3_horas(tmp_path):
    armazem = Local(tmp_path)
    rodar.rodar(fontes_falsas(), armazem, relogio=relogio_fixo())  # o Pi às 09:23

    # a reserva das 09:23 chegou às 11:40: o Pi já coletou, não repete
    duas_h = relogio_fixo(AGORA + timedelta(hours=2, minutes=17))
    resultados, chave_log = rodar.rodar(fontes_falsas(), armazem, reserva=True, relogio=duas_h)
    assert [r["status"] for r in resultados] == ["dispensada"] and chave_log is None
    assert rodar.codigo_de_saida(resultados) == 0  # ping normal: o Pi está em dia

    # o Pi caiu: a reserva chega 5 h depois da última coleta e coleta
    cinco_h = relogio_fixo(AGORA + timedelta(hours=5))
    resultados, chave_log = rodar.rodar(fontes_falsas(), armazem, reserva=True, relogio=cinco_h)
    assert {r["fonte"] for r in resultados} >= {"openmeteo_mar", "avisos_omm"}
    assert chave_log is not None


def test_anotacao_do_actions_numa_linha_so():
    erro = {"fonte": "boia_rj4", "status": "falha", "erro": "HTTP 502 x: <html>\n<body>"}
    assert rodar.anotacao(erro) == "::warning title=boia_rj4::HTTP 502 x: <html> <body>"
    parada = {"fonte": "boia_rj4", "status": "atrasada", "motivo": "sem coleta boa há 48 h"}
    assert rodar.anotacao(parada) == "::error title=boia_rj4::sem coleta boa há 48 h"
    linha = rodar.tabela_markdown([parada], None)
    assert "| boia_rj4 | atrasada | 0.0 | 0 | `sem coleta boa há 48 h` |" in linha
    assert "log: `nenhum`" in linha


def test_r2_lista_todas_as_paginas_e_local_tambem(tmp_path):
    chaves = [f"execucoes/dt=2026-11-30/{h:02d}2314.json" for h in range(0, 24, 3)]
    for armazem in (R2(S3Falso(), "praia-raw"), Local(tmp_path)):
        for chave in reversed(chaves):
            armazem.salvar(chave, b"{}")
        armazem.salvar("execucoes/dt=2026-12-01/002311.json", b"{}")
        assert armazem.listar("execucoes/dt=2026-11-30/") == chaves  # 8 = 4 páginas de 2
        assert armazem.listar("execucoes/dt=2026-11-29/") == []
