# DECISIONS.md — registro de decisiones de diseño

Por qué el código es como es. Cada entrada recoge una decisión, su razón y,
cuando aplica, las alternativas descartadas.

Formato: ADR ligero (Architecture Decision Record).

---

## 1. Nombre: `husk`

**Decisión:** el paquete se llama `husk` ("cáscara").
**Por qué:** un scaffold de agente es la cáscara mínima alrededor del modelo: el
LLM aporta la capacidad y `husk` la estructura delgada que lo convierte en un
agente que actúa. Es neutro (sin dominio), corto e importable (`import husk`).
**Descartado:** nombres ligados a un dominio concreto. La especialización vive
en paquetes de plugins, no en el núcleo.

## 2. Layout `src/`

**Decisión:** el código vive en `src/husk/`.
**Por qué:** evita el error clásico de que los tests importen el código del
directorio en vez del paquete instalado. Con `src/`, importar `husk` exige
instalarlo (`pip install -e .`), igual que hará un usuario real.

## 3. Presupuesto de minimalismo como test de CI

**Decisión:** `tests/test_loc_budget.py` falla si el núcleo supera **800 SLOC**
o **3 dependencias** de runtime. Estado actual: **609 SLOC, 1 dependencia**
(httpx).
**Por qué:** el minimalismo es la tesis del proyecto. Una intención escrita en
el README se erosiona; un test que rompe el build es un **invariante
verificable**. Se cuentan las líneas no vacías y no comentario, **incluidos los
docstrings** (criterio conservador: nunca infra-contar para colar código).
**Nota:** las dependencias de *build* (hatchling) y de *dev* (pytest) no
cuentan; el límite es solo de runtime.

## 4. Una sola dependencia de runtime: `httpx`

**Decisión:** httpx y nada más. Docker se controla por su **CLI** (subprocess),
no con la librería `docker` de Python.
**Por qué:** cada dependencia es superficie de ataque, peso y una razón más
para que algo se rompa. El SDK de Docker arrastra mucho para lo que ya hacen
`docker run` y `docker exec`. httpx aporta timeouts y un cliente HTTP sólido.
**Descartado:** el SDK oficial de OpenAI. Ataría el proyecto a un proveedor y a
su ritmo de releases; `/chat/completions` es un estándar de facto y se habla a
mano en ~50 líneas.

## 5. Bucle ReAct propio, sin framework (`core/loop.py`)

**Decisión:** el bucle es propio: se envía la conversación al modelo; si pide
herramientas, se ejecutan y se le devuelven las observaciones; si no, es la
respuesta final.
**Por qué:** es el corazón del sistema y debe leerse de un vistazo (~100 SLOC).
Un agente es *prompt + bucle + ventana de contexto + parser de acciones*.
Frameworks como LangChain esconden esto tras capas de abstracción innecesarias.
**Detalle clave:** `_dispatch` **nunca lanza**. Si una herramienta falla, o el
modelo emite una llamada mal formada (sin `id`, sin nombre, JSON inválido), el
error se convierte en una observación de texto para que el modelo lo corrija.

## 6. Degradación elegante en vez de excepción

**Decisión:** al agotar el límite de pasos, el timeout o ante un error del
proveedor (429, 5xx, red), no se lanza una excepción: se pide al modelo **una
última respuesta de mejor esfuerzo** sin más herramientas.
**Por qué:** un agente real choca con límites constantemente. "Me he quedado sin
presupuesto, esto es lo que tengo" es mucho más útil que un stack trace.

## 7. Sandbox de dos niveles con fallback avisado (`sandbox/container.py`)

**Decisión:**
- **Tier 1:** contenedor Docker efímero y endurecido: sin red, usuario no-root,
  `--cap-drop ALL`, `no-new-privileges`, rootfs de solo lectura con tmpfs en
  `/work` y `/tmp`, límites de CPU/memoria/PIDs, `--rm`. El timeout se aplica
  **dentro** del contenedor (`timeout -s KILL`), así que un comando colgado
  muere de verdad y no solo su cliente.
- **Tier 0:** subprocess en un directorio temporal del host, **con aviso de que
  no hay aislamiento**. Prefiere un shell POSIX; si solo hay `cmd.exe`, se le
  indica al modelo en el prompt de sistema (`shell_hint`). Cada comando se
  escribe a un script temporal y se ejecuta el fichero, lo que evita los
  problemas de comillas de Windows (`list2cmdline`).
**Por qué:** "seguro por diseño" no puede significar "no arranca sin Docker".
El fallback permite desarrollar y testear en cualquier máquina, pero avisa de
que no es apto para comandos no confiables. `auto` comprueba que el demonio de
Docker responde (`docker info`), no solo que exista el binario.

