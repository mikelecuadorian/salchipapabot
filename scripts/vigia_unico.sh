#!/data/data/com.termux/files/usr/bin/bash
# Wrapper del VIGÍA ÚNICO (17-dic-2026).
# Reemplaza a los 4 vigías viejos: cédula / cuenta / orden.
# Corre cada hora en el minuto :07 (job Hermes, no_agent).
exec python3 /root/.hermes/scripts/vigia_unico.py "$@"
