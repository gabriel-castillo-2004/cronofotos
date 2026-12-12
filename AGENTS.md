# AGENTS.md — Photo Organizer

Estándares arquitectónicos obligatorios para todo agente que trabaje en este repositorio:

1. **Separación estricta de capas en `src/photo_organizer/`:**
   - `domain/`: reglas puras de taxonomía (`01_Recuerdos`, `02_Capturas_y_Documentos`, `03_Redes_y_Descargas`, `_Revision_Manual`), heurísticas de capturas/redes, clustering temporal/espacial y normalización de nombres. **Cero imports de FastAPI ni SQLite.**
   - `adapters/`: módulos aislados para `ExifTool`, `FFmpeg`/`FFprobe`, sidecars JSON de Google Takeout, geocodificación offline, cliente de IA, miniaturas y acceso a SQLite.
   - `services/`: casos de uso (ingesta/jobs, mutaciones de árbol, álbumes inteligentes/búsqueda y exportación segura en dos fases).
   - `api/`: esquemas Pydantic (`schemas.py`) y routers FastAPI separados (`health_routes.py`, `jobs_routes.py`, `tree_routes.py`, `media_routes.py`, `export_routes.py`, `ai_routes.py`).
   - `main.py`: `< 150` líneas (solo `create_app()`, montaje de estáticos, routers y arranque).
2. **Límite de tamaño:** ningún archivo fuente `.py` dentro de `src/photo_organizer/` puede superar las **350 líneas**, y ningún archivo `.js` dentro de `src/photo_organizer/static/` puede superar las **300 líneas**.
3. **Complejidad ciclomática:** máximo `C901 <= 10` por función o método.
4. **Cero monolitos UI incrustados:** HTML, CSS y módulos ES nativos (`static/js/*.js`) van en `src/photo_organizer/static/` y deben pasar `node --check`.
5. **Tipado estricto** en funciones públicas y rutas validadas con `resolve().is_relative_to(...)`.
6. **Pruebas aisladas** usando exclusivamente `tmp_path` y `monkeypatch` en `tests/`.
7. **Compuerta obligatoria:** ejecuta `.\check.ps1` antes de terminar cualquier tarea y verifica `CHECK OK: TODO EN VERDE`.