## 8. Seguridad genérica, no específica de dominio (`core/safety.py`)

**Decisión:** la deny-list solo bloquea acciones peligrosas para el **host**,
sea cual sea la tarea (`rm -rf /`, `mkfs`, fork bomb, `shutdown`…). Cualquier
política más específica es un plugin, no núcleo.
**Por qué:** el núcleo es agnóstico de dominio; meter reglas de un dominio
concreto rompería esa neutralidad.
**HITL:** `Safety.hitl` es un `callable(prompt) -> bool`. Por defecto aprueba
(ejecución no interactiva); la CLI con `--approve` lo sustituye por una
confirmación real. Las herramientas marcadas `risky=True` pasan siempre por ese
filtro (la de shell lo está por defecto).
**Límite honesto:** la deny-list **no** es la frontera de seguridad; lo es el
sandbox. La deny-list es un filtro barato y un disparador de HITL.

## 9. Compactación de contexto al 80% (`core/context.py`)

**Decisión:** se estiman los tokens (~4 caracteres/token) y, al llegar al 80%
de la ventana, se compacta: se conservan el prompt de sistema, la tarea
original, un resumen del tramo intermedio (escrito por el propio LLM) y los
últimos turnos.
**Por qué:** las ejecuciones largas desbordan la ventana. Resumir el tramo
intermedio conserva lo útil y reduce el coste.
**Detalles:**
- La estimación cuenta también los `tool_calls` y las especificaciones de las
  herramientas; en un agente que usa herramientas, ahí está la mayor parte del
  contenido.
- La cola conservada nunca empieza por un mensaje `tool` huérfano: la API lo
  rechaza si no va justo detrás del `assistant` con sus `tool_calls`.
- El resumen se inserta con rol `user`, no como un segundo `system`, porque
  algunos proveedores (plantillas de Ollama, gateways estrictos) ignoran o
  rechazan un `system` que no va al principio.
**Límite conocido:** la estimación por caracteres es aproximada. Basta para
*decidir cuándo* compactar; un tokenizador real añadiría una dependencia.

## 10. Logging en JSONL, una línea por evento (`cli.py`)

**Decisión:** cada evento (`run_start`, `assistant`, `tool_call`,
`tool_result`, `denied`, `provider_error`, `degrade`, `run_end`) es un objeto
JSON en su propia línea.
**Por qué:** auditable y reproducible. JSONL se filtra con `grep`, se compara
con `diff` y se procesa en streaming. Por defecto va a stderr y `--log fichero`
lo manda a disco; el log nunca se mezcla con la respuesta final (stdout).

## 11. Idioma

**Decisión:** código, comentarios y README en inglés (audiencia open source
internacional); este registro de decisiones, en español.

## 12. Robustez frente a fallos: revisión adversarial

**Qué:** tras la primera versión se hizo una revisión adversarial por áreas
(bucle y protocolo, sandbox, multiplataforma, compactación, tests y
empaquetado), con un verificador por hallazgo que intentaba refutarlo. Solo se
aceptaron los fallos con un escenario reproducible: salieron 16, más un 17º que
apareció al ejecutar en Windows real. Todos están corregidos y la mayoría tiene
test:

- **Bucle:** llamadas a herramientas mal formadas y errores del proveedor ya no
  tumban la ejecución; degradan.
- **Proveedor:** un HTTP 200 sin `choices` (errores pasados como 200, filtros de
  contenido, respuestas vacías) da un error claro en vez de un `KeyError`.
- **Sandbox:** timeout aplicado dentro del contenedor, contenedor endurecido,
  fallback correcto con el demonio de Docker apagado, setup con timeout.
- **Multiplataforma:** salida decodificada en UTF-8 con `errors="replace"`,
  `PYTHONUTF8=1` en los procesos hijos, stdout tolerante a cualquier carácter,
  limpieza robusta de temporales en Windows y ejecución vía script temporal.
- **Contexto:** estimación que cuenta `tool_calls` y specs, y resumen con un rol
  portable.

**Coste:** 488 → 609 SLOC, dentro del presupuesto.
**Lección:** casi ningún fallo estaba en el camino feliz; estaban en los bordes
(red, respuestas raras del proveedor, el sistema operativo real). Y algunos
solo aparecen al ejecutar: los tests y la revisión estática son necesarios,
pero no suficientes.

---

## Próximos pasos

- Capa de herramientas especializadas como plugins, sin tocar el núcleo.
- Métricas reproducibles sobre benchmarks públicos.
