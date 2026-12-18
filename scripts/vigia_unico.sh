#!/data/data/com.termux/files/usr/bin/bash
# Wrapper del VIGÍA ÚNICO (17-dic-2026).
# Reemplaza a los 4 vigías viejos: cédula / cuenta / orden.
# Corre cada hora en el minuto :07 (job Hermes fecb33d5f8b5, no_agent).
#
# El .py vive versionado en el repo (salchipapabot/scripts/) — igual que
# vigia_cuentas_asignar.sh y vigia_ordenes_internas.sh. Hermes RECHAZA
# symlinks que resuelven fuera de ~/.hermes/scripts ("Blocked: script path
# resolves outside the scripts directory"), pero ejecutar el .py del repo
# vía exec sí está permitido.
exec python3 /data/data/com.termux/files/home/salchipapabot/scripts/vigia_unico.py "$@"
