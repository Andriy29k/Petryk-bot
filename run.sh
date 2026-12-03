#!/data/data/com.termux/files/usr/bin/sh
# Запускає бота і перезапускає його, якщо він впав.
cd "$(dirname "$0")"
while true; do
  python bot.py >> bot.log 2>&1
  echo "$(date) bot exited, restarting in 10s" >> bot.log
  sleep 10
done
