"""Compatibilidad con los comandos del bot anterior en Heroku.

- `python3 main.py run_bot_polling`     -> arranca la v2 (python -m swappa_monitor bot)
- `python3 main.py run_scheduler_check` -> NO hace nada a propósito: la v2 tiene su propio scheduler
  dentro del worker. Si el job de Heroku Scheduler siguiera revisando, abriría un segundo Chrome en otro
  dyno y duplicaría avisos. Borra ese job en el dashboard (Resources -> Heroku Scheduler).
"""
import sys

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run_bot_polling"
    if cmd == "run_scheduler_check":
        print("swappa-monitor v2: el scheduler va dentro del worker. Este job de Heroku Scheduler ya no hace "
              "falta: bórralo en Resources -> Heroku Scheduler.")
        sys.exit(0)
    from swappa_monitor.__main__ import main

    main(["bot"] if cmd == "run_bot_polling" else sys.argv[1:])
