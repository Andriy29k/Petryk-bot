#!/data/data/com.termux/files/usr/bin/sh
# Запускає бота і перезапускає його, якщо він впав. Друга копія не стартує (run.pid).
cd "$(dirname "$0")"
if [ -f run.pid ] && kill -0 "$(cat run.pid)" 2>/dev/null; then
  echo "Бот уже запущений (pid $(cat run.pid))"
  exit 0
fi
echo $$ > run.pid
while true; do
  # лог понад ~1 МБ відкладаємо в bot.log.1 (зберігається одна попередня копія)
  if [ -f bot.log ] && [ "$(wc -c < bot.log)" -gt 1000000 ]; then
    mv bot.log bot.log.1
  fi
  python bot.py >> bot.log 2>&1
  echo "$(date) bot exited, restarting in 10s" >> bot.log
  sleep 10
done
