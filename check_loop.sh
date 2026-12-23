#!/bin/bash
# Проверяет сайты раз в INTERVAL секунд, пока не пройдёт DURATION секунд. После каждой проверки сохраняет состояние.
INTERVAL=${INTERVAL:-1800}; DURATION=${DURATION:-19800}; CMD=${CMD:-python monitor.py}
save() {
  if [ -f state.json ]; then
    git add state.json; [ ! -f stats.json ] || git add stats.json
    git diff --cached --quiet || git commit -qm "state"
  fi
  git pull -q --rebase && git push -q || echo "Не удалось сохранить состояние, повтор после следующей проверки"
}
start=$SECONDS; good=0
while :; do
  begin=$SECONDS
  echo "=== Проверка $(date -u '+%F %H:%M') UTC"
  if timeout 1200 $CMD; then good=$((good+1)); else echo "Проверка не удалась"; fi
  save
  [ "$EXAMPLE" = "true" ] && break
  wait=$((INTERVAL-(SECONDS-begin))); [ $wait -gt 0 ] || wait=1
  [ $((SECONDS-start+wait)) -lt $DURATION ] || break
  sleep $wait
done
[ $good -gt 0 ]
