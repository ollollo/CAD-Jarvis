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

*(По умолчанию HTTP работает на `127.0.0.1:8765`, WebSocket — на `127.0.0.1:8766`, лимит шагов `CAD_JARVIS_MAX_STEPS=18`.)*

### Настройка каскада моделей Gemini и резервного провайдера (`.env`)

- **Каскад Gemini (по умолчанию `LLM_PROVIDER=gemini`):** при `429 limit: 0`, `PerDay` или `404` оркестратор мгновенно переключается на следующую модель, а при минутном `429 PerMinute` делает до 2 повторов с backoff:
  ```ini
  LLM_PROVIDER=gemini
  GEMINI_MODELS=gemini-3.8-flash,gemini-3.5-flash-lite
  CAD_JARVIS_MAX_STEPS=18
  ```
- **Резервный OpenAI-совместимый провайдер (OpenRouter / Groq + опциональный Groq Whisper STT):**
  ```ini
  LLM_PROVIDER=openai_compat
  OPENAI_COMPAT_BASE_URL=https://openrouter.ai/api/v1
  OPENAI_COMPAT_API_KEY=...
  OPENAI_COMPAT_MODEL=google/gemma-4-31b-it:free
  GROQ_API_KEY=...   # опционально для голоса Push-to-Talk (whisper-large-v3)
  ```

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
