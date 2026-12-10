from datetime import date

from coletor import semana


def log(inicio, *fontes, duracao=5.0):
    return {"inicio": inicio, "duracao_s": duracao, "fontes": list(fontes)}


LOGS = [
    log(
        "2026-12-01T00:23:10+00:00",
        {"fonte": "openmeteo_mar", "status": "ok", "bytes": 20_000},
        {"fonte": "avisos_chm", "status": "sem_mudanca", "bytes": 0},
        duracao=4.0,
    ),
    log(
        "2026-12-01T03:23:10+00:00",
        {"fonte": "openmeteo_mar", "status": "ok", "bytes": 22_000},
        {"fonte": "avisos_chm", "status": "ok", "bytes": 600_000},
        {"fonte": "boia_rj4", "status": "falha", "erro": "502"},
        duracao=8.0,
    ),
]
TAMANHO_DOS_LOGS = {
    "execucoes/dt=2026-12-01/002310.json": 1_000,
    "execucoes/dt=2026-12-01/032310.json": 1_500,
}


def test_por_fonte_conta_status_soma_bytes_e_inclui_os_logs():
    fontes = semana.por_fonte(LOGS, TAMANHO_DOS_LOGS)
    assert fontes["openmeteo_mar"]["ok"] == 2
    assert fontes["openmeteo_mar"]["bytes"] == 42_000
    assert fontes["avisos_chm"]["sem_mudanca"] == 1
    assert fontes["avisos_chm"]["bytes"] == 600_000
    assert fontes["boia_rj4"]["falha"] == 1  # falha sem "bytes" não quebra a soma
    assert fontes[semana.LOG] == {"ok": 2, "bytes": 2_500}


def test_linhas_plano_projeta_o_mes_a_partir_da_semana():
    fontes = semana.por_fonte(LOGS, TAMANHO_DOS_LOGS)
    linhas = {ln["linha"]: ln for ln in semana.linhas_plano(fontes, dias=1)}
    assert linhas["Open-Meteo mar"]["mb_semana"] == 0.042
    assert round(linhas["Open-Meteo mar"]["mb_mes"], 2) == 1.26  # 0,042 MB/dia × 30
    assert linhas["Open-Meteo mar"]["mb_mes_plano"] == 7
    assert linhas["Boia RJ-4"]["mb_semana"] == 0  # só falhou


def test_duracoes():
    assert semana.duracoes(LOGS) == {"execucoes": 2, "media_s": 6.0, "maxima_s": 8.0}
    assert semana.duracoes([])["execucoes"] == 0


def test_minutos_actions_arredonda_cada_execucao_para_cima():
    runs = [
        {
            "name": "coleta",
            "status": "completed",
            "run_started_at": "2026-12-01T00:23:05Z",
            "updated_at": "2026-12-01T00:23:35Z",  # 30 s -> 1 min
        },
        {
            "name": "coleta",
            "status": "completed",
            "run_started_at": "2026-12-01T03:23:05Z",
            "updated_at": "2026-12-01T03:24:15Z",  # 70 s -> 2 min
        },
        {"name": "coleta", "status": "in_progress", "run_started_at": "2026-12-01T06:23:05Z"},
    ]
    assert semana.minutos_actions(runs) == {"coleta": {"execucoes": 2, "minutos": 3}}


def test_escritas_contam_arquivos_logs_e_estado():
    fontes = semana.por_fonte(LOGS, TAMANHO_DOS_LOGS)
    # 3 brutos ok + 2 logs + 2 estados × 2 execuções = 9 escritas num dia
    assert semana.escritas_por_mes(fontes, execucoes=2, dias=1) == 9 * 30


def test_cobertura_da_semana_so_os_dias_da_janela(tmp_path):
    csv = tmp_path / "cobertura.csv"
    csv.write_text(
        "data,execucoes,blocos_cobertos,cobertura_pct,maior_intervalo_h,atraso_medio_min,falhas\n"
        "2026-11-30,7,7,87.5,6.0,10.0,0\n"
        "2026-12-01,8,8,100.0,3.0,0.4,0\n"
        "2026-12-02,8,8,100.0,5.4,18.0,1\n",
        encoding="utf-8",
    )
    cob = semana.cobertura_da_semana(date(2026, 12, 1), 7, csv)
    assert cob["dias_medidos"] == 2
    assert cob["cobertura_pct"] == 100.0
    assert cob["atraso_min"] == 9.2
    assert cob["maior_intervalo_h"] == 5.4
