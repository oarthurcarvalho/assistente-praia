#!/usr/bin/env bash
# Dispara o workflow "coleta" no GitHub Actions. Roda no Pi, pelo crontab, a cada 3 h:
#
#   23 */3 * * *  $HOME/repos/assistente-praia/pi/disparar_coleta.sh >> $HOME/logs/disparo_praia.log 2>&1
#
# O token fino (só Actions: Read and write neste repositório) fica num arquivo fora
# do repositório, com permissão 600, já no formato de cabeçalho HTTP:
#
#   Authorization: Bearer github_pat_...
#
# O curl lê o cabeçalho do arquivo (-H @arquivo): o token não aparece no `ps` nem no log.
set -euo pipefail

CABECALHO="${HOME}/.config/assistente-praia/github_token"
URL="https://api.github.com/repos/oarthurcarvalho/assistente-praia/actions/workflows/coleta.yml/dispatches"

# 204 = disparado. -f transforma 4xx/5xx em erro; --retry cobre falha de rede passageira.
# A falha também leva data: em 29/11 o log só dizia "Could not resolve host", sem quando.
if curl -fsS --retry 3 --retry-all-errors --max-time 30 \
    -X POST "$URL" \
    -H @"$CABECALHO" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    -d '{"ref": "main", "inputs": {"todas": false}}'; then
    echo "$(date -u +%FT%TZ) disparado"
else
    codigo=$?
    echo "$(date -u +%FT%TZ) falhou (curl saiu com $codigo)"
    exit "$codigo"
fi
