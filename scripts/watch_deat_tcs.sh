#!/bin/bash
# watch_deat_tcs.sh — Guardian genérico de workers HTR (DEAT/BIRT/MARR) por concelho.
#
# Serve os três workers (`output/workers/{deat,birt,marr}_tcs.py`) e qualquer
# concelho com inventário + listings:
#   TIPO=deat CONCELHO_CODIGO=tcs  -> Trancoso óbitos   (default)
#   TIPO=birt CONCELHO_CODIGO=pnh  -> Pinhel batismos
#   TIPO=marr CONCELHO_CODIGO=pnh  -> Pinhel casamentos
#
# - Relança o worker em ~1 min se cair (com .env carregado).
# - Proteção contra o bug de 20 Set: se o worker está vivo mas faz 0 ficheiros
#   novos durante 45 min, o teto diário das chaves está gasto: mata-o e
#   descansa até à meia-noite, relançando no dia seguinte.
# - Regista um ponto de estado a cada 8h (00h/08h/16h) em
#   output/daily_logs/watch_<tipo>_<codigo>.log
# - Instância única (flock) e arranque automático após reboot do servidor:
#     crontab -l  ->  @reboot /bin/bash -c 'cd /home/pxtkhw/projetos/obitos && \
#       TIPO=birt CONCELHO_CODIGO=pnh setsid nohup /bin/bash scripts/watch_deat_tcs.sh \
#       </dev/null >> output/daily_logs/watch_birt_pnh.log 2>&1'
#
# Uso: TIPO=birt CONCELHO_CODIGO=pnh scripts/watch_deat_tcs.sh
#      TIPO=deat scripts/watch_deat_tcs.sh --status   (verificação pontual)

set -u

OB="/home/pxtkhw/projetos/obitos"
# Concelho: tcs = Trancoso (default), pnh = Pinhel.
CODIGO="${CONCELHO_CODIGO:-tcs}"
# Tipo de registo: DEAT (default), BIRT (batismos) ou MARR (casamentos).
TIPO_RAW="${TIPO:-deat}"
TIPO=$(echo "$TIPO_RAW" | tr 'A-Z' 'a-z')
TIPO_UP=$(echo "$TIPO_RAW" | tr 'a-z' 'A-Z')
WORKER="$OB/output/workers/${TIPO}_tcs.py"
DATA_DIR="$OB/output/htr_text_$CODIGO"
WORKER_LOG="$OB/output/${TIPO}_$CODIGO.log"
LOG_DIR="$OB/output/daily_logs"
LOG="$LOG_DIR/watch_${TIPO}_$CODIGO.log"
LOCK="$LOG_DIR/watch_${TIPO}_$CODIGO.lock"
INSTANCE_LOCK="$LOG_DIR/watch_${TIPO}_$CODIGO.instance.lock"
STUCK_MIN=45
STUCK_SECS=$((STUCK_MIN * 60))
SLEEP=60
MAX_QUICK_RESTARTS=3

mkdir -p "$LOG_DIR"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

worker_alive() { pgrep -f "output/workers/${TIPO}_tcs.py --codigo $CODIGO" >/dev/null 2>&1; }

# Um worker com a fila vazia termina em <5s: não é erro. Só é erro se o log
# do worker tiver um traceback (falha de arranque real).
report_launch() {
    if worker_alive; then
        log "$1"
    elif tail -n 5 "$WORKER_LOG" 2>/dev/null | grep -qiE "Traceback|ModuleNotFoundError|SyntaxError|No such file"; then
        log "ERRO: relanço falhou (ver $WORKER_LOG)."
    else
        log "$1 (terminou rápido: sem trabalho pendente)."
    fi
}

total_files() { find "$DATA_DIR" -maxdepth 1 -name '*.json' 2>/dev/null | wc -l; }

keys_today() {
    python3 -c "
import json,sys
try:
    u=json.load(open('$OB/output/key_usage.json'))
except Exception:
    sys.exit(0)
import time
d=time.strftime('%Y-%m-%d')
print(sum(u.get(d,{}).values()))
" 2>/dev/null
}

launch_worker() {
    [ -e "$LOCK" ] && return 1  # outro supervisor já tratou
    ( flock -x 9
        # desl.igamos o nounset: o .env contém "$iw" (password Transkribus) que
        # rebenta com "unbound variable" sob set -u
        set +u
        cd "$OB" && set -a && source .env && set +a && \
        setsid nohup python3 -u "$WORKER" --codigo "$CODIGO" >> "$WORKER_LOG" 2>&1 < /dev/null &
        echo $! > "$LOCK"
        sleep 1
        rm -f "$LOCK"
    ) 9>"$LOCK"
    sleep 2
}

