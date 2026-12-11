# CAD-Jarvis

Параметрический AI-ассистент для 3D-моделирования (`OpenSCAD Manifold + BOSL2`) с голосовым управлением Push-to-Talk, визуальной самопроверкой (4-ракурсный Vision Loop) и лёгким браузерным 3D-вьювером (`Three.js`), оптимизированный под Windows 11 (`< 1 ГБ` ОЗУ при закрытом IDE).

## Быстрый запуск боевого режима (при закрытом Antigravity)

1. Убедитесь, что в локальном файле `.env` задан `GEMINI_API_KEY` (шаблон — в `.env.example`, сам `.env` в `.gitignore`).
2. Закройте Antigravity и выполните **одну команду в PowerShell** из корня репозитория `CAD-Jarvis`:

```powershell
.\.venv\Scripts\python.exe -m cad_jarvis.runtime.server
```

3. Откройте в браузере **`http://127.0.0.1:8765`**:
   - удерживайте **`Space`** (или кнопку **Hold `[Space]` to Speak**) для голосовой команды либо введите текст в чат;
   - используйте **Wireframe / Edges** и ползунок **Cutaway Y** для осмотра внутренних полостей в реальном времени;
   - переключатель **TTS: ON/OFF** управляет коротким голосовым отчётом браузера (`ru-RU`).

*(По умолчанию HTTP работает на `127.0.0.1:8765`, WebSocket — на `127.0.0.1:8766`; порт и модель настраиваются через `CAD_JARVIS_PORT` и `GEMINI_MODEL`.)*

## Архитектура

Подробная 4-контурная архитектура и журнал решений (ADR-001..ADR-005):
- [docs/architecture.md](docs/architecture.md)
- [prompts/cad_system.md](prompts/cad_system.md) — системный промпт Контура B
- `src/cad_jarvis/` — ядро компиляции OpenSCAD, pure-stdlib аудит бинарного STL, 4-ракурсная сетка Vision Loop (`Pillow`) и хранилище снимков `workspace/`
- `src/cad_jarvis/mcp_server/` — локальный `stdio` MCP-сервер `cad_jarvis_mcp` (8 типизированных инструментов)
- `src/cad_jarvis/runtime/` — автономный оркестратор (`google-genai` + `mcp` + `websockets` + localhost HTTP)
- `viewer/index.html` — zero-build `Three.js` + `STLLoader` 3D HUD с Push-to-Talk

## Проверка и тесты

```powershell
# 1. Инварианты репозитория и stdlib-граница (project-seed)
python .seed/scripts/verify.py

# 2. Stdlib-тесты governance-слоя и Code-Mode CLI
python -m unittest discover -s tests -p "test_*.py" -v

# 3. Тесты прикладного ядра, MCP-сервера и автономного рантайма (.venv)
.\.venv\Scripts\python.exe -m unittest discover -s tests_app -p "test_*.py" -v
```

## Лицензия

[MIT](LICENSE)
