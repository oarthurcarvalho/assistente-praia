import csv
import json
from datetime import date, datetime

from coletor import cobertura
from coletor.armazenamento import Local
from coletor.execucao import chave_execucao


def gravar_log(armazem, inicio: str, fontes=(("openmeteo_mar", "ok"),)):
    """Um log como o do coletor.rodar: só os campos que a cobertura lê."""
    quando = datetime.fromisoformat(f"{inicio}+00:00")
    log = {"inicio": quando.isoformat(), "fontes": [{"fonte": f, "status": s} for f, s in fontes]}
    armazem.salvar(chave_execucao(quando), json.dumps(log).encode())


def test_dia_completo_pelo_pi(tmp_path):
    armazem = Local(tmp_path)
    for hora in range(0, 24, 3):
        gravar_log(armazem, f"2026-12-01T{hora:02d}:23:12")
    r = cobertura.cobertura_dia(armazem, date(2026, 12, 1))
    assert (r["execucoes"], r["blocos_cobertos"], r["cobertura_pct"]) == (8, 8, 100.0)
    assert r["maior_intervalo_h"] == 3.0
    assert r["atraso_medio_min"] == 0.2  # 12 s


def test_29_11_o_wifi_do_pi_travou_as_06_13(tmp_path):
    armazem = Local(tmp_path)
    for hora in ("00:23:11", "03:23:14", "06:23:15"):
        gravar_log(armazem, f"2026-11-29T{hora}")
    gravar_log(armazem, "2026-11-30T03:23:14")  # o Pi voltou: já é do dia seguinte
    r = cobertura.cobertura_dia(armazem, date(2026, 11, 29))
    assert (r["blocos_cobertos"], r["cobertura_pct"]) == (3, 37.5)
    assert r["maior_intervalo_h"] == 18.0  # de 06:23 até 00:23 do dia 30


def test_cron_atrasado_cai_no_bloco_que_estava_marcado(tmp_path):
    armazem = Local(tmp_path)
    gravar_log(armazem, "2026-11-28T03:21:53")  # a das 00:23, 2 h 58 atrasada
    gravar_log(armazem, "2026-11-28T03:40:00")  # a das 03:23, 17 min atrasada
    gravar_log(armazem, "2026-11-28T03:50:00")  # 2ª execução no mesmo bloco: não conta 2x
    gravar_log(armazem, "2026-11-29T00:10:00")  # em dt=29, mas é do bloco das 21:23 do dia 28
    gravar_log(armazem, "2026-11-28T00:05:00")  # em dt=28, mas é do bloco das 21:23 do dia 27
    r = cobertura.cobertura_dia(armazem, date(2026, 11, 28))
    assert (r["execucoes"], r["blocos_cobertos"]) == (4, 3)
    assert r["atraso_medio_min"] == round((178 + 53 / 60 + 17 + 167) / 3, 1)


def test_dia_sem_nenhuma_execucao(tmp_path):
    r = cobertura.cobertura_dia(Local(tmp_path), date(2026, 11, 20))
    assert (r["execucoes"], r["cobertura_pct"], r["atraso_medio_min"]) == (0, 0.0, "")
    assert r["maior_intervalo_h"] == 24.0


def test_contagem_por_fonte(tmp_path):
    armazem = Local(tmp_path)
    gravar_log(armazem, "2026-11-30T06:23:11", [("boia_rj4", "falha"), ("ioc_niteroi", "ok")])
    gravar_log(armazem, "2026-11-30T12:23:15", [("boia_rj4", "ok"), ("avisos_omm", "sem_mudanca")])
    r = cobertura.cobertura_dia(armazem, date(2026, 11, 30))
    assert r["falhas"] == 1
    assert r["fontes"]["boia_rj4"] == {"ok": 1, "sem_mudanca": 0, "falha": 1, "atrasada": 0}
    assert [ln["fonte"] for ln in cobertura.linhas_fontes(r)] == [
        "avisos_omm", "boia_rj4", "ioc_niteroi",
    ]  # fmt: skip
    assert "| 2026-11-30 | boia_rj4 | 1 | 0 | 1 |" in cobertura.tabela_markdown([r])


def test_csv_refazer_um_dia_troca_a_linha_sem_duplicar(tmp_path):
    caminho = tmp_path / "relatorios" / "cobertura.csv"
    dia = {c: 0 for c in cobertura.COLUNAS}
    cobertura.gravar_csv(caminho, cobertura.COLUNAS, [{**dia, "data": "2026-11-29"}])
    cobertura.gravar_csv(caminho, cobertura.COLUNAS, [{**dia, "data": "2026-11-28"}])
    cobertura.gravar_csv(caminho, cobertura.COLUNAS, [{**dia, "data": "2026-11-29", "falhas": 7}])
    with caminho.open() as arquivo:
        linhas = list(csv.DictReader(arquivo))
    assert [(ln["data"], ln["falhas"]) for ln in linhas] == [
        ("2026-11-28", "0"),
        ("2026-11-29", "7"),
    ]