status_line() {
    local total done_mode alive keys
    total=$(total_files)
    alive="falecido"
    worker_alive && alive="vivo"
    keys=$(keys_today)
    local deat=0
    deat=$(grep -rl "\"record_type\": \"$TIPO_UP\"" "$DATA_DIR" 2>/dev/null | wc -l)
    log "ESTADO [$TIPO_UP $CODIGO] | worker=$alive | ficheiros_json=$total | ${TIPO_UP}_feitos=$deat | chaves_usadas_hoje=$keys"
}

if [ "${1:-}" = "--status" ]; then
    status_line
    exit 0
fi

# Instância única: dois guardians em simultâneo relançavam workers em
# duplicado (ex.: arranque manual por cima do @reboot do crontab).
# Fd 8, porque o fd 9 já é usado pelo flock do launch_worker().
exec 8>"$INSTANCE_LOCK"
if ! flock -n 8; then
    log "já existe um guardian ativo ($TIPO_UP $CODIGO) — a sair."
    exit 0
fi

# --- loop principal ---
LAST_TOTAL=$(total_files)
STUCK_START=""
WAIT_DAY=""
LAST_8H=""
QUICK_RESTARTS=0
LAST_RESTART_EPOCH=$(date +%s)
RUN_PRODUCED=0
RUN_START_TOTAL=$LAST_TOTAL

log "=== watch_${TIPO}_$CODIGO arrancou (relança em ~60s se o worker cair) ==="
status_line

while true; do
    now=$(date +%s)
    total=$(total_files)

    if worker_alive; then
        if [ "$total" -gt "$LAST_TOTAL" ]; then
            STUCK_START=""
            LAST_TOTAL=$total
            QUICK_RESTARTS=0
        elif [ -z "$STUCK_START" ]; then
            STUCK_START=$now
        fi
        [ "$total" -gt "$RUN_START_TOTAL" ] && RUN_PRODUCED=1

        if [ -n "$STUCK_START" ] && [ $((now - STUCK_START)) -ge $STUCK_SECS ]; then
            log "aviso: 0 ficheiros novos em ${STUCK_MIN}min com worker vivo — teto diário provavelmente gasto. A matar e a descansar até à meia-noite."
            pkill -f "output/workers/${TIPO}_tcs.py --codigo $CODIGO"
            STUCK_START=""
            WAIT_DAY=$(date +%Y-%m-%d)
            LAST_TOTAL=$total
        fi
    else
        # worker morto: relança, exceto se estamos a aguardar o reset diário
        if [ "$WAIT_DAY" != "$(date +%Y-%m-%d)" ] || [ -z "$WAIT_DAY" ]; then
            # trabalho esgotado? a última ronda terminou NORMAL ("Total files in
            # disco") sem ter produzido ficheiro nenhum e durou mais que 1min.
            # Nesse caso a fila está vazia: descansa 8h e só então volta a ver.
            if [ "$RUN_PRODUCED" -eq 0 ] \
               && [ $((now - LAST_RESTART_EPOCH)) -gt 60 ] \
               && tail -n 6 "$WORKER_LOG" 2>/dev/null | grep -q "Total files in disco:"; then
                status_line
                log "trabalho esgotado — a descansar 8h; no fim relança 1x para retentar falhas."
                sleep 28800
                RUN_PRODUCED=0
                RUN_START_TOTAL=$(total_files)
                # Sem este relanço o guardian ficava preso para sempre neste
                # ramo (o log do worker não muda) e as páginas que falharam
                # (ex.: ficheiros de 0 bytes) nunca eram retentadas.
                log "fim do descanso — a relançar para retentar páginas falhadas/vazias."
                launch_worker
                LAST_RESTART_EPOCH=$(date +%s)
                LAST_TOTAL=$(total_files)
                sleep 5
                report_launch "worker relançado (retry)."
                continue
            fi
            # crash em cadeia? backoff se relança sem nenhum progresso
            if [ $((now - LAST_RESTART_EPOCH)) -lt 120 ]; then
                QUICK_RESTARTS=$((QUICK_RESTARTS + 1))
            else
                QUICK_RESTARTS=0
            fi
            if [ "$QUICK_RESTARTS" -ge "$MAX_QUICK_RESTARTS" ]; then
                log "aviso: $MAX_QUICK_RESTARTS relanços sem progresso — pausa de 10 min."
                sleep 600
                QUICK_RESTARTS=0
                continue
            fi
            log "worker falecido — a relançar."
            RUN_START_TOTAL=$(total_files)
            RUN_PRODUCED=0
            launch_worker
            LAST_RESTART_EPOCH=$(date +%s)
            sleep 5
            report_launch "worker relançado."
            LAST_TOTAL=$(total_files)
        fi
    fi

    # ponto de estado a cada 8h (00/08/16)
    hour_tag=$(date +%H)
    case "$hour_tag" in
        00|08|16)
            if [ "$LAST_8H" != "$hour_tag" ]; then
                status_line
                LAST_8H=$hour_tag
            fi
            ;;
        *) LAST_8H="" ;;
    esac

    sleep "$SLEEP"
done