# assistente-praia

> Rascunho. A versão final sai no sáb 12/12, junto com a tag `v1.0-coletor`.

Coletor de dados de mar e praia do Rio de Janeiro: previsão de onda e tempo, avisos de
ressaca, boia e marégrafo, guardados brutos a cada 3 horas desde 28/11/2026. É a base de um
assistente que, a partir de abril de 2027, vai responder perguntas como "vale ir ao Arpoador
no sábado de manhã?".

## Como funciona

```
Pi (cron 23 */3) ──dispara──► GitHub Actions (coleta.yml) ──► Cloudflare R2 (bruto .json.gz)
schedule do GitHub ─reserva─┘        │                              │
                                     ├─► healthchecks.io            ├─► cobertura.yml (03h): relatorios/
                                     └─► log por execução           └─► sincronizar.yml (04h): Volume Databricks
```

- **Bruto imutável.** Cada resposta é guardada como veio, comprimida, uma pasta por dia em UTC.
  O parse fica para depois, sobre o dado real.
- **Só o que mudou.** Páginas de avisos são comparadas por sha256 do texto normalizado.
- **Nada depende do horário do cron.** O schedule do GitHub atrasa de 2 a 22 h ou não roda: a
  coleta é disparada pelo Pi, o schedule é só reserva, e cada job decide o que fazer pelo que
  falta (fontes vencidas, dias não medidos, arquivos ausentes no Volume), não pela hora.
- **A coleta se mede sozinha.** `relatorios/cobertura.csv` diz, por dia, quantas das 8 execuções
  aconteceram e com que atraso; abaixo de 90% abre issue.

## Números medidos

Semana de 01 a 07/12/2026 ([tabela completa](relatorios/semana_2026-12-01.md)), comparada com
a estimativa do plano de 16/11:

| | medido | plano |
|---|--:|--:|
| cobertura (blocos de 3 h com coleta) | 100% (56 de 56) | ≥ 90% |
| atraso médio do disparo | 2,8 min | — |
| duração da coleta em si (média / máxima) | 7,1 s / 50 s | — |
| minutos cobrados por job de coleta | ~1,2 (82 min / 70 jobs) | ~1,5 |
| volume bruto por mês | 38,5 MB | ~35 MB |
| ... dos quais a página de avisos do CHM | 24,8 MB | ≤ 20 MB |
| minutos de Actions por mês | 429 | ~450 |
| escritas no R2 por mês | ~1.850 | ~3.000 |
| espaço no R2 em 1 ano | 0,5 GB | 0,4 GB |
| custo | R$ 0 | R$ 0 |

Regenerar: `python -m coletor.semana --inicio AAAA-MM-DD`.

## Fontes e licenças

- [Open-Meteo](https://open-meteo.com/) (Marine e Forecast; MF-WAM, ECMWF WAM, GFS Wave, ERA5),
  CC-BY 4.0.
- Avisos de mau tempo: Centro de Hidrografia da Marinha (CHM) e boletins METAREA V da OMM.
- Balneabilidade: INEA.
- Boia RJ-4: SiMCosta. Marégrafo de Niterói: IOC Sea Level Monitoring.

## Licença

Código sob MIT. Os dados pertencem às fontes acima e seguem as licenças delas.
