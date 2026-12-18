#!/data/data/com.termux/files/usr/bin/bash
# Wrapper del vigía de órdenes internas.
# El script vive versionado en el repo (salchipapabot/scripts/) y este wrapper
# existe porque Hermes RECHAZA symlinks que resuelven fuera de ~/.hermes/scripts:
#   "Blocked: script path resolves outside the scripts directory"
# Ejecutar el .py del repo vía subprocess sí está permitido.
exec python3 /data/data/com.termux/files/home/salchipapabot/scripts/vigia_ordenes_internas.py "$@"
